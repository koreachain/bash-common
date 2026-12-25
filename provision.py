#!/usr/bin/env python3
# ---
# install:
#   - python3-common-local
#   - python3-rich
#   - python3-yaml
"""
Usage:
  provision.py [--dry-run] <directory>

Option:
  --dry-run

Arguments:
  <directory:str>
"""

import atexit
import configparser
import fnmatch
import os
import pwd
import re
import shutil
import socket
import sys

import yaml
from common import arg, cmd
from rich.console import Console

console = Console()

WSL_EXCLUDED = {"mailutils", "libnotify-bin"}
ACTIONS = ("install", "pip", "program", "startup", "disable")


def is_wsl():
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    return "microsoft" in os.uname().release.lower()


def read_header(filename):
    header = []
    with open(filename) as data:
        begin = True
        for line in data:
            if begin:
                if line.startswith("#!"):
                    begin = False
                    continue
                else:
                    break

            if line.startswith("#"):
                header.append(line.replace("# ", ""))
            else:
                break

    if not header or not header[0].startswith("---"):
        return None
    return "".join(header)


def parse_header(header):
    instructions = yaml.safe_load(header)
    if instructions is None:
        return {}
    if not isinstance(instructions, dict):
        raise ValueError("Header must be a YAML mapping")
    return instructions


def resolve_instructions(instructions, hostname):
    if not isinstance(instructions, dict):
        raise ValueError("Header must be a YAML mapping")

    base = {}
    overrides = {}
    for key, data in instructions.items():
        if not isinstance(key, str):
            raise ValueError(f"Invalid action key: {key!r}")

        action, sep, hostpattern = key.partition(".")
        if action not in ACTIONS:
            raise ValueError(f"Unknown action: {action}")

        if sep:
            if not hostpattern:
                raise ValueError(f"Invalid hostname pattern in action: {key}")
            if action not in overrides and fnmatch.fnmatchcase(hostname, hostpattern):
                overrides[action] = data
        else:
            base[action] = data

    resolved = dict(base)
    resolved.update(overrides)
    return resolved


class ConfigParser(configparser.ConfigParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.optionxform = str

    def save(self, filename):
        with open(filename, "w") as configfile:
            self.write(configfile)


def build_exec_start(name, options):
    args = options.get("args")
    if not args:
        return f"/usr/local/bin/{name}"
    if isinstance(args, list):
        args = " ".join(str(arg) for arg in args)
    return f"/usr/local/bin/{name} {args}"


def generate_timers(name, options, tmpdir):
    if options["schedule"] == "hourly":
        random_delay = "5m"
        persist_runs = "false"
    elif options["schedule"] in ("daily", "weekly", "monthly"):
        random_delay = "1h"
        persist_runs = "true"
    else:
        random_delay = "0s"
        persist_runs = options.get("persistent", "false")

    timer = ConfigParser()
    timer["Unit"] = {
        "Description": f"Schedule {name}",
    }
    timer["Timer"] = {
        "OnCalendar": options["schedule"],
        "Persistent": persist_runs,
        "RandomizedDelaySec": random_delay,
    }
    timer["Install"] = {
        "WantedBy": "timers.target",
    }
    timer.save(f"{tmpdir}/{name}.timer")

    service = ConfigParser()
    service["Unit"] = {
        "Description": f"{name}",
    }
    service["Service"] = {
        "ExecStart": build_exec_start(name, options),
        "Type": "oneshot",
        "CPUSchedulingPolicy": "idle",
        "IOSchedulingClass": "idle",
        "TimeoutStartSec": options["timeout"],
    }
    service.save(f"{tmpdir}/{name}.service")


def generate_service(name, options, tmpdir):
    service = ConfigParser()
    service["Unit"] = {
        "Description": f"{name}",
        "After": options["after"],
    }
    service["Service"] = {
        "ExecStart": build_exec_start(name, options),
        "Restart": "on-failure",
        "CPUSchedulingPolicy": "idle",
        "IOSchedulingClass": "idle",
    }
    service["Install"] = {
        "WantedBy": "multi-user.target",
    }
    service.save(f"{tmpdir}/{name}.service")


def sync_and_enable(name, action, options, tmpdir):
    if options["scope"] == "system":
        user = "root"
        dest = "/etc/systemd/system"
        systemctl = ["systemctl"]
    else:
        user = "user"
        dest = f"/home/{user}/.config/systemd/user"
        systemctl = ["systemctl", "--user"]

    if user != "root":
        shell(["mkdir", "-p", dest], user=user)  # create with user permissions
    shell(["rsync", "-rv", f"--chown={user}:{user}", f"{tmpdir}/", f"{dest}/"])

    shell([*systemctl, "daemon-reload"], user=user)
    if action == "program":
        shell([*systemctl, "enable", "--now", f"{name}.timer"], user=user)
    elif action == "startup":
        shell([*systemctl, "enable", "--now", f"{name}.service"], user=user)


def shell(*args, **kwargs):
    if kwargs:
        console.log(*args, kwargs)
    else:
        console.log(*args)

    if (user := kwargs.get("user")) and user != "root":
        uid = pwd.getpwnam(user).pw_uid
        user_env = os.environ.copy()
        user_env["XDG_RUNTIME_DIR"] = f"/run/user/{uid}"
        user_env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path=/run/user/{uid}/bus"
        kwargs["env"] = user_env

    if not Args.dry_run:
        cmd.tty(*args, **kwargs)


def main():
    if os.geteuid() != 0:
        print("This script must be run as root.", file=sys.stderr)
        sys.exit(1)

    def cleanup_tmpdir():
        shutil.rmtree(tmpdir, ignore_errors=True)

    tmpdir = cmd.run(["mktemp", "-d", "./.tmp.XXXXXXXXXX"]).stdout
    atexit.register(cleanup_tmpdir)

    etcdir = os.path.join(Args.directory, "etc")

    if os.path.exists(etcdir):
        shell(["mkdir", "-p", "/usr/local/etc/"])
        shell(["rsync", "-rv", f"{etcdir}/", "/usr/local/etc/"])

    bindir = os.path.join(Args.directory, "bin")

    install, pip, disable = set(), set(), set()
    program, startup = [], []
    hostname = socket.gethostname()
    for root, dirs, files in os.walk(bindir):
        for name in files:
            script = os.path.join(root, name)

            header = read_header(script)
            if header is None:
                continue

            instructions = parse_header(header)
            for action, data in resolve_instructions(instructions, hostname).items():
                if data is False or data is None:
                    continue
                if action == "install":
                    install.update(data)
                elif action == "pip":
                    pip.update(data)
                elif action == "program":
                    entries = data if isinstance(data, list) else [data]
                    for entry in entries:
                        program.append([name, action, entry])
                elif action == "startup":
                    entries = data if isinstance(data, list) else [data]
                    for entry in entries:
                        startup.append([name, action, entry])
                elif action == "disable":
                    disable.update(data)

    shell(["rsync", "-rv", f"--chmod=F755", f"{bindir}/", "/usr/local/bin/"])

    if install:
        exp = re.compile(r"^.i")
        not_installed = [
            pkg
            for pkg in sorted(install)
            if not exp.search(
                cmd.run(["dpkg-query", "-W", "-f=${db:Status-Abbrev}", pkg], check=False).stdout
            )
        ]
        if is_wsl():
            excluded = WSL_EXCLUDED.intersection(not_installed)
            if excluded:
                console.log("Mail and notifyd notifications unavailable in WSL", style="yellow")
                not_installed = [pkg for pkg in not_installed if pkg not in excluded]
        if not_installed:
            shell(["apt", "install", *not_installed])

    if pip:
        shell(["pip3", "install", *sorted(pip)])

    for name, action, data in program:
        generate_timers(name, data, tmpdir)
        sync_and_enable(name, action, data, tmpdir)

    for name, action, data in startup:
        generate_service(name, data, tmpdir)
        sync_and_enable(name, action, data, tmpdir)

    if disable:
        shell(["systemctl", "disable", "--now", *sorted(disable)])

    if not os.path.realpath(sys.argv[0]).startswith("/usr/local/bin/"):
        shell(["install", sys.argv[0], "/usr/local/bin/"])


if __name__ == "__main__":
    Args = arg.parse(__doc__)

    main()

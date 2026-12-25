import configparser
import contextlib
import io
import os
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from support import provision, write_script


def read_ini(path):
    parser = configparser.ConfigParser()
    parser.optionxform = str
    parser.read(path)
    return parser


class RunResult:
    def __init__(self, stdout=""):
        self.stdout = stdout


class MainTestBase(unittest.TestCase):
    def run_main(self, hostname, scripts, installed=(), is_wsl=False, with_etc=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        root = pathlib.Path(tmp.name)
        project = root / "project"
        bindir = project / "bin"
        bindir.mkdir(parents=True)

        if with_etc is not None:
            etcdir = project / "etc"
            etcdir.mkdir()
            (etcdir / "config").write_text(with_etc)

        for name, yaml_text in scripts:
            write_script(bindir, name, yaml_text=yaml_text)

        workdir = root / "work"
        workdir.mkdir()
        calls = []

        def fake_shell(*args, **kwargs):
            calls.append((args, kwargs))

        def fake_run(args, **kwargs):
            if args[0] == "mktemp":
                return RunResult(stdout=str(workdir))
            if args[0] == "dpkg-query":
                package = args[3]
                return RunResult(stdout=".i" if package in installed else "un")
            raise AssertionError(f"Unexpected cmd.run call: {args}")

        args = types.SimpleNamespace(dry_run=True, directory=str(project))

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(provision.os, "geteuid", return_value=0))
            stack.enter_context(
                mock.patch.object(provision.socket, "gethostname", return_value=hostname)
            )
            stack.enter_context(mock.patch.object(provision, "Args", args, create=True))
            stack.enter_context(mock.patch.object(provision.cmd, "run", side_effect=fake_run))
            stack.enter_context(mock.patch.object(provision, "shell", side_effect=fake_shell))
            stack.enter_context(mock.patch.object(provision, "is_wsl", return_value=is_wsl))
            provision.main()

        commands = [args_[0] for args_, _ in calls]
        return workdir, calls, commands, project


class MainTests(MainTestBase):
    def test_requires_root_before_doing_any_work(self):
        stderr = io.StringIO()
        with mock.patch.object(provision.os, "geteuid", return_value=1000):
            with mock.patch.object(provision.cmd, "run") as run_mock:
                with contextlib.redirect_stderr(stderr):
                    with self.assertRaises(SystemExit) as raised:
                        provision.main()

        self.assertEqual(raised.exception.code, 1)
        self.assertIn("must be run as root", stderr.getvalue())
        run_mock.assert_not_called()

    def test_plain_header_collects_dependencies_timers_and_disable(self):
        workdir, calls, commands, project = self.run_main(
            "host-a",
            [
                (
                    "cron.sample.sh",
                    """
install:
  - installed-pkg
  - missing-pkg
pip:
  - py-b
  - py-a
program:
  scope: system
  schedule: daily
  timeout: 10m
disable:
  - old.service
""",
                )
            ],
            installed={"installed-pkg"},
        )

        self.assertIn(["apt", "install", "missing-pkg"], commands)
        self.assertIn(["pip3", "install", "py-a", "py-b"], commands)
        self.assertIn(["systemctl", "disable", "--now", "old.service"], commands)
        self.assertIn(
            [
                "rsync",
                "-rv",
                "--chmod=F755",
                f"{project}/bin/",
                "/usr/local/bin/",
            ],
            commands,
        )

        timer = read_ini(workdir / "cron.sample.sh.timer")
        service = read_ini(workdir / "cron.sample.sh.service")
        self.assertEqual(timer["Timer"]["OnCalendar"], "daily")
        self.assertEqual(timer["Timer"]["Persistent"], "true")
        self.assertEqual(timer["Timer"]["RandomizedDelaySec"], "1h")
        self.assertEqual(service["Service"]["TimeoutStartSec"], "10m")
        self.assertEqual(service["Service"]["ExecStart"], "/usr/local/bin/cron.sample.sh")

        enable_calls = [call for call in calls if call[0][0][:2] == ["systemctl", "enable"]]
        self.assertEqual(enable_calls[0][0][0], ["systemctl", "enable", "--now", "cron.sample.sh.timer"])

    def test_startup_header_creates_service_without_timer(self):
        workdir, calls, commands, project = self.run_main(
            "host-a",
            [
                (
                    "startup.thing.sh",
                    """
startup:
  scope: system
  after: network-online.target
""",
                )
            ],
        )

        self.assertFalse((workdir / "startup.thing.sh.timer").exists())
        service = read_ini(workdir / "startup.thing.sh.service")
        self.assertEqual(service["Unit"]["After"], "network-online.target")
        self.assertEqual(service["Service"]["Restart"], "on-failure")

        enable_calls = [call[0][0] for call in calls if call[0][0][:2] == ["systemctl", "enable"]]
        self.assertIn(
            ["systemctl", "enable", "--now", "startup.thing.sh.service"],
            enable_calls,
        )

    def test_hostname_overrides_change_program_and_replace_install(self):
        workdir, calls, commands, project = self.run_main(
            "au",
            [
                (
                    "alpha.sh",
                    """
install:
  - alpha-base
program:
  scope: system
  schedule: daily
  timeout: 7d
install.au:
  - alpha-au
program.au:
  scope: system
  schedule: "*-*-* 03:00:00"
  timeout: 5h
program.backup-*:
  scope: system
  schedule: weekly
  timeout: 2h
""",
                ),
                (
                    "beta.sh",
                    """
install.backup-*:
  - beta-backup
program.backup-*:
  scope: system
  schedule: daily
  timeout: 1h
""",
                ),
            ],
        )

        self.assertIn(["apt", "install", "alpha-au"], commands)
        self.assertNotIn(["apt", "install", "alpha-base"], commands)
        self.assertNotIn(["apt", "install", "beta-backup"], commands)

        self.assertTrue((workdir / "alpha.sh.timer").exists())
        self.assertFalse((workdir / "beta.sh.timer").exists())
        alpha_timer = read_ini(workdir / "alpha.sh.timer")
        self.assertEqual(alpha_timer["Timer"]["OnCalendar"], "*-*-* 03:00:00")
        alpha_service = read_ini(workdir / "alpha.sh.service")
        self.assertEqual(alpha_service["Service"]["TimeoutStartSec"], "5h")

    def test_glob_override_selects_backup_host_configuration(self):
        workdir, calls, commands, project = self.run_main(
            "backup-01",
            [
                (
                    "alpha.sh",
                    """
install:
  - alpha-base
program:
  scope: system
  schedule: daily
  timeout: 7d
program.backup-*:
  scope: system
  schedule: weekly
  timeout: 2h
""",
                ),
                (
                    "beta.sh",
                    """
install.backup-*:
  - beta-backup
program.backup-*:
  scope: system
  schedule: daily
  timeout: 1h
""",
                ),
                (
                    "gamma.sh",
                    """
program:
  scope: user
  schedule: "daily 04:00"
  timeout: 2h
""",
                ),
            ],
        )

        self.assertIn(["apt", "install", "alpha-base", "beta-backup"], commands)

        alpha_timer = read_ini(workdir / "alpha.sh.timer")
        self.assertEqual(alpha_timer["Timer"]["OnCalendar"], "weekly")
        self.assertEqual(
            read_ini(workdir / "alpha.sh.service")["Service"]["TimeoutStartSec"],
            "2h",
        )

        beta_timer = read_ini(workdir / "beta.sh.timer")
        self.assertEqual(beta_timer["Timer"]["OnCalendar"], "daily")
        self.assertEqual(
            read_ini(workdir / "beta.sh.service")["Service"]["TimeoutStartSec"],
            "1h",
        )

        gamma_timer = read_ini(workdir / "gamma.sh.timer")
        self.assertEqual(gamma_timer["Timer"]["OnCalendar"], "daily 04:00")
        self.assertEqual(gamma_timer["Timer"]["RandomizedDelaySec"], "0s")

        user_enables = [
            call
            for call in calls
            if call[0][0][:3] == ["systemctl", "--user", "enable"]
            and call[1].get("user") == "user"
        ]
        self.assertEqual(len(user_enables), 1)

    def test_false_and_null_overrides_disable_program(self):
        workdir, calls, commands, project = self.run_main(
            "off-01",
            [
                (
                    "epsilon.sh",
                    """
program:
  scope: system
  schedule: daily
  timeout: 1h
program.off-*: false
program.null-*: null
install:
  - epsilon-pkg
""",
                )
            ],
        )

        self.assertFalse((workdir / "epsilon.sh.timer").exists())
        self.assertIn(["apt", "install", "epsilon-pkg"], commands)

    def test_null_override_disables_program(self):
        workdir, calls, commands, project = self.run_main(
            "null-01",
            [
                (
                    "epsilon.sh",
                    """
program:
  scope: system
  schedule: daily
  timeout: 1h
program.null-*: null
""",
                )
            ],
        )

        self.assertFalse((workdir / "epsilon.sh.timer").exists())

    def test_override_only_script_runs_only_on_matching_hostname(self):
        workdir, calls, commands, project = self.run_main(
            "delta-01",
            [
                (
                    "delta.sh",
                    """
program.delta-*:
  scope: system
  schedule: weekly
  timeout: 3h
""",
                )
            ],
        )

        self.assertTrue((workdir / "delta.sh.timer").exists())
        self.assertEqual(
            read_ini(workdir / "delta.sh.timer")["Timer"]["OnCalendar"],
            "weekly",
        )

    def test_override_only_script_has_no_program_on_other_host(self):
        workdir, calls, commands, project = self.run_main(
            "other",
            [
                (
                    "delta.sh",
                    """
program.delta-*:
  scope: system
  schedule: weekly
  timeout: 3h
""",
                )
            ],
        )

        self.assertFalse((workdir / "delta.sh.timer").exists())

    def test_all_installed_packages_skip_apt(self):
        workdir, calls, commands, project = self.run_main(
            "host-a",
            [
                (
                    "installed.sh",
                    """
install:
  - pkg-a
  - pkg-b
""",
                )
            ],
            installed={"pkg-a", "pkg-b"},
        )

        apt_calls = [command for command in commands if command[:1] == ["apt"]]
        self.assertEqual(apt_calls, [])

    def test_wsl_filters_unavailable_notification_packages(self):
        workdir, calls, commands, project = self.run_main(
            "host-a",
            [
                (
                    "wsl.sh",
                    """
install:
  - mailutils
  - libnotify-bin
  - other-pkg
""",
                )
            ],
            is_wsl=True,
        )

        self.assertIn(["apt", "install", "other-pkg"], commands)
        self.assertNotIn(["apt", "install", "mailutils"], commands)

    def test_wsl_only_excluded_packages_skip_apt(self):
        workdir, calls, commands, project = self.run_main(
            "host-a",
            [
                (
                    "wsl.sh",
                    """
install:
  - mailutils
  - libnotify-bin
""",
                )
            ],
            is_wsl=True,
        )

        apt_calls = [command for command in commands if command[:1] == ["apt"]]
        self.assertEqual(apt_calls, [])

    def test_headerless_and_empty_header_scripts_are_ignored(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        project = root / "project"
        bindir = project / "bin"
        bindir.mkdir(parents=True)
        write_script(bindir, "plain.sh", body="echo plain\n")
        write_script(bindir, "empty.sh", yaml_text="")

        workdir = root / "work"
        workdir.mkdir()
        calls = []

        def fake_shell(*args, **kwargs):
            calls.append((args, kwargs))

        def fake_run(args, **kwargs):
            if args[0] == "mktemp":
                return RunResult(stdout=str(workdir))
            raise AssertionError(args)

        args = types.SimpleNamespace(dry_run=True, directory=str(project))
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(provision.os, "geteuid", return_value=0))
            stack.enter_context(mock.patch.object(provision.socket, "gethostname", return_value="host-a"))
            stack.enter_context(mock.patch.object(provision, "Args", args, create=True))
            stack.enter_context(mock.patch.object(provision.cmd, "run", side_effect=fake_run))
            stack.enter_context(mock.patch.object(provision, "shell", side_effect=fake_shell))
            provision.main()

        self.assertEqual(os.listdir(workdir), [])
        commands = [args_[0] for args_, _ in calls]
        self.assertFalse(any(command[:1] == ["apt"] for command in commands))

    def test_unknown_action_fails(self):
        with self.assertRaisesRegex(ValueError, "Unknown action: bogus"):
            self.run_main(
                "host-a",
                [("bad.sh", "bogus:\n  - value\n")],
            )

    def test_unknown_dotted_action_fails(self):
        with self.assertRaisesRegex(ValueError, "Unknown action: bogus"):
            self.run_main(
                "host-a",
                [("bad.sh", "bogus.host-*:\n  - value\n")],
            )

    def test_etc_directory_is_synced_when_present(self):
        workdir, calls, commands, project = self.run_main(
            "host-a",
            [("plain.sh", "install:\n  - pkg\n")],
            with_etc="value\n",
        )

        self.assertIn(["mkdir", "-p", "/usr/local/etc/"], commands)
        self.assertIn(
            ["rsync", "-rv", f"{project}/etc/", "/usr/local/etc/"],
            commands,
        )

    def test_etc_directory_is_not_synced_when_absent(self):
        workdir, calls, commands, project = self.run_main(
            "host-a",
            [("plain.sh", "install:\n  - pkg\n")],
        )

        self.assertNotIn(["mkdir", "-p", "/usr/local/etc/"], commands)
        self.assertFalse(any("/usr/local/etc" in " ".join(command) for command in commands))

    def test_scope_user_uses_user_systemctl_and_destination(self):
        workdir, calls, commands, project = self.run_main(
            "host-a",
            [
                (
                    "user.sh",
                    """
program:
  scope: user
  schedule: daily
  timeout: 1h
""",
                )
            ],
        )

        daemon_user_calls = [
            call for call in calls if call[0][0] == ["systemctl", "--user", "daemon-reload"]
        ]
        self.assertEqual(len(daemon_user_calls), 1)
        self.assertEqual(daemon_user_calls[0][1].get("user"), "user")

    def test_multiple_program_rules_generate_system_and_user_units(self):
        workdir, calls, commands, project = self.run_main(
            "host-a",
            [
                (
                    "cron.trash.sh",
                    """
program:
  - scope: system
    schedule: "*-*-1/3 03:10:00 Asia/Seoul"
    timeout: 10m
  - scope: user
    schedule: "*-*-1/3 03:20:00 Asia/Seoul"
    timeout: 10m
""",
                )
            ],
        )

        enable_calls = [call for call in calls if call[0][0][-2:] == ["--now", "cron.trash.sh.timer"]]
        self.assertEqual(len(enable_calls), 2)
        self.assertIn(["systemctl", "enable", "--now", "cron.trash.sh.timer"], commands)
        self.assertIn(["systemctl", "--user", "enable", "--now", "cron.trash.sh.timer"], commands)

        system_rsync = [
            command
            for command in commands
            if command[:1] == ["rsync"] and command[-1] == "/etc/systemd/system/"
        ]
        user_rsync = [
            command
            for command in commands
            if command[:1] == ["rsync"] and command[-1] == "/home/user/.config/systemd/user/"
        ]
        self.assertEqual(len(system_rsync), 1)
        self.assertEqual(len(user_rsync), 1)

    def test_multiple_startup_rules_generate_system_and_user_units(self):
        workdir, calls, commands, project = self.run_main(
            "host-a",
            [
                (
                    "startup.multi.sh",
                    """
startup:
  - scope: system
    after: local-fs.target
  - scope: user
    after: network.target
""",
                )
            ],
        )

        self.assertIn(["systemctl", "enable", "--now", "startup.multi.sh.service"], commands)
        self.assertIn(
            ["systemctl", "--user", "enable", "--now", "startup.multi.sh.service"],
            commands,
        )

    def test_program_args_for_matching_host(self):
        workdir, calls, commands, project = self.run_main(
            "seq0",
            [
                (
                    "cron.borg.sh",
                    """
program.seq0:
  scope: system
  schedule: "Sun *-*-* 04:10:00 Asia/Seoul"
  timeout: 7d
  args: "--full --limit-mb 12.5"
program.*:
  scope: system
  schedule: daily
  timeout: 7d
""",
                )
            ],
        )

        service = read_ini(workdir / "cron.borg.sh.service")
        self.assertEqual(
            service["Service"]["ExecStart"],
            "/usr/local/bin/cron.borg.sh --full --limit-mb 12.5",
        )
        timer = read_ini(workdir / "cron.borg.sh.timer")
        self.assertEqual(timer["Timer"]["OnCalendar"], "Sun *-*-* 04:10:00 Asia/Seoul")

    def test_program_args_not_applied_to_other_hosts(self):
        workdir, calls, commands, project = self.run_main(
            "other",
            [
                (
                    "cron.borg.sh",
                    """
program.seq0:
  scope: system
  schedule: "Sun *-*-* 04:10:00 Asia/Seoul"
  timeout: 7d
  args: "--full --limit-mb 12.5"
program.*:
  scope: system
  schedule: daily
  timeout: 7d
""",
                )
            ],
        )

        service = read_ini(workdir / "cron.borg.sh.service")
        self.assertEqual(
            service["Service"]["ExecStart"],
            "/usr/local/bin/cron.borg.sh",
        )
        timer = read_ini(workdir / "cron.borg.sh.timer")
        self.assertEqual(timer["Timer"]["OnCalendar"], "daily")

    def test_empty_action_values_are_skipped(self):
        workdir, calls, commands, project = self.run_main(
            "host-a",
            [
                (
                    "empty-values.sh",
                    """
program: null
startup: false
install: []
""",
                )
            ],
        )

        self.assertEqual(os.listdir(workdir), [])
        self.assertFalse(any(command[:1] == ["apt"] for command in commands))


if __name__ == "__main__":
    unittest.main()

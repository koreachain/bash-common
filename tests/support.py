import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _install_stub_modules():
    try:
        import common
    except ModuleNotFoundError:
        common = types.ModuleType("common")
        common.arg = types.ModuleType("common.arg")
        common.cmd = types.ModuleType("common.cmd")
        common.arg.parse = lambda *args, **kwargs: None
        common.cmd.run = lambda *args, **kwargs: None
        common.cmd.tty = lambda *args, **kwargs: None
        sys.modules["common"] = common
        sys.modules["common.arg"] = common.arg
        sys.modules["common.cmd"] = common.cmd

    try:
        import rich.console
    except ModuleNotFoundError:
        rich = types.ModuleType("rich")
        rich_console = types.ModuleType("rich.console")

        class Console:
            def log(self, *args, **kwargs):
                pass

            def print(self, *args, **kwargs):
                pass

        rich_console.Console = Console
        rich.console = rich_console
        sys.modules["rich"] = rich
        sys.modules["rich.console"] = rich_console


_install_stub_modules()

import provision


def make_header(yaml_text):
    lines = ["---", *yaml_text.strip("\n").splitlines()]
    return "".join("# " + line + "\n" for line in lines)


def write_script(
    directory,
    name,
    yaml_text=None,
    header_text=None,
    body="echo script\n",
    shebang="#!/bin/sh\n",
):
    path = pathlib.Path(directory) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    content = shebang or ""
    if header_text is not None:
        content += header_text
    elif yaml_text is not None:
        content += make_header(yaml_text)
    content += body
    path.write_text(content)
    return path

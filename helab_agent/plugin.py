"""The plugin's entry point: ``helab agent serve`` and ``helab agent check``."""
from __future__ import annotations

from collections.abc import Sequence
from importlib.util import find_spec
from pathlib import Path
import secrets
import shlex
import shutil
import sys

from helab.plugins.api import Host, Plugin

USAGE = """usage: helab agent serve    answer an AI client on the standard streams (the client starts this itself)
       helab agent check    try what serve needs, and print how to add it to a client"""

# (Through Qt, which Python's own guard doesn't see: only the operating system can refuse it.)
TRY = '''from PyQt6.QtCore import QFile, QIODevice
from helab.scripts.quick import quickplot
def tried(path, mode):
    file = QFile(path)
    return "yes" if file.open(mode) and (file.readAll() if mode == QIODevice.OpenModeFlag.ReadOnly else file.write(b"x")) else "no"
wrote = tried({write!r}, QIODevice.OpenModeFlag.WriteOnly)
read = tried({read!r}, QIODevice.OpenModeFlag.ReadOnly)
@quickplot(f"wrote {{wrote}} read {{read}}")
def attempt(shots):
    return []
'''


def main(arguments: Sequence[str], host: Host) -> int:
    """``helab agent …``."""
    word = arguments[0] if len(arguments) == 1 else ""
    if word not in ("serve", "check"):
        print(USAGE, file=sys.stderr)
        return 0 if word in ("-h", "--help") else 2
    if find_spec("mcp") is None:
        raise RuntimeError("this download of HeLab was built without it." if getattr(sys, "frozen", False) else
                           "the packages it needs aren't installed. In HeLab's folder: uv pip install -r requirements.lock "
                           "-r requirements-agent.lock -e \".[agent]\"")
    return _serve(host) if word == "serve" else check(host)


def _serve(host: Host) -> int:
    from helab.utils.app_dirs import app_folder
    from helab.utils.cache_locks import update_in_progress
    from helab_agent.log import CallLog
    from helab_agent.server import serve
    from helab_agent.service import Service
    app, data = app_folder(), host.data_folder()
    if update_in_progress(app):
        raise RuntimeError("HeLab is being updated. Start it again when that has finished.")
    return serve(Service(app, data, host.headless()), CallLog(data / "logs"), host.version, host.enabled)


def check(host: Host) -> int:
    """Try the two processes and the operating system's barrier; say what is allowed and how a client is set up."""
    from helab.headless.access import read_access
    from helab.headless.errors import HeadlessError
    from helab.utils.app_dirs import app_folder
    place = host.data_folder() / f"check-{secrets.token_hex(4)}"
    scripts = place / "scripts"
    scripts.mkdir(parents=True)
    secret, target = place / "read.txt", place / "written.txt"
    secret.write_text("x", encoding="utf-8")
    (scripts / "attempt.py").write_text(TRY.format(write=str(target), read=str(secret)), encoding="utf-8")
    good = True
    try:
        with host.headless() as headless:
            print(f"Analyses: {len(headless.catalogue()['analyses'])} load")
            try:
                given = headless.catalogue(str(scripts))
                about = next((item["title"] for item in given["analyses"] if item["origin"] != "bundled"), "")
                if target.exists() or not about.startswith("wrote no"):
                    good = False
                    print("Barrier: FAILED. A script could write outside its own folder" if target.exists() else
                          f"Barrier: couldn't be tried ({given['errors'][:1]})")
                else:
                    print("Barrier: works. A script can't write outside its own folder"
                          + ("; it can't read there either" if about.endswith("read no") else
                             ". It could still read other files, and write to network drives past Python's own guard, so "
                             "scripts written by agents don't run here"))
            except HeadlessError as error:
                good = False
                print(f"Barrier: {error.message} Scripts won't run for agents; HeLab's own analyses do.")
    finally:
        shutil.rmtree(place, ignore_errors=True)
    access = read_access(app_folder())
    print(f"Allowed folders: {', '.join(folder.label for folder in access.folders) or 'none yet (Settings › Plugins)'}")
    print("Claude Code:  claude mcp add --scope user helab -- " + shlex.join([*command(), "serve"]))
    return 0 if good else 1


def command() -> list[str]:
    """How a client starts this HeLab's agent server."""
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).with_name("helab-agent.exe" if sys.platform == "win32" else "helab-agent"))]
    beside = Path(sys.executable).parent / ("helab.exe" if sys.platform == "win32" else "helab")
    return [*([str(beside)] if beside.is_file() else [sys.executable, "-m", "helab"]), "agent"]


PLUGIN = Plugin("agent", "Agent server", main)

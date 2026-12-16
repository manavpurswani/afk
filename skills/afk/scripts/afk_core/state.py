"""Where afk keeps its small amount of state: one JSON file in ~/.afk.

Nothing secret is ever written here. The phone topic names are the most
sensitive thing, and they only let someone send or answer afk's own
notifications.
"""

import json
import os
import pathlib
import tempfile
import time


def home() -> pathlib.Path:
    override = os.environ.get("AFK_HOME")
    if override:
        return pathlib.Path(override)
    sudo_user = os.environ.get("SUDO_USER")
    if sudo_user and hasattr(os, "geteuid") and os.geteuid() == 0:
        # Run through sudo (the Mac lid mode): keep using the real user's folder.
        return pathlib.Path(os.path.expanduser("~" + sudo_user)) / ".afk"
    return pathlib.Path.home() / ".afk"


def _path() -> pathlib.Path:
    return home() / "state.json"


def load() -> dict:
    try:
        with open(_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(data: dict) -> None:
    folder = home()
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(folder), prefix=".state-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
        os.replace(tmp, _path())
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def update(fn):
    """Load, let fn change the dict in place, save, and return it."""
    data = load()
    fn(data)
    save(data)
    return data


def log(message: str) -> None:
    """Append one line to ~/.afk/afk.log. Never raises."""
    try:
        folder = home()
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(folder / "afk.log", "a", encoding="utf-8") as f:
            f.write(f"{stamp} {message}\n")
    except OSError:
        pass

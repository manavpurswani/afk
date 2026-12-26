"""Where afk keeps its small amount of state: one JSON file in ~/.afk.

Nothing secret is ever written here. The phone topic names are the most
sensitive thing, and they only let someone send or answer afk's own
notifications.
"""

import json
import os
import pathlib
import stat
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


def _sudo_owner():
    """(uid, gid) of the real user when afk runs through sudo, else None."""
    if not (hasattr(os, "geteuid") and os.geteuid() == 0):
        return None
    try:
        return int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"])
    except (KeyError, ValueError):
        return None


def _ready_folder() -> pathlib.Path:
    """afk's folder, created if needed. Under sudo it must be a real folder the
    user owns, and anything afk creates in it is handed back to the user, so a
    root run never leaves files the user can't read."""
    folder = home()
    owner = _sudo_owner()
    if owner and not folder.exists():
        folder.mkdir(parents=True, exist_ok=True)
        os.chown(folder, *owner)
    folder.mkdir(parents=True, exist_ok=True)
    if owner:
        info = os.lstat(folder)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode) or info.st_uid != owner[0]:
            raise OSError(f"{folder} isn't a folder owned by the user; not writing to it as root")
    return folder


def _give_back(path) -> None:
    owner = _sudo_owner()
    if owner:
        if isinstance(path, int):
            os.fchown(path, *owner)
        else:
            os.chown(path, *owner, follow_symlinks=False)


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
    if os.environ.get("AFK_DRY_RUN", "") not in ("", "0"):
        return  # a dry run changes nothing, afk's own state included
    folder = _ready_folder()
    fd, tmp = tempfile.mkstemp(dir=str(folder), prefix=".state-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
        _give_back(tmp)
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
        folder = _ready_folder()
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        # Never follow a link: under sudo that would let root append anywhere.
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(folder / "afk.log", flags, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            owner = _sudo_owner()
            info = os.fstat(f.fileno())
            if owner and (info.st_nlink != 1 or info.st_uid not in (0, owner[0])):
                return  # a hard link to some other file: don't write through it as root
            _give_back(f.fileno())
            f.write(f"{stamp} {message}\n")
    except OSError:
        pass

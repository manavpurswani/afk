"""Reading .env files for their variable names, never their values.

afk needs to tell someone which secrets a cloud runner will be missing, and to
warn when a key looks like a live production key. Neither needs a value to be
shown, so values are read only to test them and are never returned.
"""

import os
import re

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
_SKIP = (".example", ".sample", ".template", ".dist")

_LIVE_VALUE = re.compile(r"(sk|rk|pk)_live_|live_[A-Za-z0-9]{8,}|AKIA[0-9A-Z]{16}")
_LIVE_NAME = re.compile(r"(?i)(^|_)(PROD|PRODUCTION|LIVE)(_|$)")
_TEST_VALUE = re.compile(r"(?i)_test_|localhost|127\.0\.0\.1|example")


def env_files(repo: str) -> list:
    try:
        names = sorted(os.listdir(repo))
    except OSError:
        return []
    return [os.path.join(repo, n) for n in names
            if n.startswith(".env") and not n.endswith(_SKIP) and os.path.isfile(os.path.join(repo, n))]


def scan(repo: str) -> list:
    """Return [{"file", "name", "looks_live"}] with no values."""
    out = []
    for path in env_files(repo):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
        except OSError:
            continue
        for line in lines:
            m = _LINE.match(line)
            if not m:
                continue
            name, value = m.group(1), m.group(2).strip().strip("'\"")
            live = bool(value) and not _TEST_VALUE.search(value) and bool(
                _LIVE_VALUE.search(value) or _LIVE_NAME.search(name))
            out.append({"file": os.path.basename(path), "name": name, "looks_live": live, "empty": not value})
    return out

"""Masking for anything afk sends to a phone or prints.

A notification only needs to say what the agent wants to do. It never needs a
token, a password or a key, so those are masked before anything leaves the
computer.
"""

import re

_PATTERNS = [
    # key=value or key: value where the key sounds secret
    # The lookahead picks words that contain a secret-sounding name; (?=(\w+))\1
    # then takes the whole word at once, so a long line can't make it backtrack.
    re.compile(
        r"(?i)\b(?=\w*?(?:SECRET|TOKEN|PASSWORD|PASSWD|PWD|API_?KEY|PRIVATE_?KEY|ACCESS_?KEY|AUTH))(?=(\w+))\1"
        r"(\s*[=:]\s*)(['\"]?)([^\s'\"]+)"
    ),
    # Authorization headers
    re.compile(r"(?i)(bearer|basic)(\s+)()([A-Za-z0-9._~+/=-]{8,})"),
    # credentials inside URLs
    re.compile(r"(://[^/\s:@]+:)()()([^@\s/]+)(?=@)"),
]

_TOKENS = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|sk_(?:live|test)_[A-Za-z0-9]{10,}|rk_(?:live|test)_[A-Za-z0-9]{10,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[abpr]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|re_[A-Za-z0-9]{20,}|re_[A-Za-z0-9]{8,}_[A-Za-z0-9]{16,}"
    r"|SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}|npm_[A-Za-z0-9]{36}|hf_[A-Za-z0-9]{30,}|sbp_[a-f0-9]{40}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})"
)

_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|$)", re.S)


def mask(text: str) -> str:
    if not text:
        return text
    text = _PRIVATE_KEY.sub("[private key]", text)
    for pattern in (_PATTERNS[1], _PATTERNS[2], _PATTERNS[0]):  # bearer first, so "Authorization: Bearer x" hides x
        text = pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}[hidden]", text)
    text = _TOKENS.sub("[hidden]", text)
    return text


def shorten(text: str, limit: int = 240) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def looks_secret(text: str) -> bool:
    """True when masking would change the text: a cheap 'is there a secret here' test."""
    return mask(text) != text

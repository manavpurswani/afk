"""Phone approvals through ntfy (https://ntfy.sh), for when the agent's own app can't.

How it works: afk sends a notification to a private topic with Allow and Deny
buttons. Tapping a button posts a short reply to a second private topic, which
afk is polling. No account is needed; the topic names are long random strings,
so they work like passwords. Anything that isn't answered in time is denied.
"""

import json
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

from . import redact, state

DEFAULT_SERVER = "https://ntfy.sh"
DEFAULT_TIMEOUT = 540  # 9 minutes: under both agents' 10-minute hook limit


def config() -> dict:
    return state.load().get("remote") or {}


def setup(server: str = DEFAULT_SERVER) -> dict:
    topic = "afk-" + secrets.token_urlsafe(18).replace("_", "").replace("-", "")[:22]
    cfg = {"server": server.rstrip("/"), "topic": topic, "reply": topic + "-r",
           "active": False, "timeout": DEFAULT_TIMEOUT}
    state.update(lambda d: d.__setitem__("remote", cfg))
    return cfg


def set_active(active: bool, timeout: int = None) -> dict:
    def change(d):
        cfg = d.get("remote")
        if not cfg:
            raise SystemExit("Phone approvals aren't set up yet. Run: afk remote setup")
        cfg["active"] = bool(active)
        if timeout:
            cfg["timeout"] = int(timeout)
    return state.update(change)["remote"]


def subscribe_url(cfg: dict) -> str:
    return f"{cfg['server']}/{cfg['topic']}"


def _headers(cfg: dict) -> dict:
    headers = {"User-Agent": "afk"}
    token = cfg.get("token")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _ascii(text: str) -> str:
    # HTTP header values must be latin-1; keep them plain.
    return text.encode("ascii", "replace").decode("ascii")


def publish(cfg: dict, title: str, body: str, actions=None, priority: str = "default", tags: str = "robot") -> None:
    headers = _headers(cfg)
    headers.update({"Title": _ascii(redact.shorten(redact.mask(title), 120)),
                    "Priority": priority, "Tags": tags})
    if actions:
        headers["Actions"] = _ascii("; ".join(actions))
    data = redact.shorten(redact.mask(body), 600).encode("utf-8")
    req = urllib.request.Request(f"{cfg['server']}/{cfg['topic']}", data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=15):
        pass


def _reply_actions(cfg: dict, request_id: str) -> list:
    url = f"{cfg['server']}/{cfg['reply']}"
    return [
        f"http, Allow, {url}, method=POST, body=allow {request_id}, clear=true",
        f"http, Deny, {url}, method=POST, body=deny {request_id}, clear=true",
    ]


def poll_reply(cfg: dict, request_id: str, since: int, timeout: int, interval: float = 5.0):
    """Return 'allow', 'deny' or None when nobody answered in time.

    Holds one streaming connection open instead of asking again every few
    seconds: ntfy.sh allows a burst of 60 requests and then one every 5
    seconds, so polling would run out during a long wait. On a dropped
    connection it reconnects, and `since` makes sure no reply is missed."""
    deadline = time.time() + timeout
    url = f"{cfg['server']}/{cfg['reply']}/json?since={since}"
    while time.time() < deadline:
        try:
            req = urllib.request.Request(url, headers=_headers(cfg))
            # ntfy sends a keepalive every 45 seconds, so 60 without a byte means the line is dead.
            with urllib.request.urlopen(req, timeout=min(60, max(1, deadline - time.time()))) as resp:
                for raw in resp:
                    try:
                        event = json.loads(raw.decode("utf-8", "replace"))
                    except ValueError:
                        continue
                    words = (event.get("message") or "").split()
                    if len(words) == 2 and words[1] == request_id and words[0] in ("allow", "deny"):
                        return words[0]
                    if time.time() >= deadline:
                        return None
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(max(0, min(interval, deadline - time.time())))
    return None


def ask(cfg: dict, title: str, body: str, timeout: int = None):
    request_id = secrets.token_hex(4)
    since = int(time.time()) - 1
    publish(cfg, title, body + f"\n\nNo answer in {max(1, round((timeout or cfg.get('timeout', DEFAULT_TIMEOUT)) / 60))} min = denied.",
            actions=_reply_actions(cfg, request_id), priority="high", tags="warning")
    return poll_reply(cfg, request_id, since, timeout or int(cfg.get("timeout", DEFAULT_TIMEOUT)))


def describe_tool(payload: dict) -> str:
    tool = payload.get("tool_name") or payload.get("tool") or "a tool"
    tool_input = payload.get("tool_input") or payload.get("input") or {}
    detail = ""
    if isinstance(tool_input, dict):
        for key in ("command", "cmd", "file_path", "path", "url", "pattern", "description"):
            if tool_input.get(key):
                value = tool_input[key]
                detail = " ".join(value) if isinstance(value, list) else str(value)
                break
        if not detail:
            detail = json.dumps(tool_input)[:300]
    elif tool_input:
        detail = str(tool_input)
    return f"{tool}: {detail}" if detail else str(tool)


# Things afk never approves from a phone. A tap on a lock screen is too easy to get
# wrong for these, so they're denied and left for the person at the keyboard.
_RISKY_COMMANDS = [
    (re.compile(r"\brm\s+(-\w*[rR]\w*f|-\w*f\w*[rR]|-[rR]\s+-f|-f\s+-[rR]|--recursive|--force)"), "delete files recursively"),
    (re.compile(r"(^|[;&|(]\s*|\s)(sudo|doas|su)\s"), "run something as administrator"),
    (re.compile(r"\bgit\s+push\b[^;&|]*(\s--force\b|\s--force-with-lease\b|\s-f\b|\s--mirror\b|\s--delete\b|\s-d\b|\s\+\S|\s:\S)"),
     "force-push or delete a remote branch"),
    (re.compile(r"\bgit\s+(reset\s+--hard|clean\s+-\w*f|checkout\s+--\s|restore\s|branch\s+-D|stash\s+(drop|clear)|filter-branch|filter-repo|reflog\s+expire)"),
     "throw away work in git"),
    (re.compile(r"\b(curl|wget|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)\b[^;&]*\|\s*(sudo\s+)?(\w*sh|python3?|node|iex|Invoke-Expression)\b", re.I),
     "run a script straight from the internet"),
    (re.compile(r"\b(DROP|TRUNCATE)\s+(TABLE|DATABASE|SCHEMA)\b|\bDELETE\s+FROM\s+\w+\s*;?\s*$", re.I), "delete database data"),
    (re.compile(r"\bmkfs\b|\bdd\s[^;&|]*\bof=/dev/|>\s*/dev/(sd|disk|nvme)|\bdiskutil\s+(erase|partition)|\bformat\s+[a-z]:", re.I),
     "write to a disk directly"),
    (re.compile(r"\bchmod\s+(-R\s+)?[0-7]?777\b|\bchown\s+-R\b"), "change file permissions widely"),
    (re.compile(r"\b(gh\s+repo\s+(delete|edit\s[^;&|]*--visibility)|gh\s+secret\s|gh\s+release\s+delete|npm\s+publish|twine\s+upload|cargo\s+publish)\b"),
     "publish, delete or change something on GitHub or a package registry"),
    # Windows: PowerShell and cmd forms of the same things.
    (re.compile(r"\b(Remove-Item|ri|rm|rmdir|rd|del|erase)\b[^;&|]*\s-(Recurse|r)\b|\b(rmdir|rd|del|erase)\s+(/\w\s+)*/s\b", re.I),
     "delete files recursively"),
    (re.compile(r"\bStart-Process\b[^;&|]*-Verb\s+RunAs\b|\brunas\s+/user", re.I), "run something as administrator"),
    (re.compile(r"\b(Format-Volume|Clear-Disk|Remove-Partition|Initialize-Disk)\b|\bdiskpart\b", re.I),
     "write to a disk directly"),
    (re.compile(r"\bSet-ExecutionPolicy\b[^;&|]*\b(Unrestricted|Bypass)\b|\bicacls\b[^;&|]*\b(Everyone|\*S-1-1-0):\(?F", re.I),
     "change file permissions widely"),
]
# Files whose change can leak a secret, change CI, or change what the agent itself is allowed to do.
_RISKY_PATH = re.compile(
    r"(^|[/\\\s])(\.env(\.[^/\\\s]*)?|\.ssh[/\\]|\.aws[/\\]|\.npmrc|\.pypirc|\.netrc|id_(rsa|ed25519|ecdsa)"
    r"|\.github[/\\]workflows[/\\]|\.claude[/\\]settings[^/\\\s]*\.json|\.codex[/\\]|hooks\.json|\.git[/\\]hooks[/\\])", re.I)


MAX_CHECKED = 16000


def risky(payload: dict) -> str:
    """Why this request must not be approved from a phone, or '' if it can be."""
    tool_input = payload.get("tool_input") or payload.get("input") or {}
    texts = []
    if isinstance(tool_input, dict):
        for key in ("command", "cmd", "file_path", "path", "notebook_path"):
            value = tool_input.get(key)
            if value:
                texts.append(" ".join(value) if isinstance(value, list) else str(value))
    elif tool_input:
        texts.append(str(tool_input))
    tool = str(payload.get("tool_name") or "")
    for text in texts:
        if "*** Begin Patch" in text:
            # A patch is file contents, not a command: only the files it touches matter.
            paths = re.findall(r"^\*\*\* (?:Add|Update|Delete|Move to:?) ?(?:File: )?(.+)$", text, re.M)
            if any(_RISKY_PATH.search(p) for p in paths):
                return "change secrets, CI or the agent's own settings"
            # Whatever runs around the patch (apply_patch <<'EOF' ... EOF; rm -rf x) is still a command.
            text = re.sub(r"\*\*\* Begin Patch.*?(\*\*\* End Patch|\Z)", " ", text, flags=re.S)
            if not text.strip():
                continue
        if len(text) > MAX_CHECKED:
            # Checking is quadratic on some inputs, and padding could hide a command past any cut-off.
            return "run a command too long to check"
        for pattern, why in _RISKY_COMMANDS:
            if pattern.search(text):
                return why
        if tool not in ("Bash", "PowerShell", "shell", "exec_command") and _RISKY_PATH.search(text):
            return "change secrets, CI or the agent's own settings"
    return ""


def _remember(what: str, answer: str) -> None:
    def change(d):
        log = d.setdefault("phone_log", [])
        log.append({"at": time.time(), "what": redact.shorten(what, 80), "answer": answer})
        del log[:-50]
    state.update(change)


def decision_json(behavior: str, message: str = "") -> str:
    decision = {"behavior": behavior}
    if behavior == "deny" and message:
        decision["message"] = message
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}})


def handle_permission(payload: dict):
    """Hook body for PermissionRequest. Returns JSON to print, or None to leave it to the agent."""
    cfg = config()
    if not cfg.get("active"):
        return None
    project = (payload.get("cwd") or "").rstrip("/\\").split("/")[-1].split("\\")[-1] or "your project"
    what = redact.shorten(redact.mask(describe_tool(payload)), 300)
    why = risky(payload)
    if why:
        _remember(what, "held")
        try:
            publish(cfg, f"Agent in {project} wants to {why}",
                    what + "\n\nafk doesn't approve this from a phone. It's denied for now; "
                           "the agent carries on with other work and leaves it for you.", priority="high", tags="no_entry")
        except (urllib.error.URLError, OSError):
            pass
        return decision_json("deny", f"afk doesn't approve requests to {why} from a phone, so this was denied. "
                                     "Don't retry it or look for a way around it. Carry on with other work, and "
                                     "leave a note so the person can run it themselves when they're back.")
    try:
        answer = ask(cfg, f"Agent in {project} wants permission", what)
    except (urllib.error.URLError, OSError) as e:
        state.log(f"permission: couldn't reach ntfy ({e.__class__.__name__})")
        return decision_json("deny", "afk couldn't reach the phone, so this was denied. Try a way that doesn't need this permission, or stop and leave a note.")
    state.log(f"permission: {answer or 'no answer'} for {redact.shorten(what, 80)}")
    _remember(what, answer or "no answer")
    if answer == "allow":
        return decision_json("allow")
    if answer == "deny":
        return decision_json("deny", "Denied from the phone. Don't retry the same action; find another way or stop and leave a note.")
    return decision_json("deny", "Nobody answered on the phone in time, so afk denied this. Carry on with work that doesn't need it, or stop and leave a note for when they're back.")


def notify(title: str, body: str) -> bool:
    cfg = config()
    if not cfg.get("active"):
        return False
    try:
        publish(cfg, title, body)
        return True
    except (urllib.error.URLError, OSError):
        return False

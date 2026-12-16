"""Phone approvals through ntfy (https://ntfy.sh), for when the agent's own app can't.

How it works: afk sends a notification to a private topic with Allow and Deny
buttons. Tapping a button posts a short reply to a second private topic, which
afk is polling. No account is needed; the topic names are long random strings,
so they work like passwords. Anything that isn't answered in time is denied.
"""

import json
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


def poll_reply(cfg: dict, request_id: str, since: int, timeout: int, interval: float = 3.0):
    """Return 'allow', 'deny' or None when nobody answered in time."""
    deadline = time.time() + timeout
    url = f"{cfg['server']}/{cfg['reply']}/json?poll=1&since={since}"
    while time.time() < deadline:
        try:
            req = urllib.request.Request(url, headers=_headers(cfg))
            with urllib.request.urlopen(req, timeout=15) as resp:
                for line in resp.read().decode("utf-8", "replace").splitlines():
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    words = (event.get("message") or "").split()
                    if len(words) == 2 and words[1] == request_id and words[0] in ("allow", "deny"):
                        return words[0]
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(interval)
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
    try:
        answer = ask(cfg, f"Agent in {project} wants permission", what)
    except (urllib.error.URLError, OSError) as e:
        state.log(f"permission: couldn't reach ntfy ({e.__class__.__name__})")
        return decision_json("deny", "afk couldn't reach the phone, so this was denied. Try a way that doesn't need this permission, or stop and leave a note.")
    state.log(f"permission: {answer or 'no answer'} for {redact.shorten(what, 80)}")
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

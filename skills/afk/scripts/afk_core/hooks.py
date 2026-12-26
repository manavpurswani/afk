"""What afk does on its own, from the agent's hooks.

Every handler here must be quick, must never crash the agent, and must print
nothing unless it's answering a permission request. Errors go to ~/.afk/afk.log.
"""

import json
import sys

from . import gitops, power, remote, sessions, state

TURN_SECONDS = 3 * 3600  # a single turn longer than this is unusual; the hold ends anyway


def settings() -> dict:
    defaults = {"auto_awake": True, "checkpoints": True, "battery_floor": power.DEFAULT_BATTERY_FLOOR}
    defaults.update(state.load().get("settings") or {})
    return defaults


def seen(agent: str) -> None:
    """Note that this agent's hooks ran, so `afk doctor` can tell they're installed and trusted."""
    import time
    state.update(lambda d: d.setdefault("hooks_seen", {}).__setitem__(agent or "unknown", time.time()))


def read_payload() -> dict:
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}


def run(event: str, agent_hint: str = "") -> int:
    payload = read_payload()
    try:
        out = _handle(event, payload, agent_hint)
        if out:
            sys.stdout.write(out + "\n")
    except Exception as e:  # never break the agent
        state.log(f"hook {event} failed: {e.__class__.__name__}: {e}")
    return 0


def _handle(event: str, payload: dict, agent_hint: str):
    cfg = settings()
    cwd = payload.get("cwd") or "."
    if event == "session-start":
        sessions.record(payload, agent_hint)
        seen(agent_hint)
    elif event == "prompt":
        seen(agent_hint)
        if cfg["auto_awake"]:
            power.start_hold("turn", TURN_SECONDS, reason="agent working")
        if not state.load().get("last_session"):
            sessions.record(payload, agent_hint)
    elif event == "stop":
        power.stop_hold("turn")
        if cfg["checkpoints"]:
            gitops.checkpoint(cwd)
        if remote.config().get("active"):
            last = payload.get("last_assistant_message") or ""
            remote.notify("Agent finished its turn", last[-400:] or "It's waiting for you.")
    elif event == "session-end":
        power.stop_hold("turn")
    elif event == "permission":
        return remote.handle_permission(payload)
    return None

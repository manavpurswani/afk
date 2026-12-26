"""Knowing which agent session is running, and moving it out of the editor.

Detach works like this: afk starts a small waiter process that outlives the
editor. When the agent process running inside the editor exits (because the
person closed the window), the waiter reopens the same conversation in a
background terminal session (tmux or screen on macOS and Linux, a separate
console window on Windows) with a prompt telling it to carry on. Waiting for
the old process first means two copies never drive the same conversation.
"""

import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import time

from . import power, state

SYSTEM = platform.system()
AGENTS = ("claude", "codex")


def _parent_of(pid: int):
    """Return (ppid, command) for pid, or (None, '')."""
    try:
        if SYSTEM == "Windows":
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}'; \"$($p.ParentProcessId)|$($p.CommandLine)\""],
                capture_output=True, text=True, timeout=15).stdout.strip()
            ppid, _, cmd = out.partition("|")
            return (int(ppid) if ppid.isdigit() else None), cmd
        if os.path.isdir("/proc/self"):  # Linux: no need for ps, which minimal systems lack
            try:
                with open(f"/proc/{int(pid)}/stat") as f:
                    ppid = int(f.read().rsplit(")", 1)[1].split()[1])
                with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
                    cmd = f.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
                return ppid, cmd
            except FileNotFoundError:
                return None, ""
            except (OSError, IndexError, ValueError):
                pass
        out = subprocess.run(["ps", "-o", "ppid=,command=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        if not out:
            return None, ""
        ppid, _, cmd = out.partition(" ")
        return (int(ppid) if ppid.strip().isdigit() else None), cmd.strip()
    except (OSError, subprocess.SubprocessError, ValueError):
        return None, ""


def agent_of(command: str) -> str:
    """'claude' or 'codex' when a process command line is one of the agents, else ''."""
    low = (command or "").lower()
    if not low or "afk.py" in low:
        return ""
    first = re.split(r"[\\/]", low.split()[0])[-1]
    if first.startswith("claude") or "claude-code" in low:
        return "claude"
    if first.startswith("codex") or "@openai/codex" in low:
        return "codex"
    return ""


def find_agent_process(start_pid: int = None):
    """Walk up from this process to the claude or codex process that ran the hook."""
    pid = start_pid or os.getppid()
    for _ in range(8):
        if not pid or pid <= 1:
            break
        ppid, cmd = _parent_of(pid)
        agent = agent_of(cmd)
        if agent:
            return {"pid": pid, "agent": agent, "command": cmd[:200]}
        pid = ppid
    return None


def record(payload: dict, agent_hint: str = "") -> dict:
    session_id = payload.get("session_id") or payload.get("sessionId") or ""
    found = find_agent_process()
    agent = (found or {}).get("agent") or agent_hint or ("claude" if os.environ.get("CLAUDE_PROJECT_DIR") else "codex")
    entry = {"session_id": session_id, "agent": agent, "cwd": payload.get("cwd") or os.getcwd(),
             "pid": (found or {}).get("pid"), "started": time.time(),
             "transcript": payload.get("transcript_path") or ""}

    def change(d):
        sessions = d.setdefault("sessions", {})
        if session_id:
            sessions[session_id] = entry
        # Keep the 20 most recent.
        for old in sorted(sessions, key=lambda k: sessions[k].get("started", 0))[:-20]:
            sessions.pop(old, None)
        d["last_session"] = session_id
    state.update(change)
    return entry


def latest(cwd: str = None) -> dict:
    data = state.load()
    sessions = data.get("sessions", {})
    candidates = sorted(sessions.values(), key=lambda s: s.get("started", 0), reverse=True)
    if cwd:
        cwd = os.path.realpath(cwd)
        for s in candidates:
            if os.path.realpath(s.get("cwd") or "") == cwd:
                return s
    return candidates[0] if candidates else {}


def resume_command(session: dict, prompt: str, extra_args=None, background: bool = False) -> list:
    agent = session.get("agent", "claude")
    sid = session.get("session_id")
    extra = list(extra_args or [])
    if agent == "codex":
        return ["codex", "resume", *([sid] if sid else ["--last"]), *extra, prompt]
    # --bg hands the conversation to Claude Code's own background service, which
    # keeps it running with no terminal or editor open, and across sleep.
    return ["claude", *(["--resume", sid] if sid else ["--continue"]), *(["--bg"] if background else []), *extra, prompt]


def claude_has_background() -> bool:
    """True when this Claude Code can run sessions in its background service (claude --bg)."""
    if not shutil.which("claude"):
        return False
    try:
        out = subprocess.run(["claude", "--help"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    return "--bg" in (out.stdout + out.stderr)


def _screen_usable() -> bool:
    # The screen that ships with macOS fails outright for usernames longer than
    # about 20 characters ("LoginName too long"), so check it before relying on it.
    try:
        out = subprocess.run(["screen", "-ls"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return "too long" not in (out.stdout + out.stderr)


def multiplexer():
    if shutil.which("tmux"):
        return "tmux"
    if shutil.which("screen") and _screen_usable():
        return "screen"
    return None


def terminal_app_script(cwd: str, cmd: list) -> list:
    """macOS fallback: open the session in a new Terminal window (independent of the editor)."""
    line = f"cd {shlex.quote(cwd)} && {' '.join(shlex.quote(c) for c in cmd)}"
    escaped = line.replace("\\", "\\\\").replace('"', '\\"')
    return ["osascript", "-e", f'tell application "Terminal" to do script "{escaped}"']


def launch_command(name: str, cwd: str, cmd: list) -> list:
    """The command that starts `cmd` in a background terminal session called `name`."""
    if SYSTEM == "Windows":
        return []  # handled in launch()
    tool = multiplexer()
    inner = f"cd {shlex.quote(cwd)} && {' '.join(shlex.quote(c) for c in cmd)}; exec $SHELL -l"
    if tool == "tmux":
        return ["tmux", "new-session", "-d", "-s", name, "sh", "-c", inner]
    if tool == "screen":
        return ["screen", "-dmS", name, "sh", "-c", inner]
    return []


def launch(name: str, cwd: str, cmd: list, mode: str = "") -> dict:
    if mode == "claude-bg":
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
        if proc.returncode != 0:
            return {"ok": False, "why": (proc.stderr or proc.stdout).strip()[-400:]}
        sid = cmd[cmd.index("--resume") + 1] if "--resume" in cmd else ""
        return {"ok": True, "attach": f"claude attach {sid}" if sid else "claude agents"}
    if SYSTEM == "Windows":
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
        try:
            subprocess.Popen(cmd, cwd=cwd, creationflags=flags)
        except OSError:
            subprocess.Popen(cmd, cwd=cwd, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        return {"ok": True, "attach": "Look for the new terminal window."}
    full = launch_command(name, cwd, cmd)
    if not full and SYSTEM == "Darwin":
        proc = subprocess.run(terminal_app_script(cwd, cmd), capture_output=True, text=True)
        if proc.returncode != 0:
            return {"ok": False, "why": (proc.stderr or proc.stdout).strip()}
        return {"ok": True, "attach": "It's in a new Terminal window."}
    if not full:
        return {"ok": False, "why": "Neither tmux nor a working screen is installed."}
    proc = subprocess.run(full, capture_output=True, text=True)
    if proc.returncode != 0:
        return {"ok": False, "why": (proc.stderr or proc.stdout).strip()}
    attach = f"tmux attach -t {name}" if full[0] == "tmux" else f"screen -r {name}"
    return {"ok": True, "attach": attach}


def plan_detach(session: dict, prompt: str, extra_args=None) -> dict:
    if not session:
        return {"ok": False, "why": "afk hasn't seen a session here yet. Its hooks record sessions when they start; "
                                    "start a new session or check that the hooks are installed (afk doctor)."}
    if session.get("agent", "claude") == "claude" and claude_has_background():
        sid = session.get("session_id") or ""
        return {"ok": True, "mode": "claude-bg", "name": f"afk-{(sid or 'last')[:8]}",
                "cmd": resume_command(session, prompt, extra_args, background=True),
                "cwd": session.get("cwd"), "pid": session.get("pid"),
                "attach": f"claude attach {sid}" if sid else "claude agents"}
    if SYSTEM == "Linux" and not multiplexer():
        return {"ok": False, "why": "Detach needs tmux or screen. Install one (for example sudo apt install tmux) and try again."}
    name = f"afk-{(session.get('session_id') or 'last')[:8]}"
    cmd = resume_command(session, prompt, extra_args)
    return {"ok": True, "name": name, "cmd": cmd, "cwd": session.get("cwd"), "pid": session.get("pid")}


def start_detach(plan: dict, wait_minutes: int = 30) -> dict:
    """Spawn the waiter. It launches the background session once the editor's agent exits."""
    spec = json.dumps({"name": plan["name"], "cwd": plan["cwd"], "cmd": plan["cmd"], "mode": plan.get("mode", ""),
                       "pid": plan.get("pid"), "deadline": time.time() + wait_minutes * 60})
    waiter = [sys.executable, power.ENTRY, "_detach-wait", spec]
    pid = power.spawn_detached(waiter)
    state.update(lambda d: d.__setitem__("detach", {"waiter": pid, **json.loads(spec)}))
    return {"ok": True, "waiter": pid}


def detach_wait(spec_json: str) -> None:
    spec = json.loads(spec_json)
    pid = spec.get("pid")
    deadline = spec.get("deadline", time.time() + 1800)
    if not pid:
        state.log("detach: no agent pid known; not launching, to avoid two copies of one session")
        return
    while time.time() < deadline and power.pid_alive(int(pid)):
        time.sleep(2)
    if power.pid_alive(int(pid)):
        state.log("detach: editor session still open at the deadline; gave up")
        state.update(lambda d: d.get("detach", {}).__setitem__("result", "editor never closed"))
        return
    time.sleep(2)
    result = launch(spec["name"], spec["cwd"], spec["cmd"], spec.get("mode", ""))
    state.log(f"detach: launched {spec['name']}: {result}")
    state.update(lambda d: d.get("detach", {}).__setitem__("result", result))
    try:
        from . import remote
        if result.get("ok"):
            remote.notify("Session moved to the background", f"It's running as {spec['name']}. {result.get('attach', '')}")
    except Exception:
        pass


def background_sessions() -> list:
    out = []
    tool = multiplexer() if SYSTEM != "Windows" else None
    if tool == "tmux":
        text = subprocess.run(["tmux", "ls"], capture_output=True, text=True).stdout
        out = [line.split(":")[0] for line in text.splitlines() if line.startswith("afk-")]
    elif tool == "screen":
        text = subprocess.run(["screen", "-ls"], capture_output=True, text=True).stdout
        out = [line.split()[0] for line in text.splitlines() if ".afk-" in line]
    return out

"""Run the SessionStart hook exactly as written in hooks/*.json, through the shell each agent uses,
and check that afk recorded it. CI runs this on every OS, so a quoting or shell mistake in the hook
files (PowerShell 5.1 has no ||, Git Bash on Windows) fails the build. It only records a session in
a temporary AFK_HOME; it never touches power settings.

Usage: python tests/run_hook_commands.py
"""
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WINDOWS = platform.system() == "Windows"


def shells_for(agent):
    if not WINDOWS:
        return [("sh", ["sh", "-c"], "command")]
    out = []
    git_bash = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Git", "bin", "bash.exe")
    bash = git_bash if os.path.exists(git_bash) else None  # not System32\bash.exe, which is WSL
    if agent == "claude" and bash:
        out.append(("git bash", [bash, "-c"], "command"))
    if agent == "codex":
        for exe in ("powershell", "pwsh"):
            if shutil.which(exe):
                out.append((exe, [exe, "-NoProfile", "-NonInteractive", "-Command"], "commandWindows"))
    return out


def main():
    failures = 0
    for agent, var in (("claude", "CLAUDE_PLUGIN_ROOT"), ("codex", "PLUGIN_ROOT")):
        hooks = json.load(open(os.path.join(ROOT, "hooks", f"{agent}-hooks.json")))
        handler = hooks["hooks"]["SessionStart"][0]["hooks"][0]
        for name, argv, field in shells_for(agent):
            home = tempfile.mkdtemp()
            text = handler[field].replace("${" + var + "}", ROOT)
            if WINDOWS and name == "git bash":
                text = text.replace("\\", "/")
            env = dict(os.environ, AFK_HOME=home, CODEX_HOME=os.path.join(home, "codex"))
            payload = json.dumps({"session_id": f"ci-{agent}-{name}", "cwd": ROOT, "hook_event_name": "SessionStart"})
            proc = subprocess.run(argv + [text], input=payload, capture_output=True, text=True, env=env, timeout=120)
            state_file = os.path.join(home, "state.json")
            seen = os.path.exists(state_file) and agent in (json.load(open(state_file)).get("hooks_seen") or {})
            ok = proc.returncode == 0 and seen
            failures += not ok
            print(f"{'ok  ' if ok else 'FAIL'} {agent} via {name}: exit {proc.returncode}, recorded {seen}"
                  + ("" if ok else f"\n  stdout: {proc.stdout[-500:]}\n  stderr: {proc.stderr[-500:]}"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

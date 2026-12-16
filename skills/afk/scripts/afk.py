#!/usr/bin/env python3
"""afk: keep a coding agent working while you're away from the keyboard.

Run `python3 afk.py --help` for the commands. The /afk skill (Claude Code) and
$afk skill (Codex) call this script; you can also run it yourself.
Standard library only, so it runs anywhere Python 3.9+ does.
"""

import argparse
import json
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # works under python3 -I too

from afk_core import __version__, away, envfiles, gitops, hooks, power, remote, sessions, state  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def say(text=""):
    print(text)


def _until(ts):
    return time.strftime("%H:%M", time.localtime(ts)) if ts else "?"


# ---------------------------------------------------------------- commands

def cmd_status(args):
    holds = power.active_holds()
    data = state.load()
    rem = data.get("remote") or {}
    say(f"afk {__version__} on {power.SYSTEM}")
    say("Keeping awake: " + (", ".join(f"{k} until {_until(v['until'])}" for k, v in holds.items()) or "no"))
    if power.mac_sleep_disabled():
        say("Mac lid-close sleep: DISABLED (run `afk back` to restore)")
    if data.get("lid_windows_original") is not None:
        say("Windows lid setting: changed, restored by `afk back`")
    say("Phone approvals: " + ("on" if rem.get("active") else ("set up, off" if rem else "not set up")))
    det = data.get("detach")
    if det:
        say(f"Detach: {det.get('name')} - {det.get('result') or 'waiting for the editor to close'}")
    bg = sessions.background_sessions()
    if bg:
        say("Background sessions: " + ", ".join(bg))
    return 0


def cmd_stay(args):
    seconds = int(args.hours * 3600)
    result = power.start_hold("stay", seconds, reason="afk stay")
    if not result["ok"]:
        say(result["why"])
        return 1
    say(f"Keeping this computer awake until {_until(result['until'])} or `afk back`.")
    if args.lock:
        lock = power.lock_screen()
        say(lock.get("note") or ("Screen locked." if lock["ok"] else lock.get("why", "Couldn't lock the screen.")))
    return 0


def cmd_lock(args):
    lock = power.lock_screen()
    say(lock.get("note") or ("Screen locked." if lock["ok"] else lock.get("why", "Couldn't lock the screen.")))
    return 0 if lock["ok"] else 1


def cmd_lid(args):
    if args.action == "mac-force":
        r = power.mac_force(args.hours, args.allow_battery)
        say("Lid-close sleep is off until " + _until(r["until"]) + ", then it switches back on its own."
            if r["ok"] else r["why"])
        return 0 if r["ok"] else 1
    if args.action == "mac-restore":
        r = power.mac_force_restore()
        say("Lid-close sleep restored." if r["ok"] else r["why"] + (f"\n  {r['command']}" if r.get("command") else ""))
        return 0 if r["ok"] else 1
    if args.action == "plan":
        say(json.dumps(power.lid_plan(args.hours, args.allow_battery), indent=2))
        return 0
    r = power.lid_start(args.hours, args.allow_battery)
    say(r["say"])
    if r.get("needs_sudo"):
        say("Run this in a terminal (it asks for your password):")
        say("  " + r["command"])
        return 2
    return 0 if r["ok"] else 1


def cmd_remote(args):
    if args.action == "setup":
        cfg = remote.setup(args.server)
        say("Phone approvals are set up. On your phone:")
        say("  1. Install the ntfy app (App Store or Google Play).")
        say(f"  2. Subscribe to this topic: {cfg['topic']}")
        say(f"     (or open {remote.subscribe_url(cfg)} on the phone)")
        say("  3. Run `afk remote test` and tap Allow.")
        say("The topic name works like a password: don't share it.")
        return 0
    if args.action in ("on", "off"):
        cfg = remote.set_active(args.action == "on", args.timeout)
        say(f"Phone approvals {args.action}." + (f" Unanswered requests are denied after {cfg['timeout'] // 60} min."
                                                if args.action == "on" else ""))
        return 0
    if args.action == "test":
        cfg = remote.config()
        if not cfg:
            say("Not set up yet. Run: afk remote setup")
            return 1
        say("Sent a test notification. Tap Allow or Deny on your phone (waiting up to 2 minutes)...")
        answer = remote.ask(cfg, "afk test", "Tap Allow to confirm phone approvals work.", timeout=120)
        say({"allow": "Got Allow. It works.", "deny": "Got Deny. It works."}.get(answer, "No answer arrived. Check the topic name in the app."))
        return 0 if answer else 1
    if args.action == "notify":
        ok = remote.notify(args.title or "afk", args.message or "")
        return 0 if ok else 1
    cfg = remote.config()
    say(json.dumps({k: v for k, v in cfg.items() if k not in ("token",)}, indent=2) if cfg else "Not set up.")
    return 0


def cmd_detach(args):
    session = (state.load().get("sessions", {}).get(args.session) if args.session
               else sessions.latest(args.cwd or os.getcwd()))
    plan = sessions.plan_detach(session or {}, args.prompt, args.extra)
    if not plan["ok"]:
        say(plan["why"])
        return 1
    if not plan.get("pid"):
        say("afk couldn't find the running agent process, so it won't start a second copy on its own.")
        say("Close the editor, then run this in a terminal:")
        say("  " + " ".join(sessions.launch_command(plan["name"], plan["cwd"], plan["cmd"])
                            or plan["cmd"]))
        return 2
    sessions.start_detach(plan, args.wait_minutes)
    say(f"Ready. Close the editor within {args.wait_minutes} minutes and the session continues in the background as {plan['name']}.")
    tool = sessions.multiplexer()
    if tool:
        say("To look at it later: " + (f"tmux attach -t {plan['name']}" if tool == "tmux" else f"screen -r {plan['name']}"))
    elif power.SYSTEM == "Darwin":
        say("It will open in a new Terminal window. (For a fully hidden session, install tmux: brew install tmux.)")
    return 0


def cmd_away(args):
    with open(args.handoff, encoding="utf-8") as f:
        handoff = f.read()
    made = gitops.make_away_branch(args.cwd or os.getcwd(), handoff, args.branch)
    if not made["ok"]:
        say(made["why"])
        for hit in made.get("hits", []):
            say("  - " + hit)
        return 1
    repo, branch = made["repo"], made["branch"]
    say(f"Saved the work to branch {branch} (your current branch {made['from']} and files are unchanged).")
    state.update(lambda d: d.__setitem__("away", {"branch": branch, "repo": repo, "runner": args.runner, "at": time.time()}))
    if args.no_push or args.runner == "none":
        say("Not pushed (as asked).")
        return 0
    pushed = gitops.push_branch(repo, branch)
    if not pushed["ok"]:
        say(pushed["why"])
        return 1
    say(f"Pushed {branch}.")
    if args.runner == "claude-cloud":
        r = away.claude_cloud(repo, branch)
        say(r["output"] or ("Started." if r["ok"] else "Failed."))
        say("To bring it back: " + r["back"])
        return 0 if r["ok"] else 1
    if args.runner == "codex-cloud":
        say("Codex has no command to start a cloud task from here. Paste this into Codex (chatgpt.com/codex, the app, or the phone):")
        say("")
        say(away.codex_cloud_prompt(branch, gitops.remote_url(repo)))
        return 0
    if args.runner == "actions":
        ready = away.actions_ready(repo)
        if not ready["on_default_branch"]:
            say(f"The afk workflow isn't on {ready['default_branch']} yet. Run `afk actions install`, commit and push it, then try again.")
            return 1
        r = away.dispatch_actions(repo, branch, args.agent)
        say(r["output"] or ("Started on GitHub Actions." if r["ok"] else "Failed."))
        say("To check on it: " + r["back"])
        return 0 if r["ok"] else 1
    return 0


def cmd_actions(args):
    repo = gitops.repo_root(args.cwd or os.getcwd())
    if not repo:
        say("Not a git repository.")
        return 1
    if args.action == "install":
        path = away.install_workflow(repo)
        say(f"Wrote {os.path.relpath(path, repo)}. Commit and push it to the default branch so GitHub can run it.")
        say("It bills an API key, not your subscription. Add the key as a repository secret (gh asks for the value; afk never sees it):")
        say("  gh secret set ANTHROPIC_API_KEY     # for Claude")
        say("  gh secret set OPENAI_API_KEY        # for Codex")
        say("If the project needs its .env, store the whole file as one secret:")
        say("  gh secret set AFK_ENV_FILE < .env")
        return 0
    ready = away.actions_ready(repo)
    have = away.existing_secrets(repo)
    say(json.dumps({**ready, "secrets_set": have}, indent=2))
    return 0


def cmd_env(args):
    repo = gitops.repo_root(args.cwd or os.getcwd()) or (args.cwd or os.getcwd())
    found = envfiles.scan(repo)
    if args.json:
        say(json.dumps(found, indent=2))
        return 0
    if not found:
        say("No .env files at the repository root.")
        return 0
    for item in found:
        flag = "  <- looks like a live key" if item["looks_live"] else ""
        say(f"{item['file']}: {item['name']}{' (empty)' if item['empty'] else ''}{flag}")
    return 0


def cmd_checkpoint(args):
    cwd = args.cwd or os.getcwd()
    if args.action == "now":
        r = gitops.checkpoint(cwd)
        say(r.get("skipped") or (f"Checkpoint saved ({r['commit'][:9]})." if r["ok"] else r["why"]))
        return 0 if r["ok"] else 1
    items = gitops.checkpoints(cwd)
    if not items:
        say("No checkpoints in this repository yet.")
        return 0
    for item in items:
        say(f"{item['ref']}  {item['commit'][:9]}  {item['when']}  {' '.join(item['files'])}")
    say("To see one: git diff HEAD refs/afk/checkpoint   To restore its files: git restore --source refs/afk/checkpoint -- .")
    return 0


def cmd_back(args):
    stopped = [name for name in ("stay", "lid", "turn") if power.stop_hold(name)]
    lid_win = power.lid_restore_windows() if power.SYSTEM == "Windows" else False
    data = state.load()
    rem = data.get("remote") or {}
    if rem.get("active"):
        remote.set_active(False)
    say("Welcome back.")
    say("Normal sleep is back on." if stopped or lid_win else "Nothing was holding the computer awake.")
    if power.mac_sleep_disabled():
        say("Your Mac still won't sleep with the lid closed. Restore it with:")
        say(f'  sudo "{sys.executable}" "{power.ENTRY}" lid mac-restore')
    if rem.get("active"):
        say("Phone approvals are off again.")
    det = data.get("detach")
    if det:
        say(f"Detached session {det.get('name')}: {det.get('result') or 'still waiting for the editor to close'}")
    bg = sessions.background_sessions()
    if bg:
        tool = sessions.multiplexer()
        for name in bg:
            say(f"Background session {name}: " + (f"tmux attach -t {name}" if tool == "tmux" else f"screen -r {name}"))
    trip = data.get("away")
    if trip:
        say(f"Handed off on branch {trip.get('branch')} via {trip.get('runner')}.")
        if trip.get("runner") == "claude-cloud":
            say("  Bring it back: claude --teleport")
        elif trip.get("runner") == "actions":
            say(f"  Check: gh pr list --head {trip.get('branch')}")
        say(f"  Or look at the branch: git fetch origin && git log --oneline HEAD..origin/{trip.get('branch')}")
        state.update(lambda d: d.__setitem__("last_away", d.pop("away", None)))
    cps = gitops.checkpoints(args.cwd or os.getcwd())
    if cps:
        say(f"Latest checkpoint here: {cps[0]['commit'][:9]} ({cps[0]['when']}).")
    return 0


def codex_home():
    return os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")


def codex_hooks_block():
    py = sys.executable or "python3"
    script = os.path.abspath(__file__)

    def entry(event, timeout=None):
        handler = {"type": "command", "command": f'"{py}" "{script}" hook {event} --agent codex'}
        if timeout:
            handler["timeout"] = timeout
        return [{"hooks": [handler]}]
    return {"SessionStart": entry("session-start", 10), "UserPromptSubmit": entry("prompt", 10),
            "Stop": entry("stop", 30), "SessionEnd": entry("session-end", 3),
            "PermissionRequest": entry("permission", 600)}


def cmd_setup(args):
    if args.agent != "codex":
        say("Claude Code loads afk's hooks from the plugin itself; there's nothing to set up.")
        return 0
    path = os.path.join(codex_home(), "hooks.json")
    try:
        with open(path, encoding="utf-8") as f:
            current = json.load(f)
    except (OSError, ValueError):
        current = {}
    merged = json.loads(json.dumps(current or {}))
    hooks_obj = merged.setdefault("hooks", {})
    for event, groups in codex_hooks_block().items():
        kept = [g for g in hooks_obj.get(event, []) if "afk.py" not in json.dumps(g)]
        hooks_obj[event] = kept + groups
    if not args.write:
        say(f"This would update {path} to:")
        say(json.dumps(merged, indent=2))
        say("Run again with --write to apply it (the old file is kept as hooks.json.afk-backup).")
        return 0
    os.makedirs(codex_home(), exist_ok=True)
    if os.path.exists(path):
        shutil.copyfile(path, path + ".afk-backup")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2)
    say(f"Updated {path}. Start a new Codex session to load the hooks.")
    return 0


def cmd_settings(args):
    if args.key:
        value = {"true": True, "false": False, "on": True, "off": False}.get(str(args.value).lower(), args.value)
        state.update(lambda d: d.setdefault("settings", {}).__setitem__(args.key, value))
    say(json.dumps(hooks.settings(), indent=2))
    return 0


def cmd_doctor(args):
    checks = [("python", sys.version.split()[0]), ("system", power.SYSTEM)]
    checks.append(("keep-awake helper", "ok" if power.keeper_command(1) else "missing (Linux needs systemd-inhibit)"))
    fallback = {"Windows": "new console window", "Darwin": "Terminal window (tmux recommended)"}.get(power.SYSTEM, "missing")
    checks.append(("detach uses", sessions.multiplexer() or fallback))
    for tool in ("git", "gh", "claude", "codex"):
        checks.append((tool, "found" if shutil.which(tool) else "not found"))
    hooks_path = os.path.join(codex_home(), "hooks.json")
    try:
        codex_hooks = "installed" if "afk.py" in open(hooks_path, encoding="utf-8").read() else "not installed"
    except OSError:
        codex_hooks = "not installed"
    checks.append(("codex hooks", codex_hooks))
    seen = state.load().get("sessions", {})
    checks.append(("sessions seen by hooks", str(len(seen))))
    for name, value in checks:
        say(f"{name:24} {value}")
    return 0


def cmd_hook(args):
    return hooks.run(args.event, args.agent or "")


# ---------------------------------------------------------------- parser

def build_parser():
    p = argparse.ArgumentParser(prog="afk", description="Keep a coding agent working while you're away.")
    p.add_argument("--version", action="version", version=f"afk {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="what afk is doing right now").set_defaults(fn=cmd_status)

    s = sub.add_parser("stay", help="keep the computer awake (optionally lock the screen)")
    s.add_argument("--hours", type=float, default=4)
    s.add_argument("--lock", action="store_true")
    s.set_defaults(fn=cmd_stay)

    sub.add_parser("lock", help="lock the screen now").set_defaults(fn=cmd_lock)

    s = sub.add_parser("lid", help="keep working with the lid closed")
    s.add_argument("action", nargs="?", default="start", choices=["start", "plan", "mac-force", "mac-restore"])
    s.add_argument("--hours", type=float, default=2)
    s.add_argument("--allow-battery", action="store_true")
    s.set_defaults(fn=cmd_lid)

    s = sub.add_parser("remote", help="approve permission requests from your phone (ntfy)")
    s.add_argument("action", nargs="?", default="status", choices=["setup", "on", "off", "test", "status", "notify"])
    s.add_argument("--server", default=remote.DEFAULT_SERVER)
    s.add_argument("--timeout", type=int, help="seconds before an unanswered request is denied (max 570)")
    s.add_argument("--title")
    s.add_argument("--message")
    s.set_defaults(fn=cmd_remote)

    s = sub.add_parser("detach", help="keep the session running after you close the editor")
    s.add_argument("--prompt", default="The editor window was closed and afk moved this session to a background terminal. "
                                         "Carry on with the task you were working on.")
    s.add_argument("--wait-minutes", type=int, default=30)
    s.add_argument("--session")
    s.add_argument("--cwd")
    s.add_argument("--extra", nargs=argparse.REMAINDER, default=[], help="extra flags for the agent, e.g. --permission-mode acceptEdits")
    s.set_defaults(fn=cmd_detach)

    s = sub.add_parser("away", help="hand the work to a machine that stays on")
    s.add_argument("--handoff", required=True, help="file with the continuation notes (becomes AFK_HANDOFF.md on the branch)")
    s.add_argument("--runner", default="none", choices=["claude-cloud", "codex-cloud", "actions", "none"])
    s.add_argument("--agent", default="claude", choices=["claude", "codex"])
    s.add_argument("--branch")
    s.add_argument("--no-push", action="store_true")
    s.add_argument("--cwd")
    s.set_defaults(fn=cmd_away)

    s = sub.add_parser("actions", help="the optional GitHub Actions runner")
    s.add_argument("action", choices=["install", "status"])
    s.add_argument("--cwd")
    s.set_defaults(fn=cmd_actions)

    s = sub.add_parser("env", help="list .env variable names (never values) and flag live-looking keys")
    s.add_argument("--json", action="store_true")
    s.add_argument("--cwd")
    s.set_defaults(fn=cmd_env)

    s = sub.add_parser("checkpoint", help="the automatic local checkpoints")
    s.add_argument("action", nargs="?", default="list", choices=["list", "now"])
    s.add_argument("--cwd")
    s.set_defaults(fn=cmd_checkpoint)

    s = sub.add_parser("back", help="you're back: undo every change and show what happened")
    s.add_argument("--cwd")
    s.set_defaults(fn=cmd_back)

    s = sub.add_parser("setup", help="install afk's hooks for Codex")
    s.add_argument("agent", choices=["codex", "claude"])
    s.add_argument("--write", action="store_true")
    s.set_defaults(fn=cmd_setup)

    s = sub.add_parser("settings", help="show or change settings (auto_awake, checkpoints)")
    s.add_argument("key", nargs="?")
    s.add_argument("value", nargs="?")
    s.set_defaults(fn=cmd_settings)

    sub.add_parser("doctor", help="check what afk can do on this computer").set_defaults(fn=cmd_doctor)

    s = sub.add_parser("hook", help=argparse.SUPPRESS)
    s.add_argument("event", choices=["session-start", "prompt", "stop", "session-end", "permission"])
    s.add_argument("--agent", choices=["claude", "codex"])
    s.set_defaults(fn=cmd_hook)
    return p


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["_keeper"]:
        power.keeper_windows(int(argv[1]), "--restore-lid" in argv)
        return 0
    if argv[:1] == ["_detach-wait"]:
        sessions.detach_wait(argv[1])
        return 0
    args = build_parser().parse_args(argv)
    if getattr(args, "timeout", None):
        args.timeout = min(int(args.timeout), 570)
    return args.fn(args) or 0


if __name__ == "__main__":
    sys.exit(main())

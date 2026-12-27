#!/usr/bin/env python3
"""afk: keep a coding agent working while you're away from the keyboard.

Run `python3 afk.py --help` for the commands. The /afk skill (Claude Code) and
$afk skill (Codex) call this script; you can also run it yourself.
Standard library only, so it runs anywhere Python 3.9+ does.
"""

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # works under python3 -I too

from afk_core import __version__, away, envfiles, gitops, hooks, power, remote, sessions, state  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def say(text=""):
    print(text)


def _until(ts):
    if not ts:
        return "?"
    when, today = time.localtime(ts), time.localtime()
    clock = time.strftime("%H:%M", when)
    if when.tm_yday == today.tm_yday and when.tm_year == today.tm_year:
        return clock
    tomorrow = time.localtime(time.time() + 86400)
    if when.tm_yday == tomorrow.tm_yday and when.tm_year == tomorrow.tm_year:
        return "tomorrow " + clock
    return time.strftime("%a %d %b ", when) + clock


MAX_HOURS = 24


def _hours(text):
    """--hours: a number of hours above 0 and at most a day."""
    try:
        value = float(str(text).strip().rstrip("h"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{text}' isn't a number of hours (for example 2 or 0.5)")
    if not 0 < value <= MAX_HOURS:
        raise argparse.ArgumentTypeError(f"pick between a few minutes (0.1) and {MAX_HOURS} hours, not {text}")
    return value


# ---------------------------------------------------------------- commands

def cmd_status(args):
    holds = power.active_holds()
    data = state.load()
    rem = data.get("remote") or {}
    say(f"afk {__version__} on " + {"Darwin": "macOS"}.get(power.SYSTEM, power.SYSTEM))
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
    mark_left()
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
    if r.get("ok"):
        mark_left()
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
        if args.action == "on":
            mark_left()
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


def _shell_line(cmd: list) -> str:
    if power.SYSTEM == "Windows":
        return subprocess.list2cmdline(cmd)
    return " ".join(shlex.quote(c) for c in cmd)


def cmd_detach(args):
    session = (state.load().get("sessions", {}).get(args.session) if args.session
               else sessions.latest(args.cwd or os.getcwd()))
    plan = sessions.plan_detach(session or {}, args.prompt, args.extra)
    if not plan["ok"]:
        say(plan["why"])
        return 1
    background = plan.get("mode") == "claude-bg"
    if not plan.get("pid"):
        say("afk couldn't find the running agent process, so it won't start a second copy on its own.")
        say("Close the editor, then run this in a terminal:")
        line = plan["cmd"] if background else (sessions.launch_command(plan["name"], plan["cwd"], plan["cmd"]) or plan["cmd"])
        say("  " + _shell_line(line))
        return 2
    sessions.start_detach(plan, args.wait_minutes)
    mark_left()
    if background:
        say(f"Ready. Close the editor within {args.wait_minutes} minutes and Claude Code's own background service "
            "picks the conversation up. It keeps going with no editor or terminal open, and survives sleep.")
        say(f"To look at it later: {plan['attach']}   (or `claude agents` for the list)")
        return 0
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
    mark_left()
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
        if away.codex_has_cloud():
            r = away.codex_cloud(repo, branch)
            if r["ok"]:
                say("Started on Codex Cloud (codex exec --cloud). Follow it in Codex on the web or in the ChatGPT app.")
                say(f"Its output on this computer: {r['log']}")
                return 0
            say("Codex couldn't start the cloud task:")
            say("  " + r["why"].replace("\n", "\n  "))
            say("")
        say("Paste this into Codex on the web (chatgpt.com/codex), the ChatGPT app, or the phone:")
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


def mark_left() -> None:
    """Remember when they left (the first afk command of a trip), for the summary in `afk back`."""
    state.update(lambda d: d.setdefault("left_at", time.time()))


def _ago(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "less than a minute"
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60:02d} min"


def _detach_result(det: dict) -> str:
    result = det.get("result")
    if not result:
        return "still waiting for the editor to close"
    if isinstance(result, dict):
        return ("running. " + result.get("attach", "")) if result.get("ok") else ("didn't start: " + result.get("why", ""))
    return str(result)


def while_away_summary(cwd: str, since: float) -> list:
    lines = []
    repo = gitops.repo_root(cwd)
    if repo:
        commits = gitops.git(["log", f"--since=@{int(since)}", "--format=%h %s", "--branches", "--no-merges"], repo, check=False).splitlines()
        commits = [c for c in commits if c.strip()]
        dirty = [line for line in gitops.git(["status", "--porcelain"], repo, check=False).splitlines() if line.strip()]
        lines.append(f"{len(commits)} new commit{'s' if len(commits) != 1 else ''}"
                     + (f", newest: {commits[0]}" if commits else "")
                     + f"; {len(dirty)} file{'s' if len(dirty) != 1 else ''} changed and not committed.")
    asked = [e for e in state.load().get("phone_log", []) if e.get("at", 0) >= since]
    if asked:
        counts = {}
        for e in asked:
            counts[e["answer"]] = counts.get(e["answer"], 0) + 1
        names = {"allow": "allowed", "deny": "denied", "no answer": "unanswered (denied)", "held": "held for you"}
        lines.append(f"{len(asked)} permission request{'s' if len(asked) != 1 else ''} on the phone: "
                     + ", ".join(f"{n} {names.get(a, a)}" for a, n in counts.items()) + ".")
        held = [e["what"] for e in asked if e["answer"] == "held"]
        for what in held[:5]:
            lines.append(f"  Left for you: {what}")
    return lines


def cmd_back(args):
    stopped = [name for name in ("stay", "lid", "turn") if power.stop_hold(name)]
    lid_win = power.lid_restore_windows() if power.SYSTEM == "Windows" else False
    data = state.load()
    rem = data.get("remote") or {}
    if rem.get("active"):
        remote.set_active(False)
    left = data.get("left_at")
    say("Welcome back." + (f" You were away {_ago(time.time() - left)}." if left else ""))
    say("Normal sleep is back on." if stopped or lid_win else "Nothing was holding the computer awake.")
    if power.mac_sleep_disabled():
        say("Your Mac still won't sleep with the lid closed. It switches back by itself when the timer ends")
        say("or you unplug. To restore it now:")
        say(f'  sudo "{sys.executable}" "{power.ENTRY}" lid mac-restore')
    if rem.get("active"):
        say("Phone approvals are off again.")
    if left:
        for line in while_away_summary(args.cwd or os.getcwd(), left):
            say(line)
    det = data.get("detach")
    if det:
        if not det.get("result") and power.kill(int(det.get("waiter") or 0)):
            say("Detach is cancelled: closing the editor now ends the session as usual.")
        else:
            say(f"Detached session: {_detach_result(det)}")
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
        elif trip.get("runner") == "codex-cloud":
            say("  Check it in Codex on the web or in the ChatGPT app."
                + (f" Output here: {trip['codex_cloud']['log']}" if trip.get("codex_cloud") else ""))
        say(f"  Or look at the branch: git fetch origin && git log --oneline HEAD..origin/{trip.get('branch')}")
    cps = gitops.checkpoints(args.cwd or os.getcwd())
    if cps:
        say(f"Latest checkpoint here: {cps[0]['commit'][:9]} ({cps[0]['when']}).")

    def tidy(d):
        for key in ("away", "detach"):
            if d.get(key):
                d["last_" + key] = d.pop(key)
        d.pop("left_at", None)
    state.update(tidy)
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
    for event in list(hooks_obj):
        hooks_obj[event] = [g for g in hooks_obj.get(event, []) if "afk.py" not in json.dumps(g)]
        if not hooks_obj[event]:
            del hooks_obj[event]
    if not args.remove:
        for event, groups in codex_hooks_block().items():
            hooks_obj[event] = hooks_obj.get(event, []) + groups
    if not args.write:
        if not args.remove:
            say("If you installed afk as a Codex plugin, you don't need this: the plugin brings its own hooks.")
            say("Open /hooks in Codex once to trust them. This is for the skill-only install.")
            say("")
        say(f"This would update {path} to:")
        say(json.dumps(merged, indent=2))
        say("Run again with --write to apply it (the old file is kept as hooks.json.afk-backup).")
        return 0
    os.makedirs(codex_home(), exist_ok=True)
    if os.path.exists(path):
        shutil.copyfile(path, path + ".afk-backup")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2)
    if args.remove:
        say(f"Removed afk's hooks from {path}. The old file is at hooks.json.afk-backup.")
    else:
        say(f"Updated {path}. Start a new Codex session, then open /hooks and trust afk's hooks:")
        say("Codex skips new hooks until you do.")
    return 0


def cmd_settings(args):
    if args.key:
        known = hooks.settings()
        if args.key not in known:
            say(f"There's no setting called {args.key}. The settings are: {', '.join(known)}.")
            return 1
        if args.value is None:
            say(json.dumps({args.key: known[args.key]}))
            return 0
        raw = str(args.value).strip().lower().rstrip("%")
        if isinstance(known[args.key], bool):
            value = {"true": True, "false": False, "on": True, "off": False, "yes": True, "no": False}.get(raw)
            if value is None:
                say(f"{args.key} is on or off.")
                return 1
        else:
            if not raw.isdigit() or not 0 <= int(raw) <= 100:
                say(f"{args.key} is a percentage from 0 to 100 (0 turns the check off).")
                return 1
            value = int(raw)
        state.update(lambda d: d.setdefault("settings", {}).__setitem__(args.key, value))
    say(json.dumps(hooks.settings(), indent=2))
    return 0


def git_bash() -> bool:
    """Windows: whether Claude Code can find Git Bash, which it runs shell hooks with."""
    if os.environ.get("CLAUDE_CODE_GIT_BASH_PATH"):
        return os.path.exists(os.environ["CLAUDE_CODE_GIT_BASH_PATH"])
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LOCALAPPDATA")):
        for rel in (("Git", "bin", "bash.exe"), ("Programs", "Git", "bin", "bash.exe")):
            if base and os.path.exists(os.path.join(base, *rel)):
                return True
    git = shutil.which("git")
    return bool(git and os.path.exists(os.path.join(os.path.dirname(os.path.dirname(git)), "bin", "bash.exe")))


def cmd_doctor(args):
    system = {"Darwin": "macOS", "Windows": "Windows", "Linux": "Linux"}.get(power.SYSTEM, power.SYSTEM)
    say(f"afk {__version__} on {system}, Python {sys.version.split()[0]}")
    say("")
    rows = []
    awake = power.keeper_command(1)
    if awake and not power.inhibitor_works():
        awake = []
        rows.append(("Keep awake", "no: systemd-inhibit can't reach systemd-logind (usual in containers and WSL)"))
    else:
        rows.append(("Keep awake", ("yes, " + {"Darwin": "caffeinate", "Linux": "systemd-inhibit",
                                               "Windows": "Windows power API"}.get(power.SYSTEM, ""))
                     if awake else "no: Linux needs systemd-inhibit (part of systemd)"))
    lid = {"Darwin": "plugged in with an external screen: yes. Otherwise it needs your password once.",
           "Windows": "plugged in: yes. On battery afk says no.",
           "Linux": "plugged in: yes." if awake else "no, for the same reason"}.get(power.SYSTEM, "no")
    rows.append(("Lid closed", lid))
    tool = sessions.multiplexer()
    other = tool or {"Windows": "a separate console window", "Darwin": "a new Terminal window (tmux is better)"}.get(
        power.SYSTEM, "no: install tmux or screen")
    editor = []
    if shutil.which("claude"):
        editor.append("Claude Code: " + ("its own background service" if sessions.claude_has_background() else other))
    if shutil.which("codex") or not editor:
        editor.append(("Codex: " if editor else "") + other)
    rows.append(("Editor closed", "; ".join(editor)))
    found = [t for t in ("git", "gh", "claude", "codex") if shutil.which(t)]
    missing = [t for t in ("git", "gh", "claude", "codex") if t not in found]
    rows.append(("Hand off", ("uses " + ", ".join(found) if found else "nothing found")
                 + (f" (not found: {', '.join(missing)})" if missing else "")))
    rem = state.load().get("remote") or {}
    rows.append(("Phone approvals", ("on" if rem.get("active") else "set up, off (afk remote on)") if rem
                 else "not set up (afk remote setup)"))
    floor = power.battery_floor()
    level = power.battery_percent()
    rows.append(("Battery floor", (f"{floor}%: below it on battery, afk lets the computer sleep" if floor else "off")
                 + (f" (now {level}%{', charging' if power.on_ac_power() else ''})" if level is not None else "")))
    say("What works on this computer")
    for name, value in rows:
        say(f"  {name:17} {value}")
    say("")
    say("Hooks (they keep it awake while the agent works, save checkpoints and ask your phone)")
    seen = state.load().get("hooks_seen") or {}
    nxt = []
    for agent, label in (("claude", "Claude Code"), ("codex", "Codex")):
        if agent not in seen and not shutil.which(agent):
            continue
        if agent in seen:
            say(f"  {label:17} ran {_ago(time.time() - seen[agent])} ago")
        elif agent == "claude" and power.SYSTEM == "Windows" and not git_bash():
            say(f"  {label:17} not seen yet. On Windows, Claude Code runs hooks with Git Bash, which isn't")
            say(f"  {'':17} installed. Install Git for Windows (git-scm.com), then restart Claude Code.")
            nxt.append("install Git for Windows so Claude Code can run afk's hooks")
        elif agent == "claude":
            say(f"  {label:17} not seen yet. After installing the plugin, restart Claude Code.")
        else:
            say(f"  {label:17} not seen yet. In Codex, open /hooks and trust afk's hooks (Codex skips them until you do).")
            nxt.append("trust afk's hooks in Codex (/hooks)")
    if not seen and not shutil.which("claude") and not shutil.which("codex"):
        say("  Neither Claude Code nor Codex is on this computer's PATH, and no hooks have run here yet.")
    if codex_user_hooks_have_afk():
        say("  Also in ~/.codex/hooks.json, from `afk setup codex`. With the Codex plugin installed you can remove")
        say("  that copy: afk setup codex --remove --write")
    if not rem:
        nxt.append("set up phone approvals if you want them: afk remote setup")
    say("")
    say("Next: " + ("; ".join(nxt) + "." if nxt else "nothing to set up. Run /afk (Claude Code) or $afk (Codex) before you leave."))
    return 0


def codex_user_hooks_have_afk() -> bool:
    try:
        with open(os.path.join(codex_home(), "hooks.json"), encoding="utf-8") as f:
            return "afk.py" in f.read()
    except OSError:
        return False


def cmd_hook(args):
    if args.source == "plugin" and args.agent == "codex" and codex_user_hooks_have_afk():
        # An older `afk setup codex --write` put afk in ~/.codex/hooks.json too. Codex runs
        # both, so let that copy do the work rather than ask the phone twice.
        sys.stdin.read()
        return 0
    return hooks.run(args.event, args.agent or "")


# ---------------------------------------------------------------- parser

def build_parser():
    p = argparse.ArgumentParser(prog="afk", description="Keep a coding agent working while you're away.")
    p.add_argument("--version", action="version", version=f"afk {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="what afk is doing right now").set_defaults(fn=cmd_status)

    s = sub.add_parser("stay", help="keep the computer awake (optionally lock the screen)")
    s.add_argument("--hours", type=_hours, default=4)
    s.add_argument("--lock", action="store_true")
    s.set_defaults(fn=cmd_stay)

    sub.add_parser("lock", help="lock the screen now").set_defaults(fn=cmd_lock)

    s = sub.add_parser("lid", help="keep working with the lid closed")
    s.add_argument("action", nargs="?", default="start", choices=["start", "plan", "mac-force", "mac-restore"])
    s.add_argument("--hours", type=_hours, default=2)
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
    s.add_argument("--remove", action="store_true", help="take afk's hooks out of ~/.codex/hooks.json")
    s.set_defaults(fn=cmd_setup)

    s = sub.add_parser("settings", help="show or change settings (auto_awake, checkpoints, battery_floor)")
    s.add_argument("key", nargs="?")
    s.add_argument("value", nargs="?")
    s.set_defaults(fn=cmd_settings)

    sub.add_parser("doctor", help="check what afk can do on this computer").set_defaults(fn=cmd_doctor)

    s = sub.add_parser("hook", help=argparse.SUPPRESS)
    s.add_argument("event", choices=["session-start", "prompt", "stop", "session-end", "permission"])
    s.add_argument("--agent", choices=["claude", "codex"])
    s.add_argument("--from", dest="source", choices=["plugin", "user"], default="user")
    s.set_defaults(fn=cmd_hook)
    return p


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["_keeper"]:
        floor = int(argv[argv.index("--floor") + 1]) if "--floor" in argv else hooks.settings().get("battery_floor")
        power.keeper(int(argv[1]), lid="--lid" in argv or "--restore-lid" in argv, floor=floor)
        return 0
    if argv[:1] == ["_detach-wait"]:
        sessions.detach_wait(argv[1])
        return 0
    if argv[:1] == ["help"]:
        argv = (argv[1:2] or []) + ["--help"]
    if not argv:
        cmd_status(None)
        say("")
        say("Before you leave: afk stay | lid | detach | away.  When you're back: afk back.")
        say("First time here? afk doctor checks what works on this computer.  All commands: afk --help")
        return 0
    args = build_parser().parse_args(argv)
    if getattr(args, "timeout", None):
        args.timeout = min(int(args.timeout), 570)
    return args.fn(args) or 0


if __name__ == "__main__":
    sys.exit(main())

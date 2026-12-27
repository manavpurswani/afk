"""Keeping the computer awake, locking the screen, and the closed-lid modes.

Every change here is undone by `afk back`, and every keep-awake hold also ends
on its own when its timer runs out, so a crash can never leave a computer
unable to sleep.

Holds are named. "turn" is started automatically while the agent works on a
prompt and stopped when it finishes. "stay" and "lid" are started by the person
on purpose and last until `afk back` or their timer.
"""

import json
import os
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time

from . import state

SYSTEM = platform.system()  # "Darwin", "Linux" or "Windows"

ENTRY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "afk.py")

# Names of the helper processes afk starts. kill() only ever stops one of these.
_KEEPER_NAMES = ("caffeinate", "systemd-inhibit", "python", "Python", "sleep", "pmset")

# The Mac lid mode runs as root, so it never looks pmset up on PATH.
PMSET = "/usr/bin/pmset"

DEFAULT_BATTERY_FLOOR = 20  # percent: below this on battery, afk lets the computer sleep


def dry_run() -> bool:
    """AFK_DRY_RUN=1: print what would change instead of changing it."""
    return os.environ.get("AFK_DRY_RUN", "") not in ("", "0")


def _would(cmd) -> None:
    print("[dry run] would run: " + (" ".join(cmd) if isinstance(cmd, list) else str(cmd)))


# ---------------------------------------------------------------- processes

def _detach_kwargs() -> dict:
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if SYSTEM == "Windows":
        flags = 0
        for name in ("DETACHED_PROCESS", "CREATE_NEW_PROCESS_GROUP", "CREATE_NO_WINDOW", "CREATE_BREAKAWAY_FROM_JOB"):
            flags |= getattr(subprocess, name, 0)
        kwargs["creationflags"] = flags
        kwargs["close_fds"] = True
    else:
        kwargs["start_new_session"] = True
    return kwargs


def spawn_detached(cmd: list) -> int:
    """Start a process that outlives this one and the editor. Returns its pid."""
    if dry_run():
        _would(cmd)
        return 0
    if SYSTEM != "Windows":
        # Start it from a short-lived shell, so it belongs to init rather than to this process: it
        # never lingers as this process's zombie, and Python has no child to warn about.
        kwargs = _detach_kwargs()
        kwargs["stdout"] = subprocess.PIPE
        out = subprocess.run(["/bin/sh", "-c", '"$@" </dev/null >/dev/null 2>&1 & echo $!', "afk-spawn", *cmd],
                             text=True, timeout=30, **kwargs).stdout.strip()
        if not out.isdigit():
            raise OSError(f"couldn't start {cmd[0]}")
        return int(out)
    try:
        proc = subprocess.Popen(cmd, **_detach_kwargs())
    except OSError:
        # Some Windows job objects refuse breakaway; try again without it.
        kwargs = _detach_kwargs()
        kwargs["creationflags"] &= ~getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
        proc = subprocess.Popen(cmd, **kwargs)
    # Windows has no zombies. Tell Popen it doesn't own the process, so it doesn't warn that
    # the process is still running when this short-lived command exits.
    if hasattr(proc, "_child_created"):
        proc._child_created = False
    return proc.pid


def pid_alive(pid: int) -> bool:
    if not pid:
        return False
    if SYSTEM == "Windows":
        out = _run(["tasklist", "/FI", f"PID eq {pid}", "/NH"])
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A finished child that hasn't been reaped yet still answers kill(0); it isn't running.
    status = _proc_state(pid)
    if status is None:
        if not shutil.which("ps"):
            return True  # kill(0) worked and there's no way to look closer (a minimal container)
        status = _run(["ps", "-p", str(pid), "-o", "stat="]).strip()
    return bool(status) and not status.startswith("Z")


def _proc_state(pid: int):
    """Linux: the state letter from /proc/<pid>/stat, '' if gone, None if there's no /proc."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0]
    except FileNotFoundError:
        return "" if os.path.isdir("/proc/self") else None
    except (OSError, IndexError):
        return None


def _command_of(pid: int) -> str:
    if SYSTEM == "Windows":
        return _run(["tasklist", "/FI", f"PID eq {pid}", "/NH"])
    try:
        with open(f"/proc/{pid}/comm") as f:
            return f.read().strip()
    except OSError:
        return _run(["ps", "-p", str(pid), "-o", "comm="])


def kill(pid: int) -> bool:
    """Stop one of our own keepers. Checks the name first so a reused pid is never hit."""
    if not pid_alive(pid):
        return False
    if not any(name in _command_of(pid) for name in _KEEPER_NAMES):
        return False
    try:
        os.kill(pid, signal.SIGTERM)
        return True
    except OSError:
        return False


def _run(cmd: list, timeout: int = 20) -> str:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (out.stdout or "") + (out.stderr or "")
    except (OSError, subprocess.SubprocessError):
        return ""


# ---------------------------------------------------------------- keep awake

def keeper_command(seconds: int, lid: bool = False) -> list:
    """The process that holds the computer awake. It's afk itself on every system,
    so it can let go early when the battery runs low; it uses the system's own
    tool (caffeinate, systemd-inhibit, SetThreadExecutionState) to do the holding."""
    seconds = max(1, int(seconds))
    if not _inhibitor(seconds, lid, os.getpid()) and SYSTEM != "Windows":
        return []
    cmd = [sys.executable or "python3", ENTRY, "_keeper", str(seconds)]
    if lid:
        cmd.append("--lid")
    return cmd


def _inhibitor(seconds: int, lid: bool, watch_pid: int) -> list:
    """The system tool that does the holding, or [] if there is none."""
    if SYSTEM == "Darwin":
        # -i: no idle sleep. -s: no system sleep while on AC power (this is what
        # keeps a plugged-in Mac with an external screen awake with the lid shut).
        # -w: let go if the keeper dies, so a crash never leaves a hold behind.
        # The display may still turn off, which is fine and saves power.
        return ["caffeinate", "-i", "-s", "-t", str(seconds), "-w", str(watch_pid)]
    if SYSTEM == "Linux":
        if not shutil.which("systemd-inhibit"):
            return []
        what = "idle:sleep:handle-lid-switch" if lid else "idle:sleep"
        return ["systemd-inhibit", f"--what={what}", "--who=afk", "--why=An AI agent is working",
                "--mode=block", "sleep", str(seconds)]
    return []


LINUX_NO_LOGIND = ("systemd-inhibit is installed but couldn't take a lock, so nothing would keep this computer "
                   "awake. systemd-logind isn't reachable here; containers and WSL without systemd don't have it.")


def inhibitor_works() -> bool:
    """Linux: whether systemd-inhibit can actually take a lock (it needs systemd-logind,
    which containers and WSL without systemd lack). Other systems: True."""
    if SYSTEM != "Linux" or dry_run():
        return True
    try:
        return subprocess.run(["systemd-inhibit", "--what=idle", "--who=afk", "--why=afk checking it works",
                               "--mode=block", "true"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def battery_floor() -> int:
    """The person's battery floor (afk settings battery_floor), in percent. 0 turns it off."""
    try:
        return int((state.load().get("settings") or {}).get("battery_floor", DEFAULT_BATTERY_FLOOR))
    except (TypeError, ValueError):
        return DEFAULT_BATTERY_FLOOR


def battery_low(floor: int = None) -> bool:
    """True on battery power with the charge below the floor."""
    floor = battery_floor() if floor is None else floor
    if floor <= 0 or on_ac_power():
        return False
    level = battery_percent()
    return level is not None and level < floor


def keeper(seconds: int, lid: bool = False, floor: int = None, check_every: float = 60.0) -> str:
    """Runs as its own process. Holds the computer awake for `seconds`, and lets go
    early if the battery drops below the floor. Returns why it stopped."""
    deadline = time.time() + max(1, seconds)
    child = None
    why = "timer"
    if SYSTEM == "Windows":
        import ctypes  # Windows only
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    else:
        cmd = _inhibitor(seconds, lid, os.getpid())
        if not cmd:
            return "no keep-awake tool"
        child = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(*_):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    try:
        while time.time() < deadline:
            if child is not None and child.poll() is not None:
                why = "the system tool exited"
                break
            if battery_low(floor):
                why = "battery low"
                state.log(f"keeper: battery below {battery_floor() if floor is None else floor}%, letting the computer sleep")
                break
            wait = min(check_every, max(0.1, deadline - time.time()))
            if child is not None:
                try:
                    child.wait(timeout=wait)  # wakes at once if the system tool exits
                except subprocess.TimeoutExpired:
                    pass
            else:
                time.sleep(wait)
    except SystemExit:
        why = "stopped"
    finally:
        if child is not None and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
        if SYSTEM == "Windows":
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
            if lid:
                lid_restore_windows()
    return why


def start_hold(name: str, seconds: int, reason: str = "", lid: bool = False, floor: int = None) -> dict:
    stop_hold(name)
    if battery_low(floor):
        return {"ok": False, "why": f"The battery is below {battery_floor() if floor is None else floor}% and not "
                                    "charging, so afk is letting the computer sleep. Plug it in, or use away mode "
                                    "(afk settings battery_floor 0 turns this check off)."}
    cmd = keeper_command(seconds, lid=lid)
    if cmd and floor is not None:
        cmd += ["--floor", str(int(floor))]
    if not cmd:
        return {"ok": False, "why": f"Keeping this {SYSTEM} computer awake isn't supported here "
                                    "(on Linux it needs systemd-inhibit)."}
    if not inhibitor_works():
        return {"ok": False, "why": LINUX_NO_LOGIND}
    try:
        pid = spawn_detached(cmd)
    except OSError as e:
        return {"ok": False, "why": f"Couldn't start the keep-awake helper: {e}"}
    if dry_run():
        return {"ok": True, "pid": 0, "until": time.time() + seconds}
    hold = {"pid": pid, "until": time.time() + seconds, "reason": reason, "lid": lid}
    state.update(lambda d: d.setdefault("holds", {}).__setitem__(name, hold))
    state.log(f"hold {name} started for {seconds}s ({reason})")
    return {"ok": True, "pid": pid, "until": hold["until"]}


def stop_hold(name: str) -> bool:
    data = state.load()
    hold = data.get("holds", {}).get(name)
    if not hold:
        return False
    stopped = False
    if hold.get("until", 0) > time.time():
        stopped = kill(int(hold.get("pid", 0)))
    if hold.get("lid") and SYSTEM == "Windows":
        lid_restore_windows()
    state.update(lambda d: d.get("holds", {}).pop(name, None))
    state.log(f"hold {name} stopped")
    return stopped


def active_holds() -> dict:
    now = time.time()
    holds = state.load().get("holds", {})
    return {k: v for k, v in holds.items() if v.get("until", 0) > now and pid_alive(int(v.get("pid", 0)))}


# ---------------------------------------------------------------- lock screen

def lock_screen() -> dict:
    if dry_run():
        _would({"Darwin": "pmset displaysleepnow", "Windows": "rundll32.exe user32.dll,LockWorkStation"}.get(SYSTEM, "loginctl lock-session"))
        return {"ok": True}
    if SYSTEM == "Darwin":
        # Turns the display off. With "Require password immediately" on (the
        # default on recent macOS), this locks the Mac.
        ok = subprocess.run(["pmset", "displaysleepnow"]).returncode == 0
        return {"ok": ok, "note": "The screen is off. It locks if your Mac asks for a password right after the display sleeps (System Settings > Lock Screen)."}
    if SYSTEM == "Windows":
        ok = subprocess.run(["rundll32.exe", "user32.dll,LockWorkStation"]).returncode == 0
        return {"ok": ok}
    if SYSTEM == "Linux":
        for cmd in (["loginctl", "lock-session"], ["xdg-screensaver", "lock"]):
            if shutil.which(cmd[0]) and subprocess.run(cmd).returncode == 0:
                return {"ok": True}
        return {"ok": False, "why": "No screen locker found (tried loginctl and xdg-screensaver)."}
    return {"ok": False, "why": f"Locking isn't supported on {SYSTEM}."}


# ---------------------------------------------------------------- power facts

def on_ac_power() -> bool:
    if SYSTEM == "Darwin":
        return "AC Power" in _run(["pmset", "-g", "batt"])
    if SYSTEM == "Linux":
        base = "/sys/class/power_supply"
        try:
            for name in os.listdir(base):
                if name.startswith(("AC", "ADP", "ACAD")):
                    with open(os.path.join(base, name, "online")) as f:
                        if f.read().strip() == "1":
                            return True
            return not any(n.startswith("BAT") for n in os.listdir(base))
        except OSError:
            return True
    if SYSTEM == "Windows":
        try:
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [("ACLineStatus", ctypes.c_byte), ("BatteryFlag", ctypes.c_byte),
                            ("BatteryLifePercent", ctypes.c_byte), ("SystemStatusFlag", ctypes.c_byte),
                            ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]
            s = Status()
            ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s))
            return s.ACLineStatus != 0
        except Exception:
            return True
    return True


def parse_pmset_percent(text: str):
    m = re.search(r"(\d{1,3})%", text or "")
    return int(m.group(1)) if m else None


def battery_percent():
    """The battery's charge in percent, or None when there's no battery or it can't be read."""
    if SYSTEM == "Darwin":
        out = _run(["pmset", "-g", "batt"])
        return parse_pmset_percent(out) if "Battery" in out else None
    if SYSTEM == "Linux":
        base = "/sys/class/power_supply"
        try:
            for name in sorted(os.listdir(base)):
                if name.startswith("BAT"):
                    with open(os.path.join(base, name, "capacity")) as f:
                        return int(f.read().strip())
        except (OSError, ValueError):
            return None
        return None
    if SYSTEM == "Windows":
        try:
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [("ACLineStatus", ctypes.c_byte), ("BatteryFlag", ctypes.c_byte),
                            ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_byte),
                            ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]
            st = Status()
            ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st))
            return None if st.BatteryLifePercent == 255 else int(st.BatteryLifePercent)
        except Exception:
            return None
    return None


def mac_external_displays() -> int:
    if SYSTEM != "Darwin":
        return 0
    try:
        data = json.loads(_run(["system_profiler", "SPDisplaysDataType", "-json"], timeout=30) or "{}")
    except ValueError:
        return 0
    count = 0
    for gpu in data.get("SPDisplaysDataType", []):
        for display in gpu.get("spdisplays_ndrvs", []) or []:
            if display.get("spdisplays_connection_type") != "spdisplays_internal":
                count += 1
    return count


# ---------------------------------------------------------------- closed lid

def parse_powercfg_ac(text: str):
    m = re.search(r"Current AC Power Setting Index:\s*0x([0-9a-fA-F]+)", text or "")
    return int(m.group(1), 16) if m else None


def lid_allow_windows() -> dict:
    current = parse_powercfg_ac(_run(["powercfg", "/q", "SCHEME_CURRENT", "SUB_BUTTONS", "LIDACTION"]))
    if current is None:
        return {"ok": False, "why": "Couldn't read the lid setting from powercfg."}
    if dry_run():
        _would("powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0")
        return {"ok": True, "original": current}
    data = state.load()
    if "lid_windows_original" not in data:
        state.update(lambda d: d.__setitem__("lid_windows_original", current))
    _run(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", "SUB_BUTTONS", "LIDACTION", "0"])
    _run(["powercfg", "/setactive", "SCHEME_CURRENT"])
    return {"ok": True, "original": current}


def lid_restore_windows() -> bool:
    data = state.load()
    original = data.get("lid_windows_original")
    if original is None:
        return False
    _run(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", "SUB_BUTTONS", "LIDACTION", str(int(original))])
    _run(["powercfg", "/setactive", "SCHEME_CURRENT"])
    state.update(lambda d: d.pop("lid_windows_original", None))
    state.log("windows lid setting restored")
    return True


def lid_plan(hours: float, allow_battery: bool = False) -> dict:
    """Decide what closing the lid needs on this computer, without changing anything."""
    ac = on_ac_power()
    if SYSTEM == "Darwin":
        external = mac_external_displays()
        if ac and external:
            return {"how": "clamshell", "ok": True,
                    "say": "Plugged in with an external screen: the Mac stays awake with the lid closed while afk holds it awake."}
        if not ac and not allow_battery:
            return {"how": "refuse", "ok": False,
                    "say": "On battery a closed Mac can't stay awake without forcing it, and a closed laptop "
                           "working in a bag can overheat. Use away mode instead, or plug in."}
        return {"how": "mac-force", "ok": True, "needs_sudo": True,
                "command": f'sudo "{sys.executable}" "{ENTRY}" lid mac-force --hours {hours:g}'
                           + (" --allow-battery" if not ac else ""),
                "say": "This Mac sleeps when the lid closes unless it's forced not to, which needs your admin "
                       "password. Lid sleep comes back on by itself when the time is up, when you unplug, "
                       "or when the battery gets low."}
    if SYSTEM == "Windows":
        if not ac and not allow_battery:
            return {"how": "refuse", "ok": False,
                    "say": "On battery, keep the lid open or use away mode. Closing the lid is only changed while plugged in."}
        return {"how": "windows-powercfg", "ok": True,
                "say": "Closing the lid will do nothing while plugged in, until afk back or the timer restores your setting."}
    if SYSTEM == "Linux":
        if not shutil.which("systemd-inhibit"):
            return {"how": "refuse", "ok": False, "say": "This Linux has no systemd-inhibit, so afk can't hold the lid switch."}
        if not ac and not allow_battery:
            return {"how": "refuse", "ok": False, "say": "On battery, use away mode instead of closing the lid."}
        return {"how": "linux-inhibit", "ok": True, "say": "The lid switch is held until afk back or the timer."}
    return {"how": "refuse", "ok": False, "say": f"Closed-lid mode isn't supported on {SYSTEM}."}


def lid_start(hours: float, allow_battery: bool = False) -> dict:
    plan = lid_plan(hours, allow_battery)
    if not plan["ok"] or plan.get("needs_sudo"):
        return plan
    seconds = int(hours * 3600)
    if plan["how"] == "windows-powercfg":
        result = lid_allow_windows()
        if not result["ok"]:
            return {**plan, "ok": False, "say": result["why"]}
    hold = start_hold("lid", seconds, reason="closed lid", lid=True)
    if not hold["ok"]:
        if plan["how"] == "windows-powercfg":
            lid_restore_windows()
        return {**plan, "ok": False, "say": hold["why"]}
    return {**plan, **hold}


def mac_restore_script(seconds: int, allow_battery: bool, floor: int = None, pmset: str = None, every: float = 15) -> str:
    """The root timer that turns lid-close sleep back on. It switches it back after
    the time chosen, as soon as the Mac is unplugged (unless battery was allowed),
    and whenever the battery drops below the floor."""
    pm = shlex.quote(pmset or PMSET)
    floor = battery_floor() if floor is None else floor
    unplugged = "" if allow_battery else f'{pm} -g batt | grep -q "AC Power" || break; '
    return (f"end=$(( $(date +%s) + {int(seconds)} )); "
            f'while [ "$(date +%s)" -lt "$end" ]; do '
            f"{unplugged}"
            f'p=$({pm} -g batt | grep -Eo "[0-9]+%" | head -n1 | tr -d %); '
            f'if [ -n "$p" ] && [ "$p" -lt {int(floor)} ] && ! {pm} -g batt | grep -q "AC Power"; then break; fi; '
            f"sleep {every:g}; done; {pm} -a disablesleep 0")


def mac_force(hours: float, allow_battery: bool) -> dict:
    """Run through sudo. Stops sleep on lid close, and arms a root timer that undoes it."""
    if SYSTEM != "Darwin":
        return {"ok": False, "why": "mac-force is only for macOS."}
    if os.geteuid() != 0 and not dry_run():
        return {"ok": False, "why": "Run this with sudo."}
    if not on_ac_power() and not allow_battery:
        return {"ok": False, "why": "On battery. Add --allow-battery only if you accept the heat risk."}
    seconds = max(60, int(hours * 3600))
    if dry_run():
        _would([PMSET, "-a", "disablesleep", "1"])
    else:
        subprocess.run([PMSET, "-a", "disablesleep", "1"], check=False)
    pid = spawn_detached(["/bin/sh", "-c", mac_restore_script(seconds, allow_battery)])
    record = {"pid": pid, "until": time.time() + seconds, "allow_battery": bool(allow_battery)}
    if not dry_run():
        state.update(lambda d: d.__setitem__("mac_force", record))
        state.log(f"mac-force on for {seconds}s; restore timer pid {pid}")
    return {"ok": True, **record}


def mac_force_restore() -> dict:
    if SYSTEM != "Darwin":
        return {"ok": False, "why": "mac-force is only for macOS."}
    if os.geteuid() != 0:
        return {"ok": False, "why": "Run this with sudo.",
                "command": f'sudo "{sys.executable}" "{ENTRY}" lid mac-restore'}
    subprocess.run([PMSET, "-a", "disablesleep", "0"], check=False)
    record = state.load().get("mac_force") or {}
    if record.get("pid") and pid_alive(int(record["pid"])):
        try:
            os.kill(int(record["pid"]), signal.SIGTERM)
        except OSError:
            pass
    state.update(lambda d: d.pop("mac_force", None))
    state.log("mac-force restored")
    return {"ok": True}


def mac_sleep_disabled() -> bool:
    return SYSTEM == "Darwin" and re.search(r"SleepDisabled\s+1", _run(["pmset", "-g"])) is not None

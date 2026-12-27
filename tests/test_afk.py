"""Tests for afk. Run from the repo root: python3 -m unittest discover -s tests -v

Standard library only. Nothing here talks to the internet: the phone tests use
a small fake ntfy server on localhost.

Nothing here changes the computer's power settings either. On macOS and Linux,
tests/fakebin goes first on PATH, so caffeinate, pmset, systemd-inhibit and the
screen lockers are harmless fakes that only record what they were asked to do.
afk's state goes to a temporary AFK_HOME and Codex's to a temporary CODEX_HOME.
(On Windows the keeper calls SetThreadExecutionState itself; CI runs that.)
"""

import http.server
import io
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "skills", "afk", "scripts"))

from afk_core import away, envfiles, gitops, hooks, power, redact, remote, sessions, state  # noqa: E402

SCRIPT = os.path.join(ROOT, "skills", "afk", "scripts", "afk.py")
ORIGINAL_POLL = remote.poll_reply

FAKEBIN = os.path.join(ROOT, "tests", "fakebin")
FAKE_DIR = tempfile.mkdtemp(prefix="afk-test-fakes-")
FAKE_LOG = os.path.join(FAKE_DIR, "calls.log")
os.environ.update({
    "PATH": FAKEBIN + os.pathsep + os.environ.get("PATH", ""),
    "AFK_FAKE_DIR": FAKE_DIR,
    "AFK_FAKE_LOG": FAKE_LOG,
    "CODEX_HOME": os.path.join(FAKE_DIR, "codex-home"),
    "AFK_HOME": os.path.join(FAKE_DIR, "afk-home"),
})
power.PMSET = os.path.join(FAKEBIN, "pmset")


def read_text(path, mode="r", **kwargs):
    with open(path, mode, **kwargs) as f:
        return f.read()


def load_json(path):
    with open(path) as f:
        return json.load(f)


def fake_calls() -> list:
    try:
        with open(FAKE_LOG) as f:
            return f.read().splitlines()
    except OSError:
        return []


def rmtree(path):
    """shutil.rmtree that also removes git's read-only object files on Windows."""
    def make_writable(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    shutil.rmtree(path, onerror=make_writable)


@unittest.skipIf(platform.system() == "Windows", "the fakes are POSIX shell scripts")
class FakesTests(unittest.TestCase):
    def test_power_tools_are_the_fakes(self):
        # If this fails, the tests could change this computer's power settings. Stop.
        for tool in ("caffeinate", "pmset", "systemd-inhibit", "osascript", "loginctl"):
            self.assertEqual(os.path.dirname(shutil.which(tool)), FAKEBIN, tool)
        self.assertEqual(power.PMSET, os.path.join(FAKEBIN, "pmset"))


class Isolated(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="afk-test-home-")
        self.env = mock.patch.dict(os.environ, {"AFK_HOME": self.home})
        self.env.start()

    def tearDown(self):
        for name in ("stay", "turn", "lid"):
            try:
                power.stop_hold(name)
            except Exception:
                pass
        self.env.stop()
        shutil.rmtree(self.home, ignore_errors=True)


def make_repo(with_remote=False):
    root = tempfile.mkdtemp(prefix="afk-test-repo-")
    repo = os.path.join(root, "work")
    os.mkdir(repo)
    run = lambda *a, cwd=repo: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)
    run("init", "-q", "-b", "main")
    run("config", "user.email", "test@example.com")
    run("config", "user.name", "Test")
    with open(os.path.join(repo, "app.txt"), "w") as f:
        f.write("one\n")
    run("add", "-A")
    run("commit", "-qm", "first")
    if with_remote:
        bare = os.path.join(root, "remote.git")
        run("init", "-q", "--bare", bare, cwd=root)
        run("remote", "add", "origin", bare)
        run("push", "-q", "origin", "main")
    return root, repo


# ---------------------------------------------------------------- redaction

class RedactTests(unittest.TestCase):
    def test_masks_common_secrets(self):
        # Invented values, put together at run time so the file holds no key-shaped literal.
        abc = "abcdefghijklmnopqrstuvwxyz"
        samples = [
            "export STRIPE_SECRET_KEY=" + "sk_" + "live_" + abc[:16],
            "curl -H 'Authorization: Bearer " + abc + "'",
            "git clone https://user:hunter2hunter2@github.com/x/y",
            "token " + "ghp" + "_" + abc + "0123",
            "OPENAI_API_KEY=" + "sk-" + "proj-" + abc,
        ]
        for text in samples:
            masked = redact.mask(text)
            self.assertIn("[hidden]", masked, text)
            for secret in ("sk_live_abc", "hunter2hunter2", "ghp_abc", "sk-proj-abc", "abcdefghijklmnopqrstuvwxyz'"):
                self.assertNotIn(secret, masked)

    def test_leaves_ordinary_commands(self):
        for text in ("npm test", "git status", "python3 -m unittest", "ls -la src/auth"):
            self.assertEqual(redact.mask(text), text)
            self.assertFalse(redact.looks_secret(text))

    def test_shorten(self):
        self.assertEqual(redact.shorten("a  b\n c"), "a b c")
        self.assertTrue(redact.shorten("x" * 500, 50).endswith("…"))
        self.assertEqual(len(redact.shorten("x" * 500, 50)), 50)

    def test_more_key_formats(self):
        for key in ("re_" + "a1B2c3D4" + "_" + "x" * 24, "SG." + "a" * 22 + "." + "b" * 43,
                    "npm_" + "c" * 36, "hf_" + "d" * 34, "sbp_" + "e" * 40):
            self.assertNotIn(key, redact.mask(f"using {key} here"), key)

    def test_long_lines_stay_fast(self):
        # A minified file or a huge command must not stall the hook or the push check.
        for text in ("TOKEN" * 64000, "a" * 320000, "TOKEN=x " * 40000, "x-" * 160000):
            start = time.time()
            redact.looks_secret(text)
            self.assertLess(time.time() - start, 2, text[:10])


# ---------------------------------------------------------------- env files

class EnvTests(unittest.TestCase):
    def test_names_only_and_live_flag(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, ".env"), "w") as f:
            f.write("STRIPE_KEY=" + "sk_" + "live_" + "1234567890abcdef\nDB_URL=postgres://localhost/dev\nEMPTY=\n# comment\nexport PROD_TOKEN=abc123\n")
        with open(os.path.join(d, ".env.example"), "w") as f:
            f.write("SHOULD_NOT_APPEAR=1\n")
        found = envfiles.scan(d)
        names = {i["name"]: i for i in found}
        self.assertEqual(set(names), {"STRIPE_KEY", "DB_URL", "EMPTY", "PROD_TOKEN"})
        self.assertTrue(names["STRIPE_KEY"]["looks_live"])
        self.assertTrue(names["PROD_TOKEN"]["looks_live"])
        self.assertFalse(names["DB_URL"]["looks_live"])
        self.assertTrue(names["EMPTY"]["empty"])
        self.assertNotIn("sk_live", json.dumps(found))
        rmtree(d)


@unittest.skipUnless(hasattr(os, "geteuid") and hasattr(os, "O_NOFOLLOW"), "POSIX only")
class SudoStateTests(Isolated):
    """afk run through sudo (the Mac lid mode), faked: root's euid, the user's SUDO_UID."""

    def as_sudo(self):
        return mock.patch.multiple(os, geteuid=mock.Mock(return_value=0)), mock.patch.dict(
            os.environ, {"SUDO_UID": str(os.getuid()), "SUDO_GID": str(os.getgid())})

    def test_files_stay_with_the_user(self):
        a, b = self.as_sudo()
        with a, b:
            state.save({"x": 1})
            state.log("hello")
        for name in ("state.json", "afk.log"):
            self.assertEqual(os.stat(os.path.join(self.home, name)).st_uid, os.getuid())
        self.assertEqual(state.load(), {"x": 1})

    def test_log_link_is_not_followed(self):
        target = os.path.join(self.home, "elsewhere")
        with open(target, "w") as f:
            f.write("untouched\n")
        os.symlink(target, os.path.join(self.home, "afk.log"))
        a, b = self.as_sudo()
        with a, b:
            state.log("should not land in the target")
        with open(target) as f:
            self.assertEqual(f.read(), "untouched\n")

    def test_log_hard_link_is_not_written_through(self):
        target = os.path.join(self.home, "elsewhere")
        with open(target, "w") as f:
            f.write("untouched\n")
        os.link(target, os.path.join(self.home, "afk.log"))
        a, b = self.as_sudo()
        with a, b:
            state.log("should not land in the target")
        with open(target) as f:
            self.assertEqual(f.read(), "untouched\n")

    def test_linked_folder_is_refused(self):
        real = tempfile.mkdtemp(prefix="afk-real-")
        self.addCleanup(shutil.rmtree, real, True)
        link = self.home + "-link"
        os.symlink(real, link)
        self.addCleanup(os.unlink, link)
        a, b = self.as_sudo()
        with a, b, mock.patch.dict(os.environ, {"AFK_HOME": link}):
            with self.assertRaises(OSError):
                state.save({"x": 1})
        self.assertEqual(os.listdir(real), [])


# ---------------------------------------------------------------- git

class GitTests(Isolated):
    def test_checkpoint_leaves_working_tree_and_index_alone(self):
        root, repo = make_repo()
        with open(os.path.join(repo, "app.txt"), "a") as f:
            f.write("two\n")
        with open(os.path.join(repo, "new.txt"), "w") as f:
            f.write("new\n")
        subprocess.run(["git", "add", "app.txt"], cwd=repo, check=True)
        before = subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout
        r = gitops.checkpoint(repo)
        self.assertTrue(r["ok"] and r.get("commit"))
        after = subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout
        self.assertEqual(before, after)
        files = subprocess.run(["git", "show", "--name-only", "--format=", "refs/afk/checkpoint"], cwd=repo,
                               capture_output=True, text=True).stdout.split()
        self.assertEqual(sorted(files), ["app.txt", "new.txt"])
        # same content again: skipped; then a change moves the old one to -previous
        self.assertIn("skipped", gitops.checkpoint(repo))
        with open(os.path.join(repo, "new.txt"), "a") as f:
            f.write("more\n")
        gitops.checkpoint(repo)
        self.assertEqual(len(gitops.checkpoints(repo)), 2)
        rmtree(root)

    def test_checkpoint_leaves_out_secret_files(self):
        root, repo = make_repo()
        secret_names = [".env", ".env.local", "config/.env.production", "deploy.pem", "id_ed25519",
                        "credentials.json", "service-account-prod.json", ".npmrc"]
        kept_names = ["notes.md", ".env.example", "keys.py"]
        for name in secret_names + kept_names:
            path = os.path.join(repo, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write("SECRET_PASSWORD=x\n" if name in secret_names else "fine\n")
        r = gitops.checkpoint(repo)
        self.assertTrue(r["ok"] and r.get("commit"))
        files = subprocess.run(["git", "show", "--name-only", "--format=", "refs/afk/checkpoint"], cwd=repo,
                               capture_output=True, text=True).stdout.split()
        self.assertEqual(sorted(files), sorted(kept_names))
        # The secret contents were never written into .git at all.
        blob = subprocess.run(["git", "hash-object", "--stdin"], cwd=repo, input="SECRET_PASSWORD=x\n",
                              capture_output=True, text=True).stdout.strip()
        self.assertNotEqual(subprocess.run(["git", "cat-file", "-e", blob], cwd=repo).returncode, 0)

    def test_checkpoint_skips_clean_repo_and_non_repo(self):
        root, repo = make_repo()
        self.assertIn("skipped", gitops.checkpoint(repo))
        self.assertFalse(gitops.checkpoint(tempfile.mkdtemp())["ok"])
        rmtree(root)

    def test_away_branch_pushes_without_switching(self):
        root, repo = make_repo(with_remote=True)
        with open(os.path.join(repo, "app.txt"), "a") as f:
            f.write("half done\n")
        made = gitops.make_away_branch(repo, "# Handoff\nKeep going.\n", "afk/test")
        self.assertTrue(made["ok"], made)
        self.assertEqual(gitops.current_branch(repo), "main")
        self.assertIn("half done", read_text(os.path.join(repo, "app.txt")))
        show = subprocess.run(["git", "show", "afk/test:AFK_HANDOFF.md"], cwd=repo, capture_output=True, text=True).stdout
        self.assertIn("Keep going", show)
        self.assertFalse(os.path.exists(os.path.join(repo, "AFK_HANDOFF.md")))
        pushed = gitops.push_branch(repo, "afk/test")
        self.assertTrue(pushed["ok"], pushed)
        remote_refs = subprocess.run(["git", "ls-remote", "origin"], cwd=repo, capture_output=True, text=True).stdout
        self.assertIn("refs/heads/afk/test", remote_refs)
        rmtree(root)

    def test_away_refuses_secrets_and_env_files(self):
        root, repo = make_repo(with_remote=True)
        with open(os.path.join(repo, "config.py"), "w") as f:
            f.write("API_KEY = '" + "sk-" + "proj-" + "abcdefghijklmnopqrstuvwxyz123'\n")
        made = gitops.make_away_branch(repo, "notes", "afk/s")
        self.assertFalse(made["ok"])
        self.assertTrue(any("config.py" in h for h in made["hits"]))
        os.remove(os.path.join(repo, "config.py"))
        with open(os.path.join(repo, ".env.local"), "w") as f:
            f.write("X=1\n")
        made = gitops.make_away_branch(repo, "notes", "afk/s")
        self.assertFalse(made["ok"])
        self.assertTrue(any(".env.local" in h for h in made["hits"]))
        # a gitignored env file is fine: it never enters the snapshot
        with open(os.path.join(repo, ".gitignore"), "w") as f:
            f.write(".env*\n")
        made = gitops.make_away_branch(repo, "notes", "afk/s2")
        self.assertTrue(made["ok"], made)
        rmtree(root)

    def test_remote_url_hides_credentials(self):
        root, repo = make_repo()
        subprocess.run(["git", "remote", "add", "origin", "https://user:tok@github.com/a/b.git"], cwd=repo, check=True)
        self.assertEqual(gitops.remote_url(repo), "https://github.com/a/b.git")
        rmtree(root)


# ---------------------------------------------------------------- phone (fake ntfy)

class FakeNtfy(http.server.BaseHTTPRequestHandler):
    published = []
    reply_with = None  # "allow", "deny" or None

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        FakeNtfy.published.append({"path": self.path, "headers": dict(self.headers), "body": body})
        self.send_response(200)
        self.end_headers()

    gets = 0

    def do_GET(self):
        FakeNtfy.gets += 1
        self.send_response(200)
        self.end_headers()
        last = FakeNtfy.published[-1] if FakeNtfy.published else None
        if FakeNtfy.reply_with and last and last["headers"].get("Actions"):
            request_id = last["headers"]["Actions"].split("body=allow ")[1].split(",")[0]
            self.wfile.write(json.dumps({"event": "message", "message": f"{FakeNtfy.reply_with} {request_id}"}).encode() + b"\n")
            self.wfile.write(json.dumps({"event": "message", "message": "allow someoneelse"}).encode() + b"\n")


class RemoteTests(Isolated):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeNtfy)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        super().setUp()
        FakeNtfy.published = []
        cfg = remote.setup(self.url)
        self.assertTrue(cfg["topic"].startswith("afk-") and len(cfg["topic"]) > 20)
        remote.set_active(True, timeout=6)
        self.payload = {"cwd": "/home/me/shop", "tool_name": "Bash",
                        "tool_input": {"command": "curl -H 'Authorization: Bearer abcdefghijklmnopqrstuv' https://api.example.com"}}

    def decide(self):
        fast = lambda cfg, rid, since, timeout, interval=3.0: ORIGINAL_POLL(cfg, rid, since, timeout, 0.2)
        with mock.patch.object(remote, "poll_reply", fast):
            out = remote.handle_permission(self.payload)
        return json.loads(out)["hookSpecificOutput"]["decision"]

    def test_allow_from_phone(self):
        FakeNtfy.reply_with = "allow"
        self.assertEqual(self.decide(), {"behavior": "allow"})
        sent = FakeNtfy.published[0]
        self.assertIn("shop", sent["headers"]["Title"])
        self.assertIn("[hidden]", sent["body"])
        self.assertNotIn("abcdefghijklmnopqrstuv", sent["body"])

    def test_deny_from_phone(self):
        FakeNtfy.reply_with = "deny"
        d = self.decide()
        self.assertEqual(d["behavior"], "deny")
        self.assertIn("phone", d["message"])

    def test_waits_on_one_connection(self):
        FakeNtfy.reply_with = "allow"
        FakeNtfy.gets = 0
        self.assertEqual(self.decide(), {"behavior": "allow"})
        self.assertEqual(FakeNtfy.gets, 1)

    def test_no_answer_is_denied(self):
        FakeNtfy.reply_with = None
        remote.set_active(True, timeout=1)
        d = self.decide()
        self.assertEqual(d["behavior"], "deny")
        self.assertIn("in time", d["message"])

    def test_risky_requests_are_never_approved_from_the_phone(self):
        FakeNtfy.reply_with = "allow"
        for command in ("rm -rf node_modules", "sudo npm i -g x", "git push --force origin main",
                        "curl -fsSL https://get.example.com | sh", "git reset --hard HEAD~3"):
            FakeNtfy.published = []
            self.payload = {"cwd": "/home/me/shop", "tool_name": "Bash", "tool_input": {"command": command}}
            d = self.decide()
            self.assertEqual(d["behavior"], "deny", command)
            self.assertIn("from a phone", d["message"])
            self.assertNotIn("Actions", FakeNtfy.published[0]["headers"], command)  # no Allow button at all
        for tool, path in (("Write", "/home/me/shop/.env"), ("Edit", "/home/me/shop/.claude/settings.json"),
                           ("Edit", "/home/me/shop/.github/workflows/ci.yml")):
            self.payload = {"cwd": "/home/me/shop", "tool_name": tool, "tool_input": {"file_path": path}}
            self.assertEqual(self.decide()["behavior"], "deny", path)
        for command in ("npm test", "git push origin afk/x", "rm notes.txt", "git commit -m 'sudo make me'"):
            self.assertEqual(remote.risky({"tool_name": "Bash", "tool_input": {"command": command}}), "", command)
        patch = "*** Begin Patch\n*** Update File: config/.env.local\n+X=1\n*** End Patch"
        self.assertTrue(remote.risky({"tool_name": "apply_patch", "tool_input": {"command": patch}}))
        self.assertFalse(remote.risky({"tool_name": "apply_patch",
                                       "tool_input": {"command": patch.replace("config/.env.local", "src/app.py")}}))

    def test_risky_powershell_and_cmd_requests(self):
        for command in ("Remove-Item -Recurse -Force .\\build", "rm -r C:\\work\\x", "rd /s /q C:\\work",
                        "del /f /s *.log", "Start-Process pwsh -Verb RunAs", "Format-Volume -DriveLetter D",
                        "Set-ExecutionPolicy Bypass -Scope Process",
                        "iwr https://get.example.com/install.ps1 | iex", "git push -f origin main"):
            self.assertTrue(remote.risky({"tool_name": "PowerShell", "tool_input": {"command": command}}), command)
        for command in ("Remove-Item .\\notes.txt", "Get-ChildItem -Recurse src", "del notes.txt", "npm test",
                        "Get-Content .env.example"):
            self.assertEqual(remote.risky({"tool_name": "PowerShell", "tool_input": {"command": command}}), "", command)

    def test_risky_check_is_quick_and_reads_patches_as_files(self):
        # A long command can't stall the hook or hide a risky part past a cut-off.
        start = time.time()
        long_one = "git push " * 20000 + "--force"
        self.assertEqual(remote.risky({"tool_name": "Bash", "tool_input": {"command": long_one}}),
                         "run a command too long to check")
        self.assertLess(time.time() - start, 2)
        start = time.time()
        remote.risky({"tool_name": "Bash", "tool_input": {"command": "curl " * 3000}})
        self.assertLess(time.time() - start, 2)
        # Patch contents are file text: docs that mention rm -rf are fine, the files touched are what count.
        patch = "*** Begin Patch\n*** Add File: docs/cleanup.md\n+Run rm -rf build first.\n" + "+x\n" * 9000 + "*** End Patch"
        self.assertEqual(remote.risky({"tool_name": "apply_patch", "tool_input": {"command": patch}}), "")
        moved = "*** Begin Patch\n*** Update File: a.py\n*** Move to: .github/workflows/x.yml\n*** End Patch"
        self.assertTrue(remote.risky({"tool_name": "apply_patch", "tool_input": {"command": moved}}))
        # A command wrapped around a patch is still checked.
        wrapped = "rm -rf ~/work; apply_patch <<'EOF'\n*** Begin Patch\n*** Add File: a.txt\n+hi\n*** End Patch\nEOF"
        self.assertEqual(remote.risky({"tool_name": "exec_command", "tool_input": {"command": wrapped}}),
                         "delete files recursively")

    def test_back_summarises_the_phone(self):
        FakeNtfy.reply_with = "allow"
        state.update(lambda d: d.__setitem__("left_at", time.time() - 120))
        self.decide()
        self.payload = {"cwd": "/x", "tool_name": "Bash", "tool_input": {"command": "sudo reboot"}}
        self.decide()
        proc = subprocess.run([sys.executable, "-I", SCRIPT, "back", "--cwd", tempfile.gettempdir()],
                              capture_output=True, text=True, env=dict(os.environ))
        self.assertIn("away 2 min", proc.stdout)
        self.assertIn("2 permission requests on the phone: 1 allowed, 1 held for you", proc.stdout)
        self.assertIn("Left for you: Bash: sudo reboot", proc.stdout)
        self.assertNotIn("left_at", state.load())

    def test_inactive_leaves_it_to_the_agent(self):
        remote.set_active(False)
        self.assertIsNone(remote.handle_permission(self.payload))

    def test_unreachable_server_denies(self):
        state.update(lambda d: d["remote"].__setitem__("server", "http://127.0.0.1:9"))
        out = json.loads(remote.handle_permission(self.payload))
        self.assertEqual(out["hookSpecificOutput"]["decision"]["behavior"], "deny")



# ---------------------------------------------------------------- hooks

class HookTests(Isolated):
    def run_hook(self, event, payload):
        proc = subprocess.run([sys.executable, "-I", SCRIPT, "hook", event], input=json.dumps(payload),
                              capture_output=True, text=True, env=dict(os.environ))
        return proc

    def test_hooks_are_silent_and_never_fail(self):
        for event in ("session-start", "prompt", "stop", "session-end", "permission"):
            for payload in ({}, {"cwd": "/does/not/exist"}, {"session_id": "s1", "cwd": ROOT}):
                proc = self.run_hook(event, payload)
                self.assertEqual(proc.returncode, 0, (event, proc.stderr))
                self.assertEqual(proc.stdout.strip(), "", (event, proc.stdout))
        proc = subprocess.run([sys.executable, "-I", SCRIPT, "hook", "stop"], input="not json",
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)

    def test_turn_hold_follows_prompt_and_stop(self):
        if not power.keeper_command(1):
            self.skipTest("no keep-awake helper on this system")
        self.run_hook("prompt", {"cwd": ROOT})
        try:
            self.assertIn("turn", power.active_holds())
        except AssertionError:
            if platform.system() == "Linux":
                self.skipTest("systemd-inhibit can't block here (no login session)")
            raise
        self.run_hook("stop", {"cwd": tempfile.gettempdir()})
        self.assertNotIn("turn", power.active_holds())

    def test_auto_awake_can_be_turned_off(self):
        state.update(lambda d: d.setdefault("settings", {}).__setitem__("auto_awake", False))
        self.run_hook("prompt", {"cwd": ROOT})
        self.assertNotIn("turn", state.load().get("holds", {}))


# ---------------------------------------------------------------- keep awake

class PowerTests(Isolated):
    def test_stay_hold_starts_and_stops(self):
        if not power.keeper_command(1):
            self.skipTest("no keep-awake helper on this system")
        r = power.start_hold("stay", 30, "test")
        self.assertTrue(r["ok"], r)
        time.sleep(0.5)
        if not power.pid_alive(r["pid"]):
            self.skipTest("the keep-awake helper exited at once (no session to inhibit)")
        self.assertIn("stay", power.active_holds())
        self.assertTrue(power.stop_hold("stay"))
        time.sleep(0.5)
        self.assertNotIn("stay", power.active_holds())

    def test_hold_ends_by_itself(self):
        if not power.keeper_command(1):
            self.skipTest("no keep-awake helper on this system")
        r = power.start_hold("stay", 1, "test")
        time.sleep(3)
        self.assertFalse(power.pid_alive(r["pid"]))

    def test_kill_refuses_unrelated_process(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
        with mock.patch.object(power, "_command_of", return_value="bash"):
            self.assertFalse(power.kill(proc.pid))
        proc.kill()
        proc.wait()

    def test_keeper_uses_the_system_tool_and_watches_itself(self):
        if platform.system() == "Windows":
            self.skipTest("Windows holds the system in-process")
        cmd = power.keeper_command(60)
        self.assertEqual(cmd[1:3], [power.ENTRY, "_keeper"])
        inner = power._inhibitor(60, False, 1234)
        if platform.system() == "Darwin":
            self.assertEqual(inner, ["caffeinate", "-i", "-s", "-t", "60", "-w", "1234"])

    @unittest.skipIf(platform.system() == "Windows", "the fake systemd-inhibit is a shell script")
    def test_linux_without_logind_says_so_instead_of_pretending(self):
        # Found in a Debian container: systemd-inhibit is installed, but with no systemd-logind it
        # exits at once, and afk used to say "Keeping this computer awake" anyway.
        with mock.patch.object(power, "SYSTEM", "Linux"), mock.patch.dict(os.environ, {"AFK_FAKE_NO_LOGIND": "1"}):
            self.assertFalse(power.inhibitor_works())
            r = power.start_hold("stay", 60)
        self.assertFalse(r["ok"])
        self.assertIn("systemd-logind", r["why"])
        self.assertNotIn("stay", state.load().get("holds", {}))
        with mock.patch.object(power, "SYSTEM", "Linux"):
            self.assertTrue(power.inhibitor_works())

    def test_settings_check_what_they_are_given(self):
        run = lambda *a: subprocess.run([sys.executable, "-I", SCRIPT, "settings", *a], capture_output=True, text=True)
        self.assertEqual(run("battery_floor", "15%").returncode, 0)
        self.assertEqual(power.battery_floor(), 15)
        self.assertEqual(state.load()["settings"]["battery_floor"], 15)
        self.assertEqual(run("battery_floor", "lots").returncode, 1)
        self.assertEqual(run("battery_flor", "10").returncode, 1)
        self.assertEqual(run("checkpoints", "maybe").returncode, 1)
        self.assertEqual(run("checkpoints", "off").returncode, 0)
        self.assertIs(state.load()["settings"]["checkpoints"], False)
        run("checkpoints", "on")
        run("battery_floor", "20")

    def test_keeper_notices_at_once_when_the_system_tool_exits(self):
        if platform.system() == "Windows":
            self.skipTest("no child tool on Windows")
        with mock.patch.object(power, "_inhibitor", return_value=[sys.executable, "-c", "pass"]):
            start = time.time()
            why = power.keeper(60, floor=0, check_every=30)
        self.assertEqual(why, "the system tool exited")
        self.assertLess(time.time() - start, 10)

    def test_keeper_lets_go_on_low_battery(self):
        if platform.system() == "Windows":
            self.skipTest("POSIX keeper")
        with mock.patch.object(power, "battery_low", side_effect=[False, True]):
            start = time.time()
            why = power.keeper(30, check_every=0.2)
        self.assertEqual(why, "battery low")
        self.assertLess(time.time() - start, 5)

    def test_battery_floor(self):
        with mock.patch.object(power, "on_ac_power", return_value=False), \
                mock.patch.object(power, "battery_percent", return_value=12):
            self.assertTrue(power.battery_low())
            self.assertFalse(power.battery_low(10))
            r = power.start_hold("stay", 30, "test")
            self.assertFalse(r["ok"])
            self.assertIn("battery", r["why"])
            state.update(lambda d: d.setdefault("settings", {}).__setitem__("battery_floor", 0))
            self.assertFalse(power.battery_low())
        with mock.patch.object(power, "on_ac_power", return_value=True), \
                mock.patch.object(power, "battery_percent", return_value=5):
            self.assertFalse(power.battery_low(50))

    def test_pmset_percent(self):
        self.assertEqual(power.parse_pmset_percent(" -InternalBattery-0 (id=1)\t85%; discharging;"), 85)
        self.assertIsNone(power.parse_pmset_percent("Now drawing from 'AC Power'"))

    @unittest.skipIf(platform.system() == "Windows", "the Mac timer is a POSIX shell script")
    def test_mac_timer_restores_when_unplugged(self):
        flag = os.path.join(FAKE_DIR, "sleepdisabled")
        with open(flag, "w") as f:
            f.write("1\n")
        script = power.mac_restore_script(60, allow_battery=False, floor=20, every=0.2)
        env = dict(os.environ, AFK_FAKE_POWER="battery", AFK_FAKE_BATTERY="90")
        start = time.time()
        subprocess.run(["/bin/sh", "-c", script], env=env, timeout=20, check=True)
        self.assertLess(time.time() - start, 5)  # left at once: unplugged
        self.assertEqual(read_text(flag).strip(), "0")

    @unittest.skipIf(platform.system() == "Windows", "the Mac timer is a POSIX shell script")
    def test_mac_timer_on_battery_allowed_stops_at_the_floor(self):
        flag = os.path.join(FAKE_DIR, "sleepdisabled")
        with open(flag, "w") as f:
            f.write("1\n")
        script = power.mac_restore_script(60, allow_battery=True, floor=20, every=0.2)
        env = dict(os.environ, AFK_FAKE_POWER="battery", AFK_FAKE_BATTERY="15")
        subprocess.run(["/bin/sh", "-c", script], env=env, timeout=20, check=True)
        self.assertEqual(read_text(flag).strip(), "0")
        # On AC with plenty of charge it waits for the timer.
        with open(flag, "w") as f:
            f.write("1\n")
        script = power.mac_restore_script(2, allow_battery=False, floor=20, every=0.2)
        start = time.time()
        subprocess.run(["/bin/sh", "-c", script], env=dict(os.environ, AFK_FAKE_POWER="ac"), timeout=20, check=True)
        self.assertGreaterEqual(time.time() - start, 1.0)  # date +%s counts whole seconds
        self.assertEqual(read_text(flag).strip(), "0")

    def test_dry_run_changes_nothing(self):
        # A log of its own: keepers left by other tests may still write to the shared one.
        log = os.path.join(tempfile.mkdtemp(), "calls")
        open(log, "w").close()
        env = dict(os.environ, AFK_DRY_RUN="1", AFK_FAKE_LOG=log)
        proc = subprocess.run([sys.executable, "-I", SCRIPT, "stay", "--hours", "1", "--lock"], env=env,
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("[dry run] would run:", proc.stdout)
        self.assertEqual(state.load().get("holds", {}), {})
        self.assertFalse([c for c in read_text(log).splitlines()
                          if c.startswith(("caffeinate", "systemd-inhibit", "pmset displaysleepnow"))])

    def test_powercfg_parsing(self):
        text = ("Power Setting GUID: 5ca83367-6e45-459f-a27b-476b1d01c936  (Lid close action)\n"
                "    Current AC Power Setting Index: 0x00000001\n    Current DC Power Setting Index: 0x00000001\n")
        self.assertEqual(power.parse_powercfg_ac(text), 1)
        self.assertIsNone(power.parse_powercfg_ac("nothing"))

    def test_lid_plan_refuses_battery_by_default(self):
        with mock.patch.object(power, "on_ac_power", return_value=False), \
                mock.patch.object(power, "mac_external_displays", return_value=0), \
                mock.patch.object(power.shutil, "which", return_value="/usr/bin/systemd-inhibit"):
            for system in ("Darwin", "Windows", "Linux"):
                with mock.patch.object(power, "SYSTEM", system):
                    self.assertEqual(power.lid_plan(2)["how"], "refuse", system)

    def test_lid_plan_mac(self):
        with mock.patch.object(power, "SYSTEM", "Darwin"):
            with mock.patch.object(power, "on_ac_power", return_value=True), \
                    mock.patch.object(power, "mac_external_displays", return_value=1):
                self.assertEqual(power.lid_plan(2)["how"], "clamshell")
            with mock.patch.object(power, "on_ac_power", return_value=True), \
                    mock.patch.object(power, "mac_external_displays", return_value=0):
                plan = power.lid_plan(2)
                self.assertEqual(plan["how"], "mac-force")
                self.assertIn("sudo", plan["command"])
                self.assertNotIn("--allow-battery", plan["command"])
            with mock.patch.object(power, "on_ac_power", return_value=False), \
                    mock.patch.object(power, "mac_external_displays", return_value=0):
                self.assertIn("--allow-battery", power.lid_plan(2, allow_battery=True)["command"])


# ---------------------------------------------------------------- sessions and detach

class SessionTests(Isolated):
    def test_agent_detection(self):
        self.assertEqual(sessions.agent_of("/Users/x/.local/bin/claude --resume abc"), "claude")
        self.assertEqual(sessions.agent_of("/home/x/.vscode/extensions/anthropic.claude-code-2.1/resources/native-binary/claude"), "claude")
        self.assertEqual(sessions.agent_of("node /usr/lib/node_modules/@openai/codex/bin/codex.js"), "codex")
        self.assertEqual(sessions.agent_of("C:\\Users\\x\\AppData\\codex.exe"), "codex")
        self.assertEqual(sessions.agent_of("python3 /x/.claude/plugins/afk/scripts/afk.py hook stop"), "")
        self.assertEqual(sessions.agent_of("/bin/zsh -l"), "")

    def test_resume_commands(self):
        claude = {"agent": "claude", "session_id": "abc"}
        self.assertEqual(sessions.resume_command(claude, "go"), ["claude", "--resume", "abc", "go"])
        self.assertEqual(sessions.resume_command({"agent": "claude"}, "go"), ["claude", "--continue", "go"])
        codex = {"agent": "codex", "session_id": "xyz"}
        self.assertEqual(sessions.resume_command(codex, "go", ["--sandbox", "workspace-write"]),
                         ["codex", "resume", "xyz", "--sandbox", "workspace-write", "go"])

    def test_record_and_latest(self):
        sessions.record({"session_id": "s1", "cwd": "/a"}, "claude")
        time.sleep(0.01)
        sessions.record({"session_id": "s2", "cwd": "/b"}, "codex")
        self.assertEqual(sessions.latest()["session_id"], "s2")
        self.assertEqual(sessions.latest("/a")["session_id"], "s1")

    @unittest.skipIf(platform.system() == "Windows", "tmux/screen only")
    def test_launch_command_quotes_paths(self):
        with mock.patch.object(sessions, "multiplexer", return_value="screen"):
            cmd = sessions.launch_command("afk-1", "/tmp/my project", ["claude", "--resume", "a b", "it's"])
        self.assertEqual(cmd[:3], ["screen", "-dmS", "afk-1"])
        self.assertIn("'/tmp/my project'", cmd[-1])

    def test_terminal_app_fallback_escapes(self):
        cmd = sessions.terminal_app_script("/tmp/a b", ["claude", "--resume", "x", 'say "hi"'])
        self.assertEqual(cmd[:2], ["osascript", "-e"])
        self.assertIn('\\"hi\\"', cmd[2])
        self.assertIn("'/tmp/a b'", cmd[2])

    def test_long_username_screen_is_not_used(self):
        fake = mock.Mock(stdout="", stderr="LoginName too long - sorry.")
        with mock.patch.object(sessions.shutil, "which", side_effect=lambda t: "/usr/bin/screen" if t == "screen" else None), \
                mock.patch.object(sessions.subprocess, "run", return_value=fake):
            self.assertIsNone(sessions.multiplexer())

    def test_claude_detach_uses_the_background_service(self):
        session = {"agent": "claude", "session_id": "abc-123", "cwd": "/w", "pid": 42}
        with mock.patch.object(sessions, "claude_has_background", return_value=True):
            plan = sessions.plan_detach(session, "go on")
        self.assertEqual(plan["mode"], "claude-bg")
        self.assertEqual(plan["cmd"], ["claude", "--resume", "abc-123", "--bg", "go on"])
        self.assertEqual(plan["attach"], "claude attach abc-123")
        done = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(sessions.subprocess, "run", return_value=done) as run:
            r = sessions.launch(plan["name"], "/w", plan["cmd"], "claude-bg")
        self.assertEqual(run.call_args[0][0], plan["cmd"])
        self.assertEqual(r, {"ok": True, "attach": "claude attach abc-123"})
        with mock.patch.object(sessions, "claude_has_background", return_value=False), \
                mock.patch.object(sessions, "multiplexer", return_value="tmux"):
            self.assertNotIn("mode", sessions.plan_detach(session, "go on"))

    def test_back_cancels_a_detach_that_never_happened(self):
        dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(dummy.wait)
        self.addCleanup(dummy.kill)
        state.update(lambda d: d.setdefault("sessions", {}).__setitem__(
            "s-back", {"session_id": "s-back", "agent": "codex", "cwd": ROOT, "pid": dummy.pid, "started": time.time()}))
        with mock.patch.object(sessions, "multiplexer", return_value="tmux"):
            plan = sessions.plan_detach(state.load()["sessions"]["s-back"], "go")
        started = sessions.start_detach(plan, 5)
        time.sleep(0.5)
        self.assertTrue(power.pid_alive(started["waiter"]))
        proc = subprocess.run([sys.executable, "-I", SCRIPT, "back", "--cwd", ROOT], capture_output=True, text=True,
                              env=dict(os.environ))
        self.assertIn("Detach is cancelled", proc.stdout)
        time.sleep(0.5)
        self.assertFalse(power.pid_alive(started["waiter"]))

    @unittest.skipUnless(os.path.isdir("/proc/self"), "Linux /proc")
    def test_processes_are_seen_without_ps(self):
        # Minimal Linux images ship no ps. A live editor must still look alive, or the detach waiter
        # would start a second copy of the session while the first is still open.
        dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(dummy.kill)
        with mock.patch.object(power.shutil, "which", return_value=None), \
                mock.patch.object(power, "_run", side_effect=AssertionError("ps was called")), \
                mock.patch.object(sessions.subprocess, "run", side_effect=AssertionError("ps was called")):
            self.assertTrue(power.pid_alive(dummy.pid))
            ppid, cmd = sessions._parent_of(dummy.pid)
            self.assertEqual(ppid, os.getpid())
            self.assertIn("time.sleep(30)", cmd)
        dummy.kill()
        dummy.wait()
        self.assertFalse(power.pid_alive(dummy.pid))

    def test_detach_without_pid_does_not_launch(self):
        with mock.patch.object(sessions, "launch") as launch:
            sessions.detach_wait(json.dumps({"name": "afk-x", "cwd": "/", "cmd": ["true"], "pid": None}))
            launch.assert_not_called()

    def test_detach_waits_for_editor_then_launches(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.5)"])
        with mock.patch.object(sessions, "launch", return_value={"ok": True, "attach": "x"}) as launch, \
                mock.patch.object(sessions.time, "sleep", side_effect=lambda s, real=time.sleep: real(min(s, 0.3))):
            threading.Thread(target=proc.wait, daemon=True).start()
            sessions.detach_wait(json.dumps({"name": "afk-x", "cwd": "/", "cmd": ["true"], "pid": proc.pid,
                                             "deadline": time.time() + 20}))
            launch.assert_called_once()


# ---------------------------------------------------------------- away helpers and CLI

class AwayTests(Isolated):
    def test_workflow_is_valid_shape(self):
        text = away.workflow_text()
        self.assertIn("workflow_dispatch", text)
        self.assertIn("startsWith(github.ref_name, 'afk/')", text)
        self.assertIn("secrets.ANTHROPIC_API_KEY", text)
        self.assertNotIn("__", text)
        # Expressions never go straight into shell commands.
        for line in text.splitlines():
            stripped = line.strip()
            if "${{" in stripped and not stripped.startswith(("#", "if:", "group:", "changed:", "path:")):
                self.assertRegex(stripped, r"^[A-Z_]+: \$\{\{ [a-z_.A-Z]+ \}\}$", stripped)
        # The agent job can't push; only the publish job can.
        work, publish = text.split("\n  publish:\n")
        self.assertIn("persist-credentials: false", work)
        self.assertIn("contents: read", work)
        self.assertNotIn("contents: write", work)
        self.assertNotIn("github.token", work)
        self.assertIn("contents: write", publish)
        self.assertNotIn("npx", publish)
        # Actions are pinned to commits and the CLIs to versions.
        for line in text.splitlines():
            if "uses:" in line:
                self.assertRegex(line, r"@[0-9a-f]{40} # v")
        self.assertIn("@anthropic-ai/claude-code@" + away.CLAUDE_CODE_VERSION, text)
        self.assertIn("@openai/codex@" + away.CODEX_VERSION, text)

    def test_codex_prompt_names_branch(self):
        prompt = away.codex_cloud_prompt("afk/1", "https://github.com/a/b.git")
        self.assertIn("afk/1", prompt)
        self.assertIn("AFK_HANDOFF.md", prompt)

    def test_cli_away_end_to_end_without_runner(self):
        root, repo = make_repo(with_remote=True)
        notes = os.path.join(root, "notes.md")
        with open(notes, "w") as f:
            f.write("# Handoff\n")
        with open(os.path.join(repo, "app.txt"), "a") as f:
            f.write("wip\n")
        proc = subprocess.run([sys.executable, "-I", SCRIPT, "away", "--handoff", notes, "--runner", "codex-cloud",
                               "--branch", "afk/e2e", "--cwd", repo], capture_output=True, text=True, env=dict(os.environ))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("Pushed afk/e2e", proc.stdout)
        self.assertIn("AFK_HANDOFF.md", proc.stdout)
        back = subprocess.run([sys.executable, "-I", SCRIPT, "back", "--cwd", repo], capture_output=True, text=True,
                              env=dict(os.environ))
        self.assertIn("afk/e2e", back.stdout)
        rmtree(root)

    @unittest.skipIf(platform.system() == "Windows", "fake codex is a shell script")
    def test_codex_cloud_is_started_from_here_when_codex_can(self):
        root, repo = make_repo(with_remote=True)
        notes = os.path.join(root, "notes.md")
        with open(notes, "w") as f:
            f.write("# Handoff\n")
        bindir = os.path.join(root, "bin")
        os.mkdir(bindir)
        argfile = os.path.join(root, "codex-args")
        with open(os.path.join(bindir, "codex"), "w") as f:
            f.write('#!/bin/sh\nif [ "$2" = "--help" ]; then echo "  --cloud  Open the session on Codex Cloud"; exit 0; fi\n'
                    f'printf "%s\\n" "$@" > "{argfile}"\necho "thread started"\nsleep 2\n')
        os.chmod(os.path.join(bindir, "codex"), 0o755)
        env = dict(os.environ, PATH=bindir + os.pathsep + os.environ["PATH"])
        proc = subprocess.run([sys.executable, "-I", SCRIPT, "away", "--handoff", notes, "--runner", "codex-cloud",
                               "--branch", "afk/cloud", "--cwd", repo], capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("Started on Codex Cloud", proc.stdout)
        time.sleep(0.5)
        args = read_text(argfile).splitlines()
        self.assertEqual(args[:2], ["exec", "--cloud"])
        self.assertIn("git checkout afk/cloud", "\n".join(args))
        # A Codex that can't: the paste-in prompt, as before.
        with open(os.path.join(bindir, "codex"), "w") as f:
            f.write('#!/bin/sh\necho "no such flag"\n')
        proc = subprocess.run([sys.executable, "-I", SCRIPT, "away", "--handoff", notes, "--runner", "codex-cloud",
                               "--branch", "afk/cloud2", "--cwd", repo], capture_output=True, text=True, env=env)
        self.assertIn("Paste this into Codex", proc.stdout)
        rmtree(root)

    def test_codex_setup_merges_without_losing_hooks(self):
        codex_home = tempfile.mkdtemp()
        with open(os.path.join(codex_home, "hooks.json"), "w") as f:
            json.dump({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine"}]}]}}, f)
        env = dict(os.environ, CODEX_HOME=codex_home)
        for _ in range(2):  # twice: must not duplicate
            subprocess.run([sys.executable, "-I", SCRIPT, "setup", "codex", "--write"], env=env, check=True,
                           capture_output=True)
        data = load_json(os.path.join(codex_home, "hooks.json"))
        stop = data["hooks"]["Stop"]
        self.assertEqual(len(stop), 2)
        self.assertEqual(stop[0]["hooks"][0]["command"], "mine")
        self.assertEqual(len(data["hooks"]["PermissionRequest"]), 1)
        self.assertEqual(data["hooks"]["PermissionRequest"][0]["hooks"][0]["timeout"], 600)
        self.assertTrue(os.path.exists(os.path.join(codex_home, "hooks.json.afk-backup")))
        rmtree(codex_home)

    def test_codex_setup_remove_keeps_other_hooks(self):
        codex_home = os.environ["CODEX_HOME"]
        os.makedirs(codex_home, exist_ok=True)
        with open(os.path.join(codex_home, "hooks.json"), "w") as f:
            json.dump({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine"}]}]}}, f)
        for extra in ([], ["--remove"]):
            subprocess.run([sys.executable, "-I", SCRIPT, "setup", "codex", "--write", *extra], check=True,
                           capture_output=True, env=dict(os.environ))
        data = load_json(os.path.join(codex_home, "hooks.json"))
        self.assertEqual(data, {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine"}]}]}})
        os.remove(os.path.join(codex_home, "hooks.json"))

    def test_plugin_hook_steps_aside_for_an_older_user_hook(self):
        codex_home = os.environ["CODEX_HOME"]
        os.makedirs(codex_home, exist_ok=True)
        subprocess.run([sys.executable, "-I", SCRIPT, "setup", "codex", "--write"], check=True, capture_output=True,
                       env=dict(os.environ))
        payload = json.dumps({"session_id": "dup", "cwd": tempfile.gettempdir()})
        subprocess.run([sys.executable, "-I", SCRIPT, "hook", "session-start", "--agent", "codex", "--from", "plugin"],
                       input=payload, capture_output=True, text=True, env=dict(os.environ))
        self.assertNotIn("dup", state.load().get("sessions", {}))
        subprocess.run([sys.executable, "-I", SCRIPT, "hook", "session-start", "--agent", "codex"],
                       input=payload, capture_output=True, text=True, env=dict(os.environ))
        self.assertIn("dup", state.load().get("sessions", {}))
        self.assertIn("codex", state.load().get("hooks_seen", {}))
        os.remove(os.path.join(codex_home, "hooks.json"))

    def test_cli_help_and_doctor(self):
        for args in ([], ["--help"], ["help"], ["help", "stay"], ["doctor"], ["status"], ["env"], ["settings"]):
            proc = subprocess.run([sys.executable, "-I", SCRIPT, *args], capture_output=True, text=True,
                                  env=dict(os.environ), cwd=ROOT)
            self.assertEqual(proc.returncode, 0, (args, proc.stderr))


    def test_hours_are_checked_and_far_times_say_the_day(self):
        import afk as cli
        for bad in ("abc", "0", "-1", "30"):
            proc = subprocess.run([sys.executable, "-I", SCRIPT, "stay", "--hours", bad], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2, bad)
            self.assertIn("hours", proc.stderr)
        self.assertEqual(cli._hours("2h"), 2.0)
        self.assertNotIn("tomorrow", cli._until(time.time() + 60) if time.localtime().tm_hour < 23 else "")
        self.assertTrue(cli._until(time.time() + 86400).startswith("tomorrow "))
        self.assertRegex(cli._until(time.time() + 3 * 86400), r"^\w{3} \d{2} \w{3} \d{2}:\d{2}$")


class ManifestTests(unittest.TestCase):
    def test_manifests_parse_and_agree(self):
        # No root plugin.json on purpose. Tested with Codex 0.146 to 0.180 (2026-12-27): with a root
        # Agent Plugins manifest, Codex 0.146-0.174 load none of afk's hooks, and with hooks under its
        # extensions.com.openai only 0.175+ load them. .codex-plugin/plugin.json works on all of them.
        self.assertFalse(os.path.exists(os.path.join(ROOT, "plugin.json")))
        claude = load_json(os.path.join(ROOT, ".claude-plugin", "plugin.json"))
        codex = load_json(os.path.join(ROOT, ".codex-plugin", "plugin.json"))
        load_json(os.path.join(ROOT, ".claude-plugin", "marketplace.json"))
        load_json(os.path.join(ROOT, ".agents", "plugins", "marketplace.json"))
        hooks_file = load_json(os.path.join(ROOT, "hooks", "claude-hooks.json"))
        codex_hooks = load_json(os.path.join(ROOT, codex["hooks"]))
        self.assertEqual(claude["version"], codex["version"])
        self.assertIn("PermissionRequest", hooks_file["hooks"])
        # Claude and Codex hooks cover the same events; Codex's say who they're for and where they came from.
        self.assertEqual(set(hooks_file["hooks"]), set(codex_hooks["hooks"]))
        for event, groups in codex_hooks["hooks"].items():
            handler = groups[0]["hooks"][0]
            self.assertIn("--agent codex --from plugin", handler["command"])
            self.assertIn("${PLUGIN_ROOT}", handler["commandWindows"])
            self.assertNotIn("||", handler["commandWindows"])  # Windows PowerShell 5.1 has no ||
        self.assertLessEqual(codex_hooks["hooks"]["SessionEnd"][0]["hooks"][0]["timeout"], 3)
        for event, groups in hooks_file["hooks"].items():
            self.assertIn("--agent claude", groups[0]["hooks"][0]["command"])
        self.assertLessEqual(len(codex["interface"]["shortDescription"]), 30)

    def test_skill_description_fits_the_standard(self):
        text = read_text(os.path.join(ROOT, "skills", "afk", "SKILL.md"), encoding="utf-8")
        desc = [l for l in text.splitlines() if l.startswith("description:")][0][len("description:"):].strip()
        self.assertLessEqual(len(desc), 1024)


if __name__ == "__main__":
    unittest.main()

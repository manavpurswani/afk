"""Sending work to a machine that stays on: the agent's cloud, or GitHub Actions."""

import os
import shutil
import subprocess

from . import gitops, power, redact, state

WORKFLOW_PATH = ".github/workflows/afk.yml"

CONTINUE_PROMPT = ("Read AFK_HANDOFF.md at the repository root and carry on with the work it describes. "
                   "Work on this branch only, commit as you go, and never push to the main branch. "
                   "When you finish or get stuck, update AFK_HANDOFF.md with what you did and what's left.")


def claude_cloud(repo: str, branch: str) -> dict:
    """Start a Claude Code cloud session on the afk branch (it clones the current branch of a checkout)."""
    if not shutil.which("claude"):
        return {"ok": False, "why": "The claude command isn't on PATH."}
    path = gitops.worktree_for(repo, branch)
    try:
        proc = subprocess.run(["claude", "--cloud", CONTINUE_PROMPT], cwd=path,
                              capture_output=True, text=True, timeout=180)
        out = redact.mask((proc.stdout or "") + (proc.stderr or "")).strip()
        ok = proc.returncode == 0
    except (OSError, subprocess.SubprocessError) as e:
        out, ok = str(e), False
    finally:
        gitops.remove_worktree(repo, path)
    state.update(lambda d: d.setdefault("away", {}).__setitem__("claude_cloud", {"branch": branch, "output": out[-800:]}))
    return {"ok": ok, "output": out[-800:],
            "back": "claude --teleport   (pick the session; needs a clean working tree in this repo)"}


def codex_cloud_prompt(branch: str, remote: str) -> str:
    return (f"Repository: {remote}\nBranch: {branch}\n\n"
            f"First check out the branch {branch} (git fetch origin {branch} && git checkout {branch}). "
            f"{CONTINUE_PROMPT}\n\nWhen you're done, open a pull request from this branch.")


def codex_has_cloud() -> bool:
    """Codex CLI 0.175 and newer can start a Codex Cloud task with `codex exec --cloud`."""
    if not shutil.which("codex"):
        return False
    try:
        out = subprocess.run(["codex", "exec", "--help"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return "--cloud" in (out.stdout + out.stderr)


def codex_cloud(repo: str, branch: str, wait: float = 20.0) -> dict:
    """Start the Codex Cloud task from here. `codex exec --cloud` streams the task until it
    finishes, so it runs on its own in the background, with its output in ~/.afk."""
    import time
    prompt = codex_cloud_prompt(branch, gitops.remote_url(repo))
    log_path = os.path.join(str(state.home()), "codex-cloud-" + branch.replace("/", "-") + ".log")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    kwargs = power._detach_kwargs()
    with open(log_path, "w", encoding="utf-8") as log:
        kwargs.update(stdout=log, stderr=subprocess.STDOUT)
        try:
            proc = subprocess.Popen(["codex", "exec", "--cloud", prompt], cwd=repo, **kwargs)
        except OSError as e:
            return {"ok": False, "why": str(e), "log": log_path}
    deadline = time.time() + wait
    while time.time() < deadline and proc.poll() is None:
        time.sleep(0.5)
    if proc.poll() not in (None, 0):
        with open(log_path, encoding="utf-8", errors="replace") as f:
            tail = redact.mask(f.read()[-600:]).strip()
        return {"ok": False, "why": tail or f"codex exited with {proc.returncode}", "log": log_path}
    state.update(lambda d: d.setdefault("away", {}).__setitem__("codex_cloud", {"branch": branch, "log": log_path}))
    return {"ok": True, "log": log_path}


WORKFLOW = """# Added by afk (https://github.com/manavpurswani/afk).
# Runs an AI agent on an afk/ branch while your computer is off, then opens a pull request.
# Started only by `afk away --runner actions` (workflow_dispatch). It bills your API key, not a subscription.
#
# Two jobs on purpose. The agent job can read the repository but never holds a
# token that can push: whatever it changes leaves as a patch. The publish job
# has no agent in it; it applies that patch to a fresh checkout and pushes.
# Actions and CLIs are pinned. Run `afk actions install` again to update them.
name: afk
on:
  workflow_dispatch:
    inputs:
      agent:
        description: "claude or codex"
        required: true
        default: "claude"
permissions: {}
concurrency:
  group: afk-${{ github.ref }}
jobs:
  work:
    if: startsWith(github.ref_name, 'afk/')
    runs-on: ubuntu-latest
    timeout-minutes: 300
    permissions:
      contents: read
    env:
      AFK_PROMPT: "__PROMPT__"
    outputs:
      changed: ${{ steps.patch.outputs.changed }}
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - uses: actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce # v7.2.0
        with:
          node-version: 24
          package-manager-cache: false  # no shared cache in a run that holds API keys
      - name: Prepare
        env:
          AFK_ENV_FILE: ${{ secrets.AFK_ENV_FILE }}
        run: |
          git config user.name "afk"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git rev-parse HEAD > "$RUNNER_TEMP/afk-base"
          if [ -n "$AFK_ENV_FILE" ]; then printf '%s\\n' "$AFK_ENV_FILE" > .env; fi
      - name: Continue with Claude Code
        if: inputs.agent == 'claude'
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
        run: |
          npx -y @anthropic-ai/claude-code@__CLAUDE_VERSION__ -p "$AFK_PROMPT" --permission-mode acceptEdits \\
            --allowedTools "Bash(git:*),Bash(npm:*),Bash(npx:*),Bash(pnpm:*),Bash(yarn:*),Bash(python3:*),Bash(pytest:*),Read,Edit,Write,Glob,Grep"
      - name: Continue with Codex
        if: inputs.agent == 'codex'
        env:
          OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
        run: npx -y @openai/codex@__CODEX_VERSION__ exec --sandbox workspace-write "$AFK_PROMPT"
      - name: Save the work as a patch
        id: patch
        if: always()
        run: |
          rm -f .env
          git add -A
          git diff --cached --binary "$(cat "$RUNNER_TEMP/afk-base")" > "$RUNNER_TEMP/afk.patch"
          if [ -s "$RUNNER_TEMP/afk.patch" ]; then echo "changed=true" >> "$GITHUB_OUTPUT"; fi
      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
        if: always() && steps.patch.outputs.changed == 'true'
        with:
          name: afk-patch
          path: ${{ runner.temp }}/afk.patch
          retention-days: 3
  publish:
    needs: work
    if: always() && needs.work.outputs.changed == 'true'
    runs-on: ubuntu-latest
    permissions:
      contents: write
      pull-requests: write
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
      - uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8.0.2
        with:
          name: afk-patch
          path: ${{ runner.temp }}
      - name: Commit, push and open a pull request
        env:
          GH_TOKEN: ${{ github.token }}
          BRANCH: ${{ github.ref_name }}
        run: |
          git apply --index --binary "$RUNNER_TEMP/afk.patch"
          git config user.name "afk"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git -c core.hooksPath=/dev/null commit -m "afk: work done while away"
          git -c core.hooksPath=/dev/null push origin "HEAD:refs/heads/$BRANCH"
          gh pr view "$BRANCH" --json url >/dev/null 2>&1 || gh pr create --draft --head "$BRANCH" --fill --title "afk: $BRANCH" --body "Work an agent did on GitHub Actions while you were away. Read AFK_HANDOFF.md first."
"""

# Pinned so a new release can't change what runs with your keys. Both were at
# least two weeks old when pinned.
CLAUDE_CODE_VERSION = "2.1.346"
CODEX_VERSION = "0.177.3"


def workflow_text() -> str:
    return (WORKFLOW.replace("__PROMPT__", CONTINUE_PROMPT.replace('"', "'"))
            .replace("__CLAUDE_VERSION__", CLAUDE_CODE_VERSION)
            .replace("__CODEX_VERSION__", CODEX_VERSION))


def actions_ready(repo: str) -> dict:
    path = os.path.join(repo, WORKFLOW_PATH)
    on_disk = os.path.exists(path)
    default = gitops.git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], repo, check=False).replace("origin/", "") or "main"
    on_default = bool(gitops.git(["ls-tree", "--name-only", f"origin/{default}", WORKFLOW_PATH], repo, check=False))
    return {"file": on_disk, "on_default_branch": on_default, "default_branch": default, "gh": bool(shutil.which("gh"))}


def install_workflow(repo: str) -> str:
    path = os.path.join(repo, WORKFLOW_PATH)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(workflow_text())
    return path


def dispatch_actions(repo: str, branch: str, agent: str) -> dict:
    if not shutil.which("gh"):
        return {"ok": False, "why": "The GitHub CLI (gh) is needed to start the workflow."}
    proc = subprocess.run(["gh", "workflow", "run", "afk.yml", "--ref", branch, "-f", f"agent={agent}"],
                          cwd=repo, capture_output=True, text=True)
    out = redact.mask((proc.stdout or "") + (proc.stderr or "")).strip()
    return {"ok": proc.returncode == 0, "output": out,
            "back": f"gh run list --workflow afk.yml --branch {branch}   then   gh pr list --head {branch}"}


def secret_names_needed(agent: str) -> list:
    return ["ANTHROPIC_API_KEY"] if agent == "claude" else ["OPENAI_API_KEY"]


def existing_secrets(repo: str) -> list:
    if not shutil.which("gh"):
        return []
    proc = subprocess.run(["gh", "secret", "list"], cwd=repo, capture_output=True, text=True)
    return [line.split()[0] for line in proc.stdout.splitlines() if line.strip()]

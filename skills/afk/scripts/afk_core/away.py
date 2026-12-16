"""Sending work to a machine that stays on: the agent's cloud, or GitHub Actions."""

import os
import shutil
import subprocess

from . import gitops, redact, state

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
    return (f"Repository: {remote}\nBranch: {branch}\n\n{CONTINUE_PROMPT}\n\n"
            "When you're done, open a pull request from this branch.")


WORKFLOW = """# Added by afk (https://github.com/manavpurswani/afk).
# Runs an AI agent on an afk/ branch while your computer is off, then opens a pull request.
# Started only by `afk away --runner actions` (workflow_dispatch). It bills your API key, not a subscription.
name: afk
on:
  workflow_dispatch:
    inputs:
      agent:
        description: "claude or codex"
        required: true
        default: "claude"
permissions:
  contents: write
  pull-requests: write
concurrency:
  group: afk-${{ github.ref }}
jobs:
  continue:
    if: startsWith(github.ref_name, 'afk/')
    runs-on: ubuntu-latest
    timeout-minutes: 300
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: 22
      - name: Write the env file from repository secrets
        env:
          AFK_ENV_FILE: ${{ secrets.AFK_ENV_FILE }}
        run: |
          if [ -n "$AFK_ENV_FILE" ]; then printf '%s\\n' "$AFK_ENV_FILE" > .env; fi
      - name: Continue with Claude Code
        if: inputs.agent == 'claude'
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
        run: |
          npx -y @anthropic-ai/claude-code -p "$AFK_PROMPT" --permission-mode acceptEdits \\
            --allowedTools "Bash(git:*),Bash(npm:*),Bash(npx:*),Bash(pnpm:*),Bash(yarn:*),Bash(python3:*),Bash(pytest:*),Read,Edit,Write,Glob,Grep"
      - name: Continue with Codex
        if: inputs.agent == 'codex'
        env:
          OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
        run: npx -y @openai/codex exec --sandbox workspace-write "$AFK_PROMPT"
      - name: Commit, push and open a pull request
        env:
          GH_TOKEN: ${{ github.token }}
        run: |
          rm -f .env
          git config user.name "afk"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git add -A
          git diff --cached --quiet || git commit -m "afk: work done while away"
          git push origin "HEAD:${{ github.ref_name }}"
          gh pr view --json url >/dev/null 2>&1 || gh pr create --draft --fill --title "afk: ${{ github.ref_name }}" --body "Work an agent did on GitHub Actions while you were away. Read AFK_HANDOFF.md first."
    env:
      AFK_PROMPT: "__PROMPT__"
"""


def workflow_text() -> str:
    return WORKFLOW.replace("__PROMPT__", CONTINUE_PROMPT.replace('"', "'"))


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

"""Snapshots of the working tree that never touch it.

A snapshot is a commit built in a temporary index: the files on disk, the
current branch and the real index all stay exactly as they were. That's what
lets afk save a checkpoint after every turn, or pack the work for another
machine, without getting in the way.
"""

import os
import re
import shutil
import subprocess
import tempfile
import time

from . import redact, state


class GitError(RuntimeError):
    pass


def git(args, cwd, env=None, input_text=None, check=True) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, env=env, input=input_text,
                          capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise GitError((proc.stderr or proc.stdout).strip() or f"git {' '.join(args)} failed")
    return proc.stdout.strip()


def repo_root(cwd) -> str:
    try:
        return git(["rev-parse", "--show-toplevel"], cwd)
    except (GitError, OSError):
        return ""


def head(cwd) -> str:
    return git(["rev-parse", "--verify", "-q", "HEAD"], cwd, check=False)


def current_branch(cwd) -> str:
    return git(["symbolic-ref", "--short", "-q", "HEAD"], cwd, check=False) or "detached"


# Untracked files that are almost always secrets. Checkpoints leave them out, so
# a stray key never gets copied into .git just because a turn ended.
SECRET_FILE = re.compile(
    r"(^|/)(\.env(\.(?!example$|sample$|template$)[^/]+)?|\.npmrc|\.pypirc|\.netrc|credentials\.json"
    r"|service[-_]?account[^/]*\.json|id_(rsa|dsa|ecdsa|ed25519)(\.pub)?|[^/]+\.(pem|key|p12|pfx|keystore|jks))$",
    re.I,
)


def untracked_secret_files(repo) -> list:
    out = git(["ls-files", "--others", "--exclude-standard", "-z"], repo, check=False)
    return [p for p in out.split("\0") if p and SECRET_FILE.search(p)]


def snapshot(repo, message, extra_files=None, skip_secret_files=False) -> dict:
    """Commit the working tree (tracked and untracked, honouring .gitignore) without changing it.

    extra_files: {path_in_repo: text} added only to the snapshot.
    Returns {"commit", "tree", "parent", "changed"}; "changed" is False when
    the snapshot is identical to HEAD.
    """
    parent = head(repo)
    real_index = git(["rev-parse", "--git-path", "index"], repo)
    if not os.path.isabs(real_index):
        real_index = os.path.join(repo, real_index)
    tmpdir = tempfile.mkdtemp(prefix="afk-index-")
    try:
        index = os.path.join(tmpdir, "index")
        if os.path.exists(real_index):
            shutil.copyfile(real_index, index)
        env = dict(os.environ, GIT_INDEX_FILE=index)
        skip = untracked_secret_files(repo) if skip_secret_files else []
        git(["add", "-A", "--", ".", *(f":(exclude,literal){p}" for p in skip)], repo, env=env)
        for path, text in (extra_files or {}).items():
            blob = git(["hash-object", "-w", "--stdin"], repo, input_text=text)
            git(["update-index", "--add", "--cacheinfo", f"100644,{blob},{path}"], repo, env=env)
        tree = git(["write-tree"], repo, env=env)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    head_tree = git(["rev-parse", "HEAD^{tree}"], repo, check=False) if parent else ""
    args = ["commit-tree", tree, "-m", message]
    if parent:
        args[2:2] = ["-p", parent]
    commit = git(args, repo, env=_identity_env(repo))
    return {"commit": commit, "tree": tree, "parent": parent, "changed": tree != head_tree}


def _identity_env(repo) -> dict:
    """commit-tree needs a name and email. Use the repo's own; fall back to a neutral one for snapshots."""
    env = dict(os.environ)
    if not git(["config", "user.email"], repo, check=False):
        env.setdefault("GIT_AUTHOR_NAME", "afk")
        env.setdefault("GIT_AUTHOR_EMAIL", "afk@localhost")
        env.setdefault("GIT_COMMITTER_NAME", "afk")
        env.setdefault("GIT_COMMITTER_EMAIL", "afk@localhost")
    return env


# ---------------------------------------------------------------- checkpoints

CHECKPOINT_REF = "refs/afk/checkpoint"
PREVIOUS_REF = "refs/afk/checkpoint-previous"


def checkpoint(cwd) -> dict:
    """Save the working tree under refs/afk/. Local only: these refs are never pushed."""
    repo = repo_root(cwd)
    if not repo:
        return {"ok": False, "why": "not a git repo"}
    snap = snapshot(repo, f"afk checkpoint {time.strftime('%Y-%m-%d %H:%M:%S')} on {current_branch(repo)}",
                    skip_secret_files=True)
    if not snap["changed"]:
        return {"ok": True, "skipped": "no changes since the last commit"}
    last = git(["rev-parse", "--verify", "-q", CHECKPOINT_REF], repo, check=False)
    if last:
        if git(["rev-parse", f"{last}^{{tree}}"], repo, check=False) == snap["tree"]:
            return {"ok": True, "skipped": "same as the last checkpoint"}
        git(["update-ref", PREVIOUS_REF, last], repo)
    git(["update-ref", CHECKPOINT_REF, snap["commit"]], repo)
    return {"ok": True, "commit": snap["commit"]}


def checkpoints(cwd) -> list:
    repo = repo_root(cwd)
    out = []
    for ref in (CHECKPOINT_REF, PREVIOUS_REF):
        sha = git(["rev-parse", "--verify", "-q", ref], repo, check=False) if repo else ""
        if sha:
            out.append({"ref": ref, "commit": sha,
                        "when": git(["log", "-1", "--format=%ci", sha], repo, check=False),
                        "files": git(["diff", "--stat", "HEAD", sha], repo, check=False).splitlines()[-1:]})
    return out


# ---------------------------------------------------------------- away branch

def scan_snapshot(repo, base, commit) -> list:
    """Look for secrets in what the snapshot adds compared to base. Returns 'path:line kind' strings."""
    hits = []
    names = git(["diff", "--name-only", "--diff-filter=AM", base or _empty_tree(repo), commit], repo, check=False)
    for path in names.splitlines():
        if re.search(r"(^|/)\.env(\.|$)", path) and not path.endswith((".example", ".sample", ".template")):
            hits.append(f"{path}: an env file would be pushed")
            continue
        try:
            text = git(["show", f"{commit}:{path}"], repo, check=False)
        except UnicodeDecodeError:
            continue
        if "\0" in text[:4000]:
            continue
        diff = git(["diff", "-U0", base or _empty_tree(repo), commit, "--", path], repo, check=False)
        for line in diff.splitlines():
            if line.startswith("+") and not line.startswith("+++") and redact.looks_secret(line[1:]):
                hits.append(f"{path}: a line that looks like a secret")
                break
    return hits


def _empty_tree(repo) -> str:
    return git(["hash-object", "-t", "tree", "--stdin"], repo, input_text="")


def make_away_branch(cwd, handoff_text, name=None) -> dict:
    repo = repo_root(cwd)
    if not repo:
        return {"ok": False, "why": "This folder isn't a git repository, so there's nothing to hand off."}
    if not head(repo):
        return {"ok": False, "why": "The repository has no commits yet. Commit once, then try again."}
    branch = name or f"afk/{time.strftime('%Y%m%d-%H%M')}"
    snap = snapshot(repo, f"afk: work in progress from {current_branch(repo)}, handed off",
                    extra_files={"AFK_HANDOFF.md": handoff_text})
    hits = scan_snapshot(repo, snap["parent"], snap["commit"])
    if hits:
        return {"ok": False, "why": "Stopped before pushing: possible secrets in the work.", "hits": hits}
    git(["update-ref", f"refs/heads/{branch}", snap["commit"]], repo)
    return {"ok": True, "branch": branch, "commit": snap["commit"], "from": current_branch(repo), "repo": repo}


def remote_url(repo) -> str:
    url = git(["remote", "get-url", "origin"], repo, check=False)
    return re.sub(r"//[^/@]+@", "//", url)  # never echo credentials


def push_branch(repo, branch) -> dict:
    if not git(["remote"], repo, check=False):
        return {"ok": False, "why": "This repository has no remote, so the work can't leave this computer."}
    try:
        git(["push", "origin", f"refs/heads/{branch}:refs/heads/{branch}"], repo)
    except GitError as e:
        return {"ok": False, "why": f"Push failed: {redact.mask(str(e))}"}
    return {"ok": True, "remote": remote_url(repo)}


def worktree_for(repo, branch) -> str:
    path = tempfile.mkdtemp(prefix="afk-worktree-")
    os.rmdir(path)
    git(["worktree", "add", path, branch], repo)
    return path


def remove_worktree(repo, path) -> None:
    git(["worktree", "remove", "--force", path], repo, check=False)


def afk_branches(cwd) -> list:
    repo = repo_root(cwd)
    if not repo:
        return []
    git(["fetch", "-q", "origin"], repo, check=False)
    out = git(["for-each-ref", "--format=%(refname:short) %(committerdate:iso)", "refs/heads/afk/", "refs/remotes/origin/afk/"],
              repo, check=False)
    return [line for line in out.splitlines() if line.strip()]


def log_state(cwd) -> None:
    state.log(f"repo {repo_root(cwd)} on {current_branch(cwd)}")

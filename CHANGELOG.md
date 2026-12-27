# Changelog

## 0.2.1 (2026-12-27)

- Windows: the hooks find Python as `python3`, `python` or the `py` launcher,
  which is all a default python.org install puts on PATH. Claude Code runs
  plugin hooks with Git Bash; `afk doctor` now says when it's missing, and a
  permission hook that can't run no longer blocks the request.
- Phone approvals: the PowerShell and cmd forms of recursive deletes,
  elevation, disk writes and execution-policy changes are held for you, like
  their Unix forms.
- `--hours` must be between 0.1 and 24, and times past today say the day
  ("until tomorrow 02:01"). Before, `--hours 500` said "until 02:01".
- `afk help` works.
- CI runs the hook commands exactly as written through sh, Git Bash and
  PowerShell 5.1 and 7.
- afk keeps the `.codex-plugin/plugin.json` layout on purpose: with the newer
  root `plugin.json`, Codex 0.146 to 0.174 load none of its hooks.

## 0.2.0 (2026-12-26)

**Codex**
- The Codex plugin now brings its own hooks, the same five as Claude Code.
  Trust them once in `/hooks` (CLI) or Settings > Hooks (app). If you set up
  hooks by hand with `afk setup codex`, the plugin steps aside for them;
  `afk setup codex --remove --write` takes the old copy out.
- `afk away --runner codex-cloud` starts the Codex Cloud task itself with
  `codex exec --cloud` (Codex CLI 0.175 or newer). Older versions still get a
  prompt to paste.

**Claude Code**
- `afk detach` uses Claude Code's own background sessions (`claude --bg`)
  when your version has them, and tells you `claude attach <id>` to look in.

**Safety**
- Battery floor: below 20% on battery (change it with
  `afk settings battery_floor N`, 0 turns it off), afk lets the computer
  sleep and won't start a new hold.
- Mac lid mode switches lid sleep back on when you unplug or the battery gets
  low, as well as when the timer ends.
- Requests to delete files recursively, use sudo, force-push, rewrite git
  history, pipe a download into a shell, drop database data, publish a package,
  or change `.env`, SSH keys, CI workflows or the agent's own settings are
  never approved from the phone. afk denies them and leaves them for you.
- `AFK_DRY_RUN=1` in front of any command shows what it would change and
  changes nothing.

**Coming back**
- `afk back` says how long you were away, lists the commits made since, what
  was left uncommitted, and what your phone allowed or denied. It also cancels
  a detach that's still waiting for the editor to close.

**Fixes**
- Phone approvals wait on one connection instead of asking ntfy every 3
  seconds, which ran into ntfy.sh's rate limit after about 7 minutes.
- Linux: works on systems without `ps`, and says so when `systemd-inhibit` is
  installed but can't keep the computer awake (no systemd-logind, as in many
  containers and WSL), instead of claiming to.
- The check for risky phone requests stays fast on very long commands, and
  reads a patch's contents as file text.
- The GitHub Actions hand-off workflow uses current actions that run on
  Node 24. If you installed it, run `afk actions install` again and commit it.
- `afk doctor` now shows what works on this computer and what to do next.

## 0.1.1 (2026-12-16)

- GitHub Actions template: the agent runs in a job that can only read the
  repository, and a separate job commits its patch and opens the pull request.
- Mac lid mode: `sudo afk lid mac-force` no longer leaves afk's state owned by
  root.
- Masking runs in linear time and covers more key formats.
- Checkpoints leave out untracked files that look like secrets.

## 0.1.0 (2026-12-16)

- First release: keep-awake while the agent works, stay and lock, closed-lid
  mode, phone approvals through ntfy, detach from the editor, hand-off to
  Claude Code cloud, Codex cloud or GitHub Actions, local checkpoints, and
  `afk back` to undo it all.

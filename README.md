# afk

**Step away. Your coding agent keeps working.**

A plugin for **Claude Code** and **Codex**. Your session survives the
computer falling asleep, a closed lid, a closed editor and a shut-down laptop.
Permission requests wait on your phone, and `afk back` undoes every change
when you return.

Claude Code:

```
/plugin marketplace add manavpurswani/afk
/plugin install afk@afk
```

Codex:

```bash
codex plugin marketplace add manavpurswani/afk
```

Then install **afk** from the plugin directory in Codex. More options are
[below](#install).

## Why

An agent working on a long task stops the moment its computer does. That
happens all the time:

- the computer goes to sleep halfway through a task;
- you lock it and close the lid for privacy before a break;
- you close VS Code, and the session inside it ends with the window;
- you shut down to catch a train.

Each case needs a different fix. afk picks the right one, applies it, and
puts everything back when you return.

## What it does

Run `/afk` (Claude Code) or `$afk` (Codex) before you leave, or just say
"I'm stepping away for an hour". It asks how long you'll be gone and whether
the computer stays on, then:

| You're... | afk |
|---|---|
| leaving it on | keeps it awake, and can lock the screen for privacy |
| closing the lid | keeps it working with the lid closed: plugged-in Windows and Linux, or a Mac with an external screen. A Mac without one needs your password, and the setting switches back on its own. On battery it refuses and suggests a handoff, because a closed laptop working in a bag can overheat |
| closing the editor | moves the session out of the editor into a background terminal (tmux or screen, a Terminal window on a Mac, or a separate window on Windows) as soon as the editor's session ends, and tells it to carry on |
| shutting down | saves the work to an `afk/…` branch without touching your files, checks it for secrets, pushes it, and continues on Claude Code's cloud, Codex's cloud, or GitHub Actions |
| back | `afk back` lets the computer sleep again, restores your settings, and tells you where the work is: the branch, the pull request, the cloud session or the background terminal |

And on its own, without being asked:

- **No more sleeping mid-task.** While the agent works on a prompt, the
  computer stays awake. When it finishes, normal sleep comes back.
- **Checkpoints.** After every turn, afk saves a snapshot of your work under
  `refs/afk/`. It's local, never pushed, and leaves your files, index and
  branch alone. If the battery dies, `afk checkpoint` shows what was saved.

### Permission requests on your phone

An agent that stops to ask permission with nobody there just waits. afk
sets that up before you go, in this order:

1. **Your agent's own app, if it can.** Claude Code's Remote Control sends
   permission requests to the Claude app (paid Claude plans). Codex sessions
   in the ChatGPT desktop app can be approved from the ChatGPT app.
2. **ntfy for everything else**, including Codex in VS Code or a terminal. You
   get a notification with **Allow** and **Deny** buttons in the free
   [ntfy](https://ntfy.sh) app, with no account. Requests nobody answers are
   denied after 9 minutes, and the agent carries on with other work.
   Tokens and passwords are masked before anything leaves your computer.
3. **No phone:** anything that needs permission waits until you're back.

### Secrets

Cloud runners can't see your local `.env`. `afk env` lists the variable names
a runner needs (never the values) and flags keys that look like live
production keys, so you can use test keys for unattended runs. For GitHub
Actions, one command stores the whole file as a repository secret without afk
ever reading it out: `gh secret set AFK_ENV_FILE < .env`.

The workflow keeps the agent away from anything that can push. The agent runs
in a job that can only read the repository; its work leaves that job as a
patch, and a second job with no agent in it commits the patch and opens the
pull request. Actions are pinned to commits and the agent CLIs to versions.
The agent does still see your API key and `AFK_ENV_FILE`, so use test keys.

The handoff also refuses to push if the work contains anything that looks
like a secret, or an env file that isn't gitignored.

## Install

The same skill folder works in both agents.

### Claude Code

```
/plugin marketplace add manavpurswani/afk
/plugin install afk@afk
```

The plugin includes the hooks that keep the computer awake, save checkpoints
and ask your phone. Restart Claude Code after installing.

### Codex

Add this repo as a marketplace and install **afk** from the plugin directory:

```bash
codex plugin marketplace add manavpurswani/afk
```

or install just the skill by asking Codex:

```
$skill-installer install https://github.com/manavpurswani/afk/tree/main/skills/afk
```

Codex needs one more step for the automatic parts (keep-awake, checkpoints,
phone approvals, detach). The first time you run `$afk`, it offers to add its
hooks to `~/.codex/hooks.json`, shows you the change, and keeps a backup.

## Use

| | Claude Code | Codex |
|---|---|---|
| Before you leave | `/afk` | `$afk` |
| When you're back | `/afk back` | `$afk back` |

Or just say what you're doing: "taking a 20-minute break, lock the screen",
"closing VS Code and my laptop for an hour, it's plugged in", "shutting down
for the night, hand this off".

The script also works on its own: `python3 skills/afk/scripts/afk.py --help`.

## Requirements

- Claude Code or Codex
- Python 3.9 or newer (standard library only)
- macOS, Windows or Linux. On Linux, keep-awake needs `systemd-inhibit`, and
  detach needs `tmux` or `screen`.
- For handoffs: a git repository with a GitHub remote. Claude Code's cloud
  needs a paid Claude plan; GitHub Actions needs an API key, billed
  separately from any subscription.
- For phone approvals without the agent's own app: the free ntfy app.

## What it changes, and how it's undone

| Change | Undone by |
|---|---|
| Keep-awake holds | `afk back`, the end of the agent's turn, or their timer |
| Windows lid setting | `afk back`, or the timer |
| Mac forced lid-close sleep (only if you run the `sudo` command) | its own timer, or `sudo … afk.py lid mac-restore` |
| `refs/afk/checkpoint` refs | local only; delete with `git update-ref -d refs/afk/checkpoint`. Untracked files that look like secrets (`.env`, `*.pem`, `id_*` keys, `credentials.json` and similar) are left out |
| `afk/…` branches | yours to merge or delete |
| `~/.afk/` | afk's state and log; safe to delete |

`afk settings auto_awake off` and `afk settings checkpoints off` turn off the
automatic parts.

## Privacy

afk has no server and collects nothing. It talks to the network only when
you ask it to: to push an `afk/` branch, to start a cloud or GitHub Actions
run, or to send your own phone a notification through ntfy (or your own ntfy
server). The ntfy topic name is random and works like a password.

ntfy messages aren't end-to-end encrypted, and ntfy.sh keeps them for up to
12 hours. A notification holds the project folder's name, the action the
agent wants to take, and the end of its last message, with tokens, passwords
and keys masked first. If that's too much to hand to a public server, run
your own: `afk remote setup --server https://ntfy.example.com`.

## What's in this repo

```
skills/afk/SKILL.md            the instructions the agent follows
skills/afk/scripts/afk.py      the afk command (standard library only)
skills/afk/scripts/afk_core/   keep-awake, lid, phone, detach, handoff, checkpoints
skills/afk/agents/openai.yaml  how the skill shows in Codex
hooks/claude-hooks.json        Claude Code hooks (Codex hooks are added by afk setup codex)
.claude-plugin/                Claude Code plugin and marketplace manifests
.codex-plugin/                 Codex plugin manifest
.agents/plugins/               Codex marketplace manifest
tests/                         python3 -m unittest discover -s tests
```

## License

MIT

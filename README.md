# afk

**Step away. Your coding agent keeps working.**

A plugin for **Claude Code** and **Codex** on macOS, Windows and Linux. Tell
your agent you're leaving ("lunch, lid closed, back in an hour") and afk keeps
the session going: through sleep, a closed lid, a closed editor, or a computer
that's switched off. Permission requests can wait on your phone. When you're
back, `afk back` undoes every change and tells you what happened.

## Install

**Claude Code**

```
/plugin install afk --marketplace manavpurswani/afk
```

On Claude Code older than 2.1.275, add the marketplace first:
`/plugin marketplace add manavpurswani/afk`, then `/plugin install afk@afk`.
If Claude Code doesn't load it straight away, run `/reload-plugins` or restart.

**Codex (CLI or the ChatGPT desktop app)**

```bash
codex plugin marketplace add manavpurswani/afk
codex plugin add afk@afk
```

Or, after the first line, install **afk** from `/plugins` in the Codex CLI or
the Plugins tab in the ChatGPT desktop app. Then trust its hooks once: `/hooks` in the CLI, or
Settings > Hooks in the app. Codex skips a hook until you trust it, and asks
again after each plugin update.

**Codex in VS Code or another editor** (the IDE extension doesn't support
plugins). Install the skill by asking Codex:

```
$skill-installer install https://github.com/manavpurswani/afk/tree/main/skills/afk
```

The first time you run `$afk`, it offers to add its hooks to
`~/.codex/hooks.json`, shows you the change first, and keeps a backup.

**Check it worked:** ask your agent to run `afk doctor`. It lists what works
on your computer and whether the hooks have run yet.

## Use

Before you go, run `/afk` (Claude Code) or `$afk` (Codex), or just say what
you're doing. When you're back, `/afk back` or `$afk back`.

| You say | afk does |
|---|---|
| "Grabbing lunch, I'll close the lid. Plugged in." | Keeps it working with the lid shut. Windows and Linux: directly. A Mac with an external screen: directly. A Mac without one: it gives you one `sudo` command, and lid sleep switches back on by itself when the time is up, when you unplug, or when the battery gets low. |
| "Stepping away for 20 minutes, lock the screen." | Keeps the computer awake and locks the screen. |
| "I'm closing VS Code." | Moves the conversation out of the editor when it closes. Claude Code: into its own background service (`claude agents` shows it later). Codex: into a tmux or screen session, or a separate window on Windows. |
| "Shutting down to catch a train, hand this off." | Saves the work to a new `afk/…` branch without touching your files, checks it for secrets, pushes only that branch, and continues on Claude Code's cloud, Codex's cloud, or GitHub Actions. |
| "I'm back." | Lets the computer sleep again, restores every setting, and tells you: how long you were gone, the new commits, uncommitted files, what was asked on the phone, and where to pick up. |

Modes combine: "closing VS Code and the lid for an hour" does both.

### What happens without asking

Only two things, and both can be turned off:

- **The computer stays awake while the agent works on a prompt**, and sleeps
  normally once it finishes. On battery below 20% afk lets go, so an agent
  never runs a laptop flat. (`afk settings auto_awake off`,
  `afk settings battery_floor 30`)
- **A checkpoint after every turn**: a snapshot of your working tree under
  `refs/afk/`, local only, never pushed. Your files, index and branch are left
  alone, and files that look like secrets (`.env`, keys, `credentials.json`)
  are left out. `afk checkpoint` lists them. (`afk settings checkpoints off`)

## What your agent already does, and what afk adds

Both agents now have some of this built in. Use those parts; afk covers the rest.

| | Built in | afk adds |
|---|---|---|
| Sleep mid-task | The Claude Code CLI keeps a Mac awake while it's busy, but not yet Windows or Linux. The Claude and ChatGPT desktop apps have keep-awake settings of their own. | Keep-awake on all three systems from the CLI or any editor, a battery floor, and staying awake while a permission request waits. |
| Lid closed | Nothing. | Closed-lid mode on all three systems, with timers and an unplug check. |
| Phone | Claude Code's [Remote Control](https://code.claude.com/docs/en/remote-control) (paid Claude plans) and the ChatGPT app's [remote connections](https://learn.chatgpt.com/docs/remote-connections) for Codex in the ChatGPT desktop app let you approve from your phone. | Phone approvals for every other setup (API key, Codex CLI or VS Code, Linux) through the free ntfy app. |
| Editor closed | Claude Code's `/background` command. | Doing it for you when the editor closes, and the same for Codex. |
| Computer off | Cloud sessions, started by you. | Packing the work onto a branch, checking it for secrets, and starting the cloud run in one step. |
| Coming back | | One report and one undo. |

If you're in a Claude Code terminal and only closing the editor, typing
`/background` is all you need.

## Phone approvals

An agent that stops to ask permission with nobody there just waits. Before
you go, afk sets up the best option you have:

1. **Your agent's own app**, when it can (see the table above).
2. **ntfy** for everything else. `afk remote setup` once, install the free
   [ntfy](https://ntfy.sh) app and subscribe to the topic it prints. No account.
   Each request arrives with **Allow** and **Deny**. Nobody answers in
   9 minutes: it's denied and the agent carries on with other work.
3. **No phone**: anything that needs permission waits until you're back.

Some requests are **never approved from a phone**, because a tap on a lock
screen is too easy to get wrong: deleting files recursively, `sudo`,
force-pushing, piping a script from the internet into a shell, dropping
tables, publishing a package, and changing `.env` files, CI workflows or the
agent's own settings. They're denied, the agent is told to leave them for you,
and `afk back` lists them.

## Before you install: what it runs

Everything is in this repository and uses only Python's standard library.

**Hooks** (`hooks/claude-hooks.json`, `hooks/codex-hooks.json`). Each one runs
`skills/afk/scripts/afk.py hook <event>`, finishes quickly, prints nothing
(except its allow or deny answer to a permission request),
and never stops the agent if it fails (errors go to `~/.afk/afk.log`).

| Event | What afk does |
|---|---|
| Session start | Notes the session ID, folder and agent process, so detach can resume it. |
| Prompt sent | Starts a keep-awake hold (`caffeinate`, `systemd-inhibit`, or Windows' `SetThreadExecutionState`) with a 3-hour cap. |
| Turn finished | Ends the hold, saves a checkpoint, and if phone approvals are on, sends "finished". |
| Session end | Ends the hold. |
| Permission request | Does nothing unless you ran `afk remote on`. Then it asks your phone, as above. |

afk never loosens the agent's permissions, pushes to your main branch, prints
or sends a secret's value, changes a power setting without a timer that undoes
it, or uses `sudo` on its own (it prints the one Mac command that needs it, for
you to run).

What it changes, and how each change is undone:

| Change | Undone by |
|---|---|
| Keep-awake holds | `afk back`, the end of the turn, its timer, or a low battery |
| Windows lid setting | `afk back` or the timer |
| Mac lid-close sleep (only if you run the printed `sudo` command) | its own timer, unplugging, a low battery, or `sudo … afk.py lid mac-restore` |
| `refs/afk/` checkpoints | local only; `git update-ref -d refs/afk/checkpoint` |
| `afk/…` branches | yours to merge or delete |
| `~/.afk/` | afk's state and log; safe to delete |

To see what a command would change without changing anything, put
`AFK_DRY_RUN=1` in front of it.

## Privacy

afk has no server and collects nothing. It uses the network only when you ask:
to push an `afk/` branch, start a cloud or GitHub Actions run, or notify your
own phone through ntfy.

ntfy messages aren't end-to-end encrypted, and ntfy.sh keeps them for up to
12 hours. A notification holds the project folder's name, the action the agent
wants to take, and the end of its last message, with tokens, passwords and keys
masked first. The topic name is random and works like a password. If that's
still too much for a public server, run your own:
`afk remote setup --server https://ntfy.example.com`.

## Secrets and handoffs

Cloud runners can't see your local `.env`. `afk env` lists the variable names
a runner will need (never the values) and flags keys that look like live
production keys, so you can use test keys for unattended runs.

The handoff refuses to push if the work contains anything that looks like a
secret, or an env file that isn't gitignored.

GitHub Actions is opt-in, and it bills an API key, not your subscription. Its
workflow keeps the agent away from anything that can push: the agent runs in a
job that can only read the repository, its work leaves as a patch, and a
second job with no agent in it commits the patch and opens a draft pull
request. Actions are pinned to commits and the agent CLIs to versions. The
agent does see your API key and `AFK_ENV_FILE`, so use test keys.

## Notes by system

- **macOS:** a closed MacBook without an external screen sleeps unless it's
  forced not to, which needs your password. afk prints the one command and
  undoes it by itself. On battery it says no, because a closed laptop working
  in a bag can overheat.
- **Windows:** the hooks find Python as `python3`, `python` or the `py`
  launcher. Claude Code runs plugin hooks with Git Bash, so install Git for
  Windows if you haven't; without it afk's hooks don't run (`afk doctor` tells
  you), though nothing else breaks. Closed-lid mode changes your plan's "lid
  close" action while plugged in, and puts it back.
- **Linux:** keep-awake and closed-lid mode need `systemd-inhibit`, which in
  turn needs systemd-logind; containers and WSL without systemd don't have it. **Over
  SSH**, the agent ends when the connection drops unless it runs in tmux or
  screen: `afk detach` moves it there for you (or into Claude Code's
  background service). A server that never sleeps needs nothing else.

## Requirements

- Claude Code or Codex
- Python 3.9 or newer
- For handoffs: a git repository with a GitHub remote. Claude Code's cloud
  needs a paid Claude plan. Codex's cloud needs a ChatGPT plan, a Codex Cloud
  environment for the repository, and Codex CLI 0.175 or newer to start the
  task for you (older versions get a prompt to paste instead). GitHub Actions
  needs an API key.
- For phone approvals without your agent's own app: the free ntfy app.

## Troubleshooting

- **Something isn't working:** `afk doctor`.
- **Codex: nothing happens automatically.** Open `/hooks` and trust afk's
  hooks. If you once ran `afk setup codex --write` and now use the plugin,
  remove the old copy: `afk setup codex --remove --write`.
- **Mac still won't sleep with the lid closed:** `afk back` prints the command
  that restores it.
- **Commands:** `python3 skills/afk/scripts/afk.py --help`. Run it with no
  command to see what afk is doing right now.

## What's in this repo

```
skills/afk/SKILL.md            the instructions the agent follows
skills/afk/scripts/afk.py      the afk command
skills/afk/scripts/afk_core/   keep-awake, lid, phone, detach, handoff, checkpoints
skills/afk/agents/openai.yaml  how the skill shows in Codex
hooks/                         Claude Code and Codex hooks
.claude-plugin/                Claude Code plugin and marketplace manifests
.codex-plugin/                 Codex plugin manifest
.agents/plugins/               Codex marketplace manifest
tests/                         python3 -m unittest discover -s tests
```

afk keeps Codex's `.codex-plugin/plugin.json` layout instead of the newer root
`plugin.json`. With a root manifest, Codex 0.146 to 0.174 load none of afk's
hooks; the current layout works on every Codex version that supports plugins.

## License

MIT

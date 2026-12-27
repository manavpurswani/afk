---
name: afk
description: Keeps a coding-agent session working while the person is away from the keyboard. It keeps the computer awake while the agent works, keeps going with the lid closed or the editor closed, sends permission requests to their phone, and hands the work to the cloud or GitHub Actions when the computer will be off. "afk back" undoes every change and shows what happened. Works in Claude Code (/afk) and Codex ($afk). Use it when the person runs /afk or $afk, or says they're stepping away, taking a break, closing the laptop or the editor, leaving for the day, or that they're back. Only on their request; never start it on your own.
---

# afk: keep working while they're away

People walk away from running agents all the time: for lunch, for privacy,
to catch a train. The session dies when the computer sleeps, when the lid
closes, when the editor closes, or when the machine shuts down. This skill
picks the right fix for the situation, applies it, and undoes all of it when
they come back.

Everything runs through one script that sits next to this file:

```
python3 -I "<skill-dir>/scripts/afk.py" <command>
```

`<skill-dir>` is the folder this `SKILL.md` was loaded from (in Claude Code,
`${CLAUDE_SKILL_DIR}`). On Windows use `python` if `python3` isn't found. The
commands are shown below as `afk <command>`.

## What already happens on its own

With the plugin installed in Claude Code or Codex, afk's hooks already:

- keep the computer awake while the agent works on a prompt, and let it sleep
  normally after; and
- save a local checkpoint of the working tree after every turn, under
  `refs/afk/`, never pushed and never touching their files or branch.

On battery below 20% (`afk settings battery_floor`), afk stops holding the
computer awake, so an agent never drains a laptop to zero.

So the computer falling asleep in the middle of a task is handled without
anyone typing `/afk`. The skill is for when they're about to leave.

## Step 1: if they're back

If they say they're back ("back", "I'm back", `/afk back`), run `afk back`
and relay its report: how long they were away, what was undone, the new
commits and uncommitted files, what happened on the phone (including requests
afk held for them to run themselves), and the branch, pull request, cloud
session or background session to pick up. If the report
says the Mac's lid-close sleep is still off, give them the exact `sudo`
command it prints. Then stop.

## Step 2: understand the situation (one question)

Unless they've already said, ask once:

> How long will you be away, and will the computer stay on with the lid
> open, have its lid closed, or be shut down? Are you closing the editor?

Also run `afk doctor` (quick) so you know what this computer supports.

In Codex, if `afk doctor` says Codex's hooks haven't run yet: with the plugin
installed, they open `/hooks` in Codex (Settings > Hooks in the app) and trust
afk's hooks once; Codex skips hooks it hasn't been told to trust, and asks again
after a plugin update. With only the skill installed (no plugin), offer
`afk setup codex` (it prints the change) and apply it with
`afk setup codex --write` only after they agree. Explain that the hooks are
what keep the computer awake, save checkpoints and ask the phone.

## Step 3: agree what the agent may do alone

An agent that stops to ask permission with nobody there just waits. Before
they leave, settle it with them, in this order of preference:

1. **The agent's own phone app.**
   - Claude Code: they type `/remote-control` (you can't run slash commands
     yourself), then turn on push alerts with "Push when actions required"
     in `/config`. Permission requests then wait on their phone. This needs a
     paid Claude plan; it doesn't work with an API key.
   - Codex: only for sessions running in the ChatGPT desktop app. They pair
     the phone in Settings > Connections > "Control this Mac or PC".
2. **afk's phone approvals (ntfy)**, for everyone else, including Codex in
   VS Code or the terminal. First time: `afk remote setup`, help them install
   the ntfy app and subscribe to the topic it prints, then `afk remote test`
   and wait for their tap. Each time: `afk remote on`. Requests nobody
   answers are denied after 9 minutes, and the agent is told to carry on
   with other work. Some requests are never approved from a phone: deleting
   recursively, sudo, force-pushing, piping a script from the internet,
   dropping tables, and changing `.env`, CI or the agent's own settings. Those
   are denied and listed for them in `afk back`. Tell them so.
3. **No phone.** Anything that needs permission is left for later. Say so.

Never loosen permissions on your own. A relaunch with broader permissions
(for example `--permission-mode acceptEdits` in Claude Code, or
`--sandbox workspace-write` in Codex) happens only if they ask for it by
name.

## Step 4: pick the mode, apply it, and say how to undo it

| Situation | Do this |
|---|---|
| Computer stays on, lid open | `afk stay --hours <h>` (up to 24), plus `--lock` if they want the screen locked for privacy. |
| Closing the lid | `afk lid --hours <h>`. It decides per computer. Plugged-in Windows and Linux are handled directly. A plugged-in Mac with an external screen is handled directly. A Mac without one needs their admin password: give them the `sudo` command it prints, and say it switches back by itself after the time they chose. On battery it refuses by default; offer **away** instead. Only if they insist after hearing about the heat risk, rerun with `--allow-battery`. |
| Closing the editor | In a Claude Code terminal session, the simplest is for them to type `/background` (or `/bg`): Claude Code's own background service takes the conversation, and `claude agents` shows it later. Otherwise run `afk detach`. It waits for the editor's session to end, then reopens the same conversation in Claude Code's background service (`claude --bg`), or for Codex in a tmux or screen session (a separate window on Windows), with a prompt to carry on. Combine it with `stay` or `lid`: a background session pauses while the computer sleeps and stops if it shuts down. If it says it couldn't find the running agent, give them the command it prints to run themselves after closing the editor. |
| Computer will be off (shutdown, travel, low battery) | **away**, below. |

Modes combine: "closing VS Code and the lid for an hour, plugged in" is
`afk detach` + `afk lid --hours 1`.

## Step 5: away (the computer will be off)

The work moves to a branch and continues somewhere that stays on. It is a
new session that starts from written notes, not the same live conversation,
so write the notes properly.

1. **Write the handoff notes** to a temporary file outside the repo. It
   becomes `AFK_HANDOFF.md` on the branch. Include: the goal, what's done,
   the exact next steps, the files that matter, the commands that build and
   test the project, decisions already made, and anything the next agent must
   not do (for example "never push to main"). Never put a secret, token or
   password in it.
2. **Check secrets:** `afk env` lists the `.env` variable names (never
   values) and flags keys that look live. Cloud runners can't see local
   `.env` files. Tell them which names the runner needs, and where to add
   them:
   - Claude Code cloud: the cloud environment's environment variables.
   - Codex cloud: the environment's Environment variables or HTTP secrets.
   - GitHub Actions: `gh secret set AFK_ENV_FILE < .env`. gh reads the file;
     its values are never shown.

   If keys look live, recommend test keys for unattended runs.
3. **Pick the runner:**
   - Claude Code with a paid plan and a GitHub repo: `--runner claude-cloud`.
   - Codex: `--runner codex-cloud`. With Codex CLI 0.175 or newer, afk starts
     the Codex Cloud task itself (`codex exec --cloud`), so the repository
     needs a Codex Cloud environment and their ChatGPT login. Otherwise, or if
     that fails, afk prints a prompt for them to paste into Codex on the web,
     the ChatGPT app or the phone.
   - GitHub Actions (`--runner actions`, either agent): **opt-in only.** It
     bills an API key, separately from their subscription. Say that first.
     It needs `afk actions install`, and that workflow file committed and
     pushed to the default branch, which is their decision, plus the API key
     added with `gh secret set`.
4. **Run it:** `afk away --handoff <notes file> --runner <runner> [--agent codex]`.
   It snapshots the work onto a new `afk/<date>` branch without touching
   their files or current branch. It refuses to push if the work contains
   anything that looks like a secret or an env file, then pushes only that
   branch. Delete the notes file afterwards.
5. **Stop working locally** after the handoff, so two agents don't change the
   same work. Tell them how to bring it back: `afk back`, then
   `claude --teleport`, the pull request, or `git fetch` on the branch.

## Step 6: tell them, briefly

One short message:
- what's on, and until when;
- how they'll be asked for permission, if at all;
- what they need to do, if anything (a `sudo` command, an app to install);
- how to come back: `/afk back` in Claude Code, `$afk back` in Codex, or
  `afk back`.

## Rules

- Undo is always possible: every hold has a timer, and `afk back` restores
  every setting afk changed. Never leave a setting changed without saying how
  it comes back.
- Never push to the main or default branch, and never print a secret's value.
- Never force a Mac awake on battery unless they insist after the heat
  warning.
- Phone notifications show only what the agent wants to do. afk masks tokens
  and passwords before anything leaves the computer.
- Only run when asked. The hooks' automatic keep-awake and checkpoints are
  the only things afk does unasked; `afk settings auto_awake off` and
  `afk settings checkpoints off` turn them off.
- To show what a command would change without changing it, prefix it with
  `AFK_DRY_RUN=1`.

# agent-sessiond

A small user daemon that tracks your running Claude Code sessions and publishes
their state for status bars: who is working, who is waiting for you, who has
finished and you have not looked at yet, plus what each one is doing right now.

The daemon does the work; bars only render. It writes one JSON file, and thin
per-bar adapters turn it into chips, popups and click-to-focus. Today there is
an i3 adapter; Waybar/Hyprland is next.

```
Claude Code hooks ─┐
~/.claude/sessions ┼─► agent-sessiond ─► $XDG_RUNTIME_DIR/agent-sessiond/sessions.json ─► bar adapter
i3 focus watcher ──┘   (systemd user)                                     sessions.txt        (i3, waybar, …)
```

Python 3 standard library only, no dependencies.

## What it shows

Each session gets a stable icon (a Nerd Font glyph: owl, rocket, coffee, …) so
you can recognise it in the bar. The icon's colour is the state:

| colour | state |
| --- | --- |
| red, urgent | waiting for you (permission prompt, question) |
| yellow + spinner | working |
| cyan | finished, and you haven't looked at it yet |
| grey | idle |

Badges next to an icon: `+N` running subagents, `›N` running shell commands,
a pin for a TODO mark. Clicking an icon opens a list (rofi) above the bar with
title, state and age, project, current tool, subagents, mark and your last
prompt; Enter or a click focuses that session's terminal window.

Desktop notifications (any freedesktop daemon, e.g. dunst) fire when a session
starts waiting for you or finishes a turn that took a minute or more, unless
you are looking at it. Their "Focus" action jumps to the window.

## Install

Requirements: Linux with systemd user services, Python 3.10+, Claude Code, a
Nerd Font (for icons), `notify-send`. For the i3 adapter: i3, `jq`, rofi
(dmenu works as a fallback).

```sh
git clone <this repo> ~/workspace/agent-sessiond
cd ~/workspace/agent-sessiond
./install.sh                # systemd units, ~/.config/agent-sessiond.env, mark/unmark/icon commands
./install-claude-hooks.sh   # registers the hook in ~/.claude/settings.json (keeps a backup)
```

Running sessions pick the hooks up without a restart. Sessions that have not
fired a hook yet are still listed: the daemon also reads Claude Code's
per-process records in `~/.claude/sessions/`.

Then wire your bar. For i3 with an i3status JSON wrapper, see
`examples/i3/`: a holder block for i3status, the wrapper functions (chips and
click handling), and keybindings.

### Upgrading

After updating the checkout, restart the daemon first, then the i3 watcher:

```sh
systemctl --user restart agent-sessiond.service    # sessions.json gains new fields (e.g. launch_cwd)
systemctl --user restart agent-sessions-i3.service # the watcher, which also takes the backups
```

The bar and the keybindings run the adapter fresh each time and need no
restart. (`./install.sh` restarts both, in this order.)

Moved the checkout? Run `./install.sh` and `./install-claude-hooks.sh` again
from the new place. The hook from the old path is replaced. Until then it
does nothing, and Claude works as usual.

## Inside a Claude session

Run these with `!` at the Claude prompt, so they know which session they belong to:

```
! mark TODO: review the PR     # pin a note to this session (default text: TODO)
! unmark                       # clear it
! icon owl                     # choose this session's icon; `! icon` lists them
```

Marks and icons are kept in `~/.local/state/agent-sessiond/` and survive
restarts and `claude --resume`. A session renamed with `/rename TODO: …` counts
as marked too.

## i3 controls

| action | result |
| --- | --- |
| left-click an icon | session list, that session preselected |
| right-click an icon | focus that session's window |
| middle-click | jump to whoever needs you most |
| `$mod+c` / `$mod+z` | list / jump (from `examples/i3/i3-config.snippet`) |
| click the `↻ N` chip, or `$mod+Shift+z` | restore list (see "Backup and restore") |
| **Save sessions now** / **Restore sessions…** at the end of the list | back up now / restore list |

Window matching is exact when the terminal exports `WINDOWID` (alacritty,
kitty, xterm). For terminals that don't (gnome-terminal), the adapter matches
the window title, which Claude Code sets to the session title.

## Backup and restore

The i3 focus watcher (`agent-sessions-i3 watch`) keeps rolling backups of
which sessions are open and which workspace each one's window is on, so a
reboot, a kernel panic or an X crash doesn't cost you the layout of your
sessions.

**What is saved.** Per session: its id, the folder it was started in
(`launch_cwd`), title, icon, workspace and monitor. Not the exact layout
(splits, sizes) and not other windows: a restored session lands on its old
workspace and you arrange it from there.

**When.** The watcher looks every 10 seconds. It writes a backup when the set
of sessions, their folders or their workspaces has changed and the change has
held for 30 seconds, at most once a minute. Title changes don't count, an
empty list is never saved, nothing is written while the system is shutting
down, and when nothing changes nothing is written. **Save sessions now** in
the `$mod+c` list (or `agent-sessions-i3 save`) writes one right away, marked
"manual".

**Where.** `~/.local/state/agent-sessiond/backups/`, one JSON file each
(`YYYYmmdd-HHMMSS.json`, `-manual` for manual saves), written atomically.
The newest 10 are kept (`AGENT_SESSIONS_BACKUPS`), manual and automatic
alike. One exception: backups from before the last restart are not deleted
while the `↻` chip shows, so the backups written after you log in can't push
them out. Once you restore or dismiss, they rotate like the rest.

**Restoring.** After a restart the bar shows `↻ N`: N sessions of the newest
backup from before the restart are not running. Click it (or pick **Restore
sessions…** in the `$mod+c` list, or press `$mod+Shift+z`) for the list of
backups: time, number of sessions, "manual" / "before restart", and their
titles. The newest backup from before the restart is preselected; if it was
taken while a shutdown was already closing sessions, its count is low and you
pick an older one. Enter opens a terminal for every session in it that is not
already running, in the folder the session started in, running
`claude --resume <id>`, and moves each window to its old workspace (and that
workspace back to its old monitor) without switching your view. **Dismiss**
hides the chip until the next restart.

Restore needs agent-sessiond running: without its session list it cannot
tell which sessions are already open, so it says so and stops rather than
start a second claude on a live conversation. While the daemon is stopped,
the bar shows `off`.

Restore runs plain `claude --resume <id>`: flags the session was started with
(`--model`, `--permission-mode`, …) are not repeated. The terminal command is
`AGENT_SESSIONS_RESTORE_CMD` (default: alacritty). Restore finds the new
window by its X11 instance `agent-{short}`, so keep that if you change the
command; with another terminal the sessions still start, just not on their
old workspaces.

## Data contract

`$XDG_RUNTIME_DIR/agent-sessiond/sessions.json`, replaced atomically.
Without `XDG_RUNTIME_DIR` it's `/tmp/agent-sessiond-<uid>/agent-sessiond/`,
and `/tmp/agent-sessiond-<uid>` must be yours with mode 0700, or nothing runs.

```jsonc
{
  "version": 1,
  "updated_ms": 1793637237338,
  "counts": {"waiting": 0, "idle": 5, "working": 1, "unseen": 1, "marked": 1},
  "sessions": [                       // most urgent first
    {
      "id": "4277ad37-…",             // Claude session id
      "state": "working",             // waiting | working | idle
      "state_since_ms": 1793636000000,
      "unseen": false,                // finished while you weren't looking
      "focused": false,               // its window has focus (needs the focus watcher)
      "title": "Fix flaky login test",  // /rename name, else Claude's AI title, else project
      "project": "webapp",
      "cwd": "/home/me/src/webapp",
      "launch_cwd": "/home/me/src",   // folder the claude process started in (resume runs here); null if unknown
      "interactive": true,            // false: a headless run (claude -p, an SDK script); null: unknown yet
      "icon": {"name": "diamond", "glyph": "󰇈"},
      "mark": "TODO: review the PR",  // or null
      "activity": "Bash: make test",  // current tool call while working
      "message": "",                  // what it is waiting for
      "last_prompt": "…",
      "subagents": [{"id": "…", "type": "Explore", "activity": "Grep: foo", "started_ms": 0, "last_ms": 0}],
      "commands": 1,                  // running shell commands
      "started_ms": 1792755800337,
      "pid": 1997629,
      "window": {"terminal_pid": 19230, "x11_window_id": 41950088, "env": {"WINDOWID": "41950088"}}
    }
  ]
}
```

Headless runs (`interactive: false`) fire the same hooks, so they are listed,
but they get no notifications. The i3 adapter leaves them out of the bar,
the picker and the backups, and never reports one as focused. A missing
`interactive` (an older daemon) counts as true.

`sessions.txt` holds a one-line summary such as `❗1 ⚙2 ✳5`. Fields starting
with `_` are internal. New fields may be added; existing ones keep their meaning.

The daemon's only inputs are newline-delimited JSON events on
`$XDG_RUNTIME_DIR/agent-sessiond/events.sock`: forwarded hook payloads, plus
`{"event": "Focus", "session_id": …}` from a window-manager watcher and the
`Mark` / `Icon` events sent by the CLI.

## Configuration

`~/.config/agent-sessiond.env` (created by `install.sh`):

| variable | default | meaning |
| --- | --- | --- |
| `AGENT_SESSIOND_FOCUS_CMD` | i3 adapter | command for a notification's Focus action; `{id}` = session id |
| `AGENT_SESSIOND_NOTIFY_TURN_S` | `60` | announce finished turns at least this long |
| `AGENT_SESSIOND_NOTIFY` | `1` | `0` disables notifications |
| `AGENT_SESSIONS_RESTORE_CMD` | `alacritty --class Alacritty,agent-{short} --working-directory {cwd} -e {shell} -ic 'claude --resume {id}; exec {shell}'` | how a restored session is started; `{id}` session id, `{short}` its first 8 characters, `{cwd}` the folder it started in, `{shell}` `$SHELL` |
| `AGENT_SESSIONS_BACKUPS` | `10` | backups kept |

The i3 adapter runs from the bar, from keybindings and from a systemd unit, so
it reads its `AGENT_SESSIONS_*` settings from its environment, else from this
file: the two above plus `AGENT_SESSIONS_MAX_CHIPS` (default 12) and
`AGENT_SESSIONS_TITLE_LEN` (default 0, icons only). The popup's look lives in
`adapters/i3/agent-sessions.rasi`.

## Known limits

- After you approve a permission prompt the session stays "waiting" until that
  tool call finishes: Claude Code sends no hook event in between.
- With `notify-send` older than 0.7.10 (Ubuntu 22.04), notifications have no
  Focus action and don't replace each other.
- `~/.claude/sessions/` is Claude Code's internal format. If it changes,
  discovery stops but hook-based tracking keeps working.
- Title matching for terminals without `WINDOWID` picks the first window when
  two sessions share a title (for focus, and for the workspace a backup records).

## Layout

```
agent_sessiond.py            daemon, hook client and CLI (mark, unmark, icon, list)
adapters/i3/                 i3 adapter (bar chips, rofi list, focus, focus watcher, backup/restore) + rofi theme
systemd/                     user units (templates; install.sh fills in the checkout path)
config/                      env file template
examples/i3/                 i3, i3status and wrapper snippets
install.sh                   install units and commands
install-claude-hooks.sh      register the Claude Code hook
tests/                       unit tests, stdlib only: python3 -m unittest discover -s tests -v
DESIGN.md                    how it works and why, for whoever changes it next
```

## License

MIT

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
starts waiting for you or finishes a turn that took more than a minute, unless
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

Window matching is exact when the terminal exports `WINDOWID` (alacritty,
kitty, xterm). For terminals that don't (gnome-terminal), the adapter matches
the window title, which Claude Code sets to the session title.

## Data contract

`$XDG_RUNTIME_DIR/agent-sessiond/sessions.json`, replaced atomically:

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

The i3 adapter reads `AGENT_SESSIONS_MAX_CHIPS` (default 12) and
`AGENT_SESSIONS_TITLE_LEN` (default 0, icons only). The popup's look lives in
`adapters/i3/agent-sessions.rasi`.

## Known limits

- After you approve a permission prompt the session stays "waiting" until that
  tool call finishes: Claude Code sends no hook event in between.
- `~/.claude/sessions/` is Claude Code's internal format. If it changes,
  discovery stops but hook-based tracking keeps working.
- Title matching for terminals without `WINDOWID` picks the first window when
  two sessions share a title.

## Layout

```
agent_sessiond.py            daemon, hook client and CLI (mark, unmark, icon, list)
adapters/i3/                 i3 adapter (bar chips, rofi list, focus, focus watcher) + rofi theme
systemd/                     user units (templates; install.sh fills in the checkout path)
config/                      env file template
examples/i3/                 i3, i3status and wrapper snippets
install.sh                   install units and commands
install-claude-hooks.sh      register the Claude Code hook
```

## License

MIT

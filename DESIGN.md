# agent-sessiond design

How agent-sessiond works and why it is built this way. `README.md` is for
users: install, controls, settings and the `sessions.json` format. This file is
for whoever changes the code next, a person or a fresh Claude session with no
history. If you can't answer "what happens when ..." from this file, the README
and the tests, this file has a gap.

A change in behavior updates this file in the same commit.

## Why

I run many Claude Code sessions at once, often 20 across 10 i3 workspaces on
two monitors. I need to see from the bar which ones wait for me, which ones
work, and which ones finished while I was looking elsewhere. And after a
reboot or an X crash, I need them back on their workspaces without opening 20
terminals by hand.

## Goals

- The bar shows every session's state at a glance. One click focuses its
  window.
- A desktop notification when a session needs you, or finishes a turn longer
  than a minute, unless you are looking at it.
- Losing the desktop costs at most about a minute of session layout.
  Restoring is one click.
- Python 3 standard library only. No dependencies to install.

## Non-goals

- Driving sessions. agent-sessiond only watches: it never sends prompts or
  approves anything.
- The exact window layout (splits, sizes). The right workspace is enough.
- Picking single sessions out of a backup. A backup is restored as a whole,
  minus the sessions already running.
- Non-Claude windows, and tmux/screen sessions getting their tmux back.
- The flags a session was started with (`--model`, `--permission-mode`).
  Restore runs plain `claude --resume <id>`.
- Restoring at login on its own. Restore is always on demand.

## Anti-goals

These count as failures even if everything else works:

- The hook slows Claude down or makes it fail.
- The bar gets invalid JSON. `blocks` runs every second, and one bad output
  breaks the whole i3bar.
- The backups from before a crash are rotated out by the time you want them.
- Restore starts a second `claude` on a session that is already open.
- Restore moves your view from workspace to workspace.
- An existing `sessions.json` field changes its meaning.

## How it fits together

```
Claude Code hooks ─┐
~/.claude/sessions ┼─► agent-sessiond ─► sessions.json ─► bar adapter (i3)
i3 focus watcher ──┘   (one process)     sessions.txt
```

**Hook client** (`agent_sessiond.py hook`). Claude Code runs it before and
after every tool call and on every other hook event. It reads the payload,
finds the `claude` process among its ancestors, that process's terminal and
its window variables (`WINDOWID` and friends), and sends one JSON line to
`events.sock` with a 0.3 s timeout. If the daemon is down, the event is lost
and the hook still exits 0. Modules only the daemon needs are imported inside
the functions that use them, so the hook starts fast.

`install-claude-hooks.sh` registers it as `python3 -I -S '<checkout>/agent_sessiond.py'
hook || true`. Claude Code treats exit code 2 as blocking: no tool calls, no
prompts, no stop. And python exits 2 when the file is gone, as after moving the
checkout. Running the script again replaces our hook from any path and keeps
every other hook.

**Where the files live.** `$XDG_RUNTIME_DIR/agent-sessiond/` holds
`events.sock`, `sessions.json` and `sessions.txt` (`AGENT_SESSIOND_DIR`
overrides it). Without `XDG_RUNTIME_DIR`, everything falls back to
`/tmp/agent-sessiond-<uid>/`. Another local user could create that first,
then own `events.sock` and read every hook event. So it's created with mode
0700 and used only if it is a real directory, ours, with no group or other
permission bits. If not, the hook sends nothing, `mark`/`icon` say the
directory is not private, the daemon logs an error and exits 1, and the
adapter acts as if the daemon is not running.

**Daemon** (`agent_sessiond.py daemon`). One process, one thread, a selector
loop on the socket. It applies events as they arrive. Every 2 s, `tick()`
reads Claude's per-process records, drops sessions whose process died,
refreshes titles from the transcripts, counts running shell commands and
forgets subagents silent for 30 minutes. `publish()` writes `sessions.json`
and `sessions.txt` atomically, and only when the content changed. A bad
event, or a tick or publish that raises, is logged and the loop goes on.
Events whose `session_id` isn't a string are ignored, as one used to get
published and then stop the daemon from starting.

**Commands inside a session** (`mark`, `unmark`, `icon`). They send an event
tagged with the pid of the `claude` process they run under, and the daemon maps
the pid to the session.

**i3 adapter** (`adapters/i3/agent-sessions-i3`). It reads `sessions.json` and
never asks the daemon anything. It only checks that the daemon accepts a
connection on `events.sock` (`daemon_alive()`), as `sessions.json` stays in
`/run` after the daemon stops. Without that, `blocks` shows the "off" chip
rather than frozen states. Most commands are short-lived: `blocks` from
the bar every second, `pick`, `next`, `focus`, `save` and `restore` from clicks
and keybindings. One is long-lived: `watch`, run by
`agent-sessions-i3.service`. It follows i3 focus and tells the daemon which
session you are looking at (the only event the adapter sends), and a thread in
it takes the automatic backups. i3 sends no window event when focus moves to
an empty workspace, so the watcher also follows workspace focus and then reads
the focused window from the tree: none means you look at no session.

## Decisions

### The daemon does the work, bars only render

One JSON file is the whole interface. A new bar (Waybar/Hyprland is next)
needs only an adapter, and a broken adapter can't hurt the daemon.

### Two sources for sessions: hooks and Claude's records

Hooks carry the detail: permission prompts, tool calls, subagents, the
transcript path. But a session that hasn't fired a hook yet, for example one
started before the hook was installed, would be invisible. So the daemon also
reads `~/.claude/sessions/<pid>.json` every tick. A record whose process is
gone, or whose process start time doesn't match, is ignored.

The record's coarse status only wins when it is more than 1.5 s newer than the
last hook event, as hooks know more. One exception is Esc. Claude Code fires
no Stop hook on an interrupt, so the record's `idle` is the only sign. A
`working` session whose record says `idle`, with no main-session event in
`STATE_FOR_EVENT` since that record (`state_event_ms`), goes idle once the
record is 1.5 s old. Other events don't count: Esc stops the subagents too,
and their last events or a `SubagentStop` can land just after the record. A
record never ends a `waiting` this way: hooks know about prompts, and
records may lag.

The records are Claude Code's internal format. If it changes, discovery
stops, and hook tracking keeps working.

### States

A session is `waiting`, `working` or `idle`, plus an `unseen` flag.

- Hook events map to states in `STATE_FOR_EVENT`. A `Notification` of type
  `permission_prompt` or `elicitation_dialog` also means `waiting`. So does a
  subagent's `PermissionRequest`, as its prompt shows in the main session.
- Nothing says a subagent's prompt was answered. So `waiting_on` lists
  whose prompts are open: subagent ids, and `null` for the main session's
  own. A subagent's next `PreToolUse` or `PostToolUse`, or its
  `SubagentStop`, takes it off the list. When the list is empty, the session
  goes back to the state it had before the wait (`state_before_wait`). A
  background agent that asks after the turn ended goes back to `idle`, and
  that is not a finished turn: no `unseen`, no notification.
- A main-session event in `STATE_FOR_EVENT`, other than `PermissionRequest`,
  means the main session moved on: the wait ends, whoever asked. A
  `Notification` never ends or takes over a wait. It comes without
  `agent_id`, so while the session already waits it is most likely about
  that same prompt. A `Notification` that starts a wait counts as the main
  session's.
- Known limit: one subagent with two prompts open at once leaves the wait on
  its first tool event.
- `unseen` means the session finished a turn while you weren't looking at it.
  Focusing it or sending a new prompt clears it.
- Notifications fire on the transition, never while you look at that session.
  A finished turn only notifies when it took `AGENT_SESSIOND_NOTIFY_TURN_S`
  (60 s) or more.

After you approve a permission prompt, the session stays `waiting` until the
tool call finishes, as Claude Code sends no hook event in between.

Notifications go through `notify-send -p`, so the next one for a session
replaces the last (`-r`) and has a Focus action (`-A`). `notify-send` before
libnotify 0.7.10 (Ubuntu 22.04) has none of these options and exits. After the
first such failure the daemon sends plain notifications. They are closed with
`busctl`, as it comes with systemd and `gdbus` may be missing.

### One claude process, one live session

`/clear` and `/resume` give the same process a new session id. So when a
session shows up on a pid, any other session on that pid is dropped
(`claim_pid`).

### What survives a restart

- Daemon restart: the daemon reloads its sessions from the `_persist` field
  of its own `sessions.json`, keeping the ones whose process is still alive.
  That includes the last hook event and its time, so a record older than
  it can't flip `waiting` to `working`.
- `claude --resume`: marks and icons live in `$STATE_DIR` keyed by session id,
  and resume keeps the id. They are forgotten 30 days after the session was
  last seen. A live session's "last seen" is saved once a day, so a session
  open for a month keeps them across a reboot.
- A new session's icon is derived from its id, skipping icons other live
  sessions use, and stored with the marks.

### Headless runs

`claude -p` and SDK scripts fire the same hooks as a terminal session. They
got chips and notifications, and the watcher backed them up with no
workspace, so a restore reopened finished one-shot jobs.

Claude's per-process record tells them apart, but not by `kind`. On
2026-12-20, `claude -p` wrote a record with `"kind": "interactive"`, like a
terminal session, and `"entrypoint": "sdk-cli"` instead of `"cli"`. It is
deleted when the process exits. So the daemon publishes `interactive`
(`record_interactive()`): false when the record's entrypoint starts with
`sdk`, or it has a kind other than `interactive`. A record with neither
field gives null (unknown), and so does no record yet. Other records give
true. The daemon sends no notifications for headless sessions. The adapter
leaves them out of the chips, the picker, `next` and the backups, and so out
of the `↻` count. The watcher never reports one as focused: a `claude -p`
run from a session's Bash tool inherits that session's `WINDOWID`. A
missing field, from an older daemon, counts as interactive.

### `launch_cwd`, not `cwd`

`claude --resume <id>` only works from the folder the session was started in.
Claude stores the conversation under that folder's path and refuses from
anywhere else. The daemon's `cwd` follows Claude's `cd`s. On 2026-12-15, 10 of
my 20 sessions had drifted.

So the daemon publishes `launch_cwd`. It is the `cwd` of Claude's per-process
record, or, until a record is found, the `cwd` of the first hook event (that
is before any `cd`). It also keeps backups quiet: it doesn't change while a
session works, so a busy session doesn't cause a backup on every `cd`.

### Backups live in the i3 adapter

Three options were on the table:

- **A. All in the i3 adapter (chosen).** The watcher already runs whenever i3
  does. Everything that knows about workspaces, i3 and the terminal is already
  in that file. The daemon only gained `launch_cwd`.
- B. The daemon owns backups, and the adapter reports each window's workspace
  as a new event. Backups would work for any window manager, but it needs a
  new event, a contract change, and two processes that must agree. Not worth
  it before a second adapter exists.
- C. Like A, but a systemd timer runs `save` every minute. One more unit for
  no gain.

So a future Waybar adapter has to bring its own backups, or move them into
the daemon then.

### Backup files

One JSON file per backup in `$STATE_DIR/backups/`, named
`YYYYmmdd-HHMMSS.json` (`-manual` for manual saves):

```jsonc
{
  "version": 1,
  "saved_ms": 1797000000000,
  "desktop": "ae980693-…:12345:4170000",  // desktop session id at save time
  "kind": "auto",                          // auto | manual
  "sessions": [                            // i3 tree order: output, workspace, window
    {
      "id": "4277ad37-…",
      "cwd": "/home/me/src",   // launch_cwd (cwd if unknown); restore starts here
      "title": "Fix flaky login test",     // title, project and icon are for the list only
      "project": "webapp",
      "icon": "owl",
      "workspace": "3",        // null if no window was found: restored on the current one
      "output": "eDP-1"        // the monitor of that workspace
    }
  ]
}
```

Files are written to a temp name, fsynced and renamed, so a crash leaves
either the old set or a complete new file. A file that doesn't parse is
ignored by the list, the chip and change detection, and counts as the oldest
when rotating.

A session's window is found the same way focus finds it: by X11 window id,
then by title for terminals without `WINDOWID`. Each window goes to one
session, and a window id match is never taken over by a title match.

### When the watcher writes a backup

`AutoBackup.sample()` runs every 10 s. The state that counts is the set of
`(id, launch_cwd, workspace)`. Titles, icons and order don't count. It writes
a backup when all of these hold:

1. There is at least one session.
2. The state differs from the newest readable backup.
3. The state has held for 30 s.
4. 60 s have passed since the last automatic backup.
5. `systemctl is-system-running` doesn't say `stopping`.

Rule 3 exists because a shutdown kills sessions over several seconds, and a
backup taken in the middle has half of them. If one slips through anyway, its
session count in the list is low, and you pick an older one. You choose the
backup: there are no rules that guess which one is right.

### Desktop session id

The chip and the list need to tell "before the restart" from "now". A desktop
session is one i3 process lifetime: `<boot_id>:<i3 pid>:<i3 start time>`. A
reboot, an X crash or a re-login gives a new id. An in-place i3 restart
(`$mod+Shift+r`) keeps the pid, so it keeps the id. A backup is "from before
the restart" when its `desktop` differs from the current one.

### Rotation

`rotate()` and `prune()`, after every backup written:

- Keep the newest `AGENT_SESSIONS_BACKUPS` (10), manual and automatic alike.
- Newest by `saved_ms`, not by file name. File names are local time, so after
  a timezone change or a clock correction, a fresh backup sorted as the oldest
  and was deleted at once.
- The backup just written is never deleted.
- While the `↻` chip shows, the backups from the newest earlier desktop
  session are kept too, so backups taken after you log in can't push them
  out. Only that one desktop: protecting every earlier one added ten files per
  ignored boot. So there are at most 2 × `AGENT_SESSIONS_BACKUPS` files.

### Restore

You pick a backup, and restore starts every session in it that isn't running
(`restore_locked()`, then `launch_and_place()` and `placement_commands()`).

Not starting a session twice takes three guards:

- If `sessions.json` can't be read, or the daemon doesn't accept a
  connection, restore says "agent-sessiond is not running" and stops.
  Unknown is not "nothing running". It checks again after the list closes,
  as the list may have been open for a while. The file alone proves
  nothing: it outlives the daemon. It isn't deleted when the daemon exits,
  as the daemon reloads its state from it on restart.
- `restore.lock` (`flock`) keeps a second restore out while one runs.
- `launched.json` lists the ids started in the last 2 minutes, until the
  daemon sees their processes. Only ids whose terminal started go there, so a
  failed one can be retried right away.

Starting a session:

- A missing launch folder (a deleted worktree) is created empty. Claude finds
  the conversation by the folder's path, so an empty folder is enough.
- The terminal comes from `AGENT_SESSIONS_RESTORE_CMD`, detached, in the
  launch folder. The default runs `claude` inside an interactive `$SHELL`, as
  `claude` lives in `~/.local/bin`, which i3's PATH may not have, and you get a
  shell back when claude exits.
- The new window is recognized by its X11 instance `agent-{short}` from i3
  window events, for up to 15 s. A terminal that can't set the instance still
  starts the session, just not on its old workspace.
- It is moved with `move --no-auto-back-and-forth container to workspace`.
  Without the flag, `workspace_auto_back_and_forth` sends a window aimed at
  the current workspace to the previous one. A workspace the move created is
  sent back to its recorded monitor if that monitor is connected. Focus never
  moves.

### Settings

The daemon reads `AGENT_SESSIOND_*` from its environment, which systemd fills
from `~/.config/agent-sessiond.env`. The adapter runs from the bar,
keybindings and a systemd unit, each with its own environment. So it reads
`AGENT_SESSIONS_*` from its environment, else from that file. In both, a bad
or empty number falls back to the default. A typo there used to make `blocks`
exit every second, the watcher crash-loop and the daemon not start.

### One file per component

The adapter runs as `python3 -I`, so it can't import sibling modules, and all
of its code stays in that one file, in sections (`# --- settings`,
`# --- backups`, `# --- restore`, ...). The daemon, the hook client and the
in-session commands share `agent_sessiond.py`.

## Tricky cases and their tests

`tests/support.py` loads the daemon or the adapter as a fresh module with every
path in a temp sandbox. i3 is faked with `fake_tree()`, and `sessions.json`
entries with `fake_session()`.

| case | must hold | test |
| --- | --- | --- |
| When the watcher writes a backup | the five rules above | `tests/test_autobackup.py` (`test_writes_after_state_holds_30s`, `test_at_least_60s_between_automatic_backups`, `test_skips_while_system_is_stopping`, ...) |
| Restore pressed twice before the daemon sees the new processes | no second `claude` | `test_second_restore_does_not_relaunch` |
| Daemon not running, or stops while the list is open | restore refuses | `test_refuses_without_the_daemon`, `test_refuses_when_the_daemon_stops_while_the_list_is_open` |
| Daemon stopped, its `sessions.json` left in `/run` | restore refuses, the bar shows "off" | `test_refuses_with_a_stale_file_when_the_daemon_is_stopped`, `test_refuses_when_the_daemon_stops_while_the_list_is_open_leaving_its_file`, `test_blocks_off_with_a_stale_file` |
| A terminal fails to start | not counted, can be retried | `test_failed_start_can_be_retried_and_is_not_counted` |
| Two windows with the same title, no `WINDOWID` | one session each | `test_same_title_windows_go_to_different_sessions` |
| i3 unreachable while the bar refreshes | no chip, valid JSON | `test_blocks_without_i3_has_no_chip`, `test_desktop_id_none_without_i3` |
| Workspace names with quotes or spaces | one valid i3 argument | `test_quotes_in_workspace_names` |
| Launch folder with spaces | one argv word | `test_default_template` |
| The clock went back | the fresh backup stays | `test_prune_orders_by_saved_ms_not_name`, `test_backup_just_written_survives_a_clock_that_went_back` |
| Several ignored restarts | only the last one is protected | `test_rotation_protects_only_the_last_restart` |
| A typo in the env file | defaults, no crash | `test_bad_number_in_env_file_falls_back`, `test_bad_notify_turn_falls_back` |
| `launch_cwd` | the record wins, survives a daemon restart | `test_claude_record_cwd_wins`, `test_launch_cwd_published_and_survives_restart` |
| The checkout moved, or its path has a space or a quote | the hook exits 0; reinstalling leaves one entry per event | `test_reinstall_from_a_new_path_replaces_the_old_hook` |
| A hook event with a non-string `session_id` | ignored; a restart skips such entries | `test_non_string_session_id_is_ignored`, `test_restore_skips_bad_ids` |
| `/tmp` fallback created by someone else, a symlink, or group/other bits | not used | `test_only_our_own_0700_directory_is_used`, `test_untrusted_runtime_dir_is_not_used`, `test_refused_fallback_at_import` |
| A subagent's permission prompt is answered | back to `working` on that subagent's next tool event, not another's; a wait the main session caused stays | `test_answered_subagent_prompt_clears_waiting`, `test_main_session_prompt_is_not_cleared_by_a_subagent` |
| Esc right after a hook (no Stop hook comes) | the record's `idle` ends the turn after 1.5 s; never ends a wait | `test_esc_right_after_a_hook_ends_the_turn`, `test_fresh_idle_record_gives_hooks_time_to_arrive`, `test_idle_record_never_ends_a_wait` |
| Esc, then a subagent event a few ms after the record | still ends the turn, also across a daemon restart | `test_esc_with_a_subagent_event_after_it_still_ends_the_turn` |
| Daemon restart while a session waits | a record older than the last hook doesn't win | `test_waiting_survives_a_daemon_restart` |
| A folder or AI title that starts with "todo" | no mark; only a `/rename TODO: …` counts | `test_only_a_name_you_set_counts_as_a_mark` |
| Focus moves to an empty workspace | you look at no session | `test_empty_workspace_means_no_window`, `test_workspace_focus_reads_the_focused_window` |
| `claude -p` or an SDK script | no notifications, no chip, not backed up; unknown counts as interactive | `test_headless_run_is_marked_and_never_announced`, `test_terminal_session_is_interactive`, `test_blocks_leave_out_headless_sessions`, `test_headless_sessions_are_not_backed_up` |
| `claude -p` run from a session's Bash tool (same `WINDOWID`) | the watcher reports the parent; not in the picker or `next` | `test_watcher_reports_the_parent`, `test_pick_and_next_leave_it_out` |
| Mark or icon set long ago on a session that is still open | kept; forgotten 30 days after the session was last seen | `test_marks_and_icons_last_30_days_after_the_session_was_last_seen` |
| A subagent's prompt, then the `Notification` for it (no `agent_id`) | the subagent's next tool event still ends the wait | `test_notification_for_a_subagent_prompt_keeps_it_answerable` |
| Two subagents ask at once | waiting until both are answered | `test_two_subagent_prompts` |
| A background agent asks after the turn ended | back to `idle` when answered, no "finished" notification, survives a daemon restart | `test_background_agent_prompt_returns_to_idle` |
| `notify-send` older than 0.7.10 | plain notifications from then on | `test_old_notify_send_falls_back_to_the_plain_form` |
| No `busctl` on PATH | closing a notification doesn't crash the daemon | `test_close_without_busctl` |

The daemon's state machine is pinned only for the cases in this table.

## Known gaps

User-facing limits are in the README's "Known limits". On the design side:

- The i3 adapter is the only one. Backups and the `↻` chip are i3-only (see
  "Backups live in the i3 adapter").
- Two sessions without `WINDOWID` that share a title: focus goes to the
  first matching window, and a backup may swap their workspaces.

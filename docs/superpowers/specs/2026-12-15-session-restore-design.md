# Session backup and restore (i3)

Date: 2026-12-15. Status: approved.

## Why

After a reboot, a crash, a kernel panic or an X crash, every Claude Code
session is gone from the screen. Bringing them back by hand means, for each
one: pick the i3 workspace, open a terminal, `cd` to the folder, run
`claude --resume <id>`. With 20 sessions spread over 10 workspaces on two
monitors, that is tedious and easy to get wrong. agent-sessiond already knows
every session's id and window, and i3 knows which workspace each window is on.
That is enough to do it automatically.

## Goals

- Keep rolling backups of which sessions are open and where, so an unplanned
  stop (power loss, kernel panic, freeze, X crash) loses at most about a
  minute.
- After the desktop comes back, show a `↻ N` chip in the bar. One click opens
  the list of backups (time, number of sessions); picking one brings its
  sessions back: each in its own terminal, on its old workspace, in the folder
  it was started in, running `claude --resume <id>`.
- Two actions in the agents list (`$mod+c`): **Save sessions now** and
  **Restore sessions…**.
- Keep it simple. The user chooses which backup to restore; there are no rules
  that guess which backup is "right".
- A broken backup (a half-written file after a crash, or a half-empty one
  taken while a shutdown was killing sessions) never blocks a restore: there
  are other versions to choose from.

## Non-goals

- Exact layout: split direction, sizes, position within the workspace. The
  user arranges windows themselves; the right workspace is enough.
- Picking individual sessions out of a backup. A backup is restored as a whole
  (minus sessions already running). Can be added later if missed.
- Non-Claude windows (browsers, plain terminals).
- Extra launch flags (`--model`, `--permission-mode`, …). Restore always runs
  `claude --resume <id>`.
- Sessions inside tmux/screen getting their tmux/screen session back.
- Automatic restore at login. Restore is always on demand.
- Waybar/Hyprland. The backup format should not get in the way of a future
  adapter, but nothing is built for it now.

## Anti-goals (failure even if it "works")

- The backups from before the crash or reboot are gone by the time the user
  wants them (rotated out by backups taken after it).
- Restore starts a second `claude` on a session that is already running.
- Restore jumps the user's view from workspace to workspace.
- Existing fields of `sessions.json` change meaning.

## Approaches considered

- **A. All in the i3 adapter (chosen).** The i3 focus watcher, already running
  as `agent-sessions-i3.service` whenever i3 is up, also writes backups;
  `agent-sessions-i3` gets `save` and `restore` commands, the `↻` chip and the
  two rows in the list. The daemon only gains one published field (see "Daemon
  change"). Smallest change: everything that knows about workspaces, i3 and
  the terminal already lives in that file.
- B. The daemon owns backups; the adapter reports each window's workspace to it
  as a new event. Backups would be WM-neutral, so a future Waybar/Hyprland
  adapter gets them for free, but it needs a new event, a data-contract change
  and two processes that must agree. Not worth it before a second adapter
  exists.
- C. Like A, but a systemd timer runs `save` every minute instead of the
  watcher. One more unit to install for no gain.

The user picked A.

## Design

### Daemon change: publish the launch folder

`claude --resume <id>` only works from the folder the session was started in:
Claude Code stores the conversation under that folder, and from anywhere else
it refuses ("This session is from a different directory"). The daemon's `cwd`
is not that folder: it is updated from every hook event, so it follows
Claude's `cd`s. On 2026-12-15, 10 of the user's 20 sessions had drifted (e.g.
started in `~/workspace`, `cwd` now `~/workspace/myproject/share/arm`).

The launch folder is the `cwd` field of Claude's per-process record
(`~/.claude/sessions/<pid>.json`), which `discover()` already reads every tick.
The daemon adds it to each session in `sessions.json`:

```jsonc
"launch_cwd": "/home/me/workspace",   // folder the claude process was started in; null if unknown
```

Taken from the record whenever one is found for the session's process. If
there is no record yet, the `cwd` of the first hook event the daemon sees for
the session is used (that is the launch folder, before any `cd`), and the
record replaces it once found. The field is persisted across daemon restarts
like the rest of the session state, and documented in the README's data
contract. Existing fields are unchanged.

Using the launch folder also keeps backups calm: it does not change while a
session works, so a busy session does not trigger a new backup at every `cd`.

### What a backup holds

One JSON file per backup in `$STATE_DIR/backups/` (`$STATE_DIR` is resolved
the same way as in the daemon: `AGENT_SESSIOND_STATE_DIR`, else
`$XDG_STATE_HOME/agent-sessiond`, else `~/.local/state/agent-sessiond`).

```jsonc
{
  "version": 1,
  "saved_ms": 1797000000000,
  "desktop": "ae980693-…:12345:4170000",  // desktop session id at save time (below)
  "kind": "auto",                   // auto | manual
  "sessions": [                     // in i3 tree order: output, workspace, then window
    {
      "id": "4277ad37-…",           // Claude session id
      "cwd": "/home/me/workspace",  // the launch folder (launch_cwd); restore starts here
      "title": "ARM-EPIC",          // for the restore list only
      "project": "myproject",       // for the restore list only
      "icon": "owl",                // icon name, for the restore list only
      "workspace": "3",             // i3 workspace name; null if no window was found
      "output": "eDP-1"             // monitor the workspace was on; null with workspace
    }
  ]
}
```

A session whose `launch_cwd` is null falls back to its `cwd`.

File names sort by time: `YYYYmmdd-HHMMSS.json`, `-manual` appended for manual
saves. Files are written to a temp name, fsynced, then renamed, so a crash
leaves either the old set or a complete new file. Any file that does not parse
is ignored everywhere (the list, the chip, change detection).

Sessions come from `sessions.json` (the daemon's output); each session's
workspace comes from the i3 tree, matching windows the same way focus does
today (X11 window id, then the title fallback). A session with no matching
window is still backed up with `workspace: null` and is restored on the
current workspace.

### Desktop session id ("before restart")

Backups are tagged with the desktop session they were taken in, so the chip
and the list can tell "from before the restart" apart from "now". A desktop
session is one i3 process lifetime:

```
desktop = "<boot_id>:<i3 pid>:<i3 process start time>"
```

`boot_id` is `/proc/sys/kernel/random/boot_id`. The i3 pid comes from the IPC
socket (`i3 --get-socketpath` or `$I3SOCK`, whose name ends in the pid; or the
`i3` process); the start time is field 22 of `/proc/<pid>/stat`. A reboot, an
X crash, logging out and in, or quitting i3 each give a new id. An in-place i3
restart (`$mod+Shift+r`) keeps the pid, so it keeps the id.

A backup is "from before the restart" when its `desktop` differs from the
current one.

### When automatic backups are written

The watcher samples the state every 10 seconds. The state that counts is the
set of `(id, cwd, workspace)` per session (with `cwd` the launch folder);
titles, icons and order do not trigger a backup. A new automatic backup is
written when all of these hold:

1. There is at least one session. An empty list is never backed up.
2. The state differs from the newest readable backup.
3. The state has stayed the same for at least 30 seconds, so a shutdown or
   logout in progress is usually not captured. (This replaces "every minute"
   with "a minute or less after a change settles"; with nothing changing,
   nothing is written.)
4. At least 60 seconds have passed since the last automatic backup.
5. `systemctl is-system-running` does not report `stopping`.

If i3 or `sessions.json` cannot be read, the sample is skipped. If a shutdown
still slips a half-empty backup in, the user sees its low session count in the
list and picks an older one.

### Retention

- At most 10 backups (`AGENT_SESSIONS_BACKUPS`); when a new one is written, the
  oldest beyond 10 are deleted. Manual and automatic backups count the same.
- Exception: while the `↻` chip is showing, backups from before the restart
  are not deleted, so new backups taken after the restart cannot push them
  out. Once the user restores or dismisses, they rotate normally. In that
  window there can be up to 20 files.

### The bar chip

`agent-sessions-i3 blocks` (run every second by the i3status wrapper) appends a
chip `↻ N` with `name: agent_sessions`, `instance: restore` when:

- there is a backup from before the restart, and
- the newest such backup has N > 0 sessions that are not running now, and
- the user has not dismissed it in this desktop session.

Dismissal is stored in `$STATE_DIR/dismissed` (the desktop id it applies to),
so restarting the watcher or reloading i3 does not bring the chip back, and the
next restart does. Orange (the mark colour), no urgent flag. It appears even
when no session is running (next to the existing `󰚩 –` chip). When everything
has been restored, N reaches 0 and the chip disappears on its own.

Clicks need no change to the user's wrapper: the wrapper already calls
`pick <instance>` on left click and `focus <instance>` on right click. The
adapter treats the instance `restore` specially in both and opens the restore
list instead (at the click position, like the session list). Middle click keeps
its meaning (`next`).

### The agents list (`$mod+c`)

Two rows are added after the sessions, in the same two-line style:

```
󰆓  Save sessions now                 last backup 2m ago
↻  Restore sessions…                 20 from before restart   (or: 7 backups)
```

- **Save sessions now** runs a manual save (below).
- **Restore sessions…** opens the restore list.

The list now opens even when no session is running, so these two rows are
reachable after a restart; the "no running agent sessions" notification goes.

### Manual save: `agent-sessions-i3 save`

Writes a backup immediately with `kind: manual`, skipping the change, 30 s and
60 s rules. With no sessions it writes nothing and notifies "no sessions to
save". Otherwise it notifies "saved N sessions". It also runs the rotation.

### The restore list: `agent-sessions-i3 restore [--at X,Y]`

One rofi list of every readable backup, newest first, same theme and placement
as the session list. Two-line rows: when, how many, and which sessions.

```
14:32  ·  20 sessions  ·  before restart
      ARM-EPIC, arm-workload, arm-lrs, arm-ibs, waste-stg, …
14:31  ·  3 sessions  ·  before restart
      suspend, cheapskate, deu-cf
11:05  ·  22 sessions  ·  manual  ·  before restart
      ARM-EPIC, arm-workload, …
✕  Dismiss                         (only while the ↻ chip is showing)
```

- Times older than today show the date too.
- Preselected row: the newest backup from before the restart if there is one,
  else the newest backup.
- Enter on a backup restores every session in it that is not already running.
  If all of them are running, nothing happens and a notification says so.
- Restoring from a backup from before the restart, or choosing "Dismiss",
  records the dismissal for this desktop session (the chip goes away).

With dmenu instead of rofi: the same rows, one line each.

### Launching a restored session

For each session to restore, in backup order:

1. If the launch folder does not exist (e.g. a deleted worktree), create it
   empty: Claude finds the conversation by the folder's path, so an empty
   folder is enough to resume. If it cannot be created, skip the session and
   report it in the final notification.
2. Start the terminal from a configurable command template, detached from the
   adapter (new session, no inherited stdin/stdout), with the launch folder as
   working directory. Default:

   ```
   alacritty --class Alacritty,agent-{short} --working-directory {cwd} -e {shell} -ic 'claude --resume {id}; exec {shell}'
   ```

   `{short}` is the first 8 characters of the session id, `{shell}` is
   `$SHELL` (fallback `/bin/sh`), `{cwd}` and `{id}` are shell-quoted. The
   interactive shell matters: `claude` lives in `~/.local/bin`, which i3's
   environment may not have on PATH, and it leaves the user in a shell when
   claude exits, as today. The template is `AGENT_SESSIONS_RESTORE_CMD`; the
   user's own setup sets it to start with `env WINIT_X11_SCALE_FACTOR=1`, like
   their `$mod+Return`.
3. Wait for the window: subscribe to i3 window events and match `new` windows
   by instance `agent-{short}`. Then `[con_id=…] move container to workspace
   "<name>"`. Focus stays where the user is. If the window does not show up in
   15 seconds, give up on placing it (it stays wherever i3 put it) and mention
   it in the final notification.
4. The user's i3 config does not pin workspaces to monitors, so a workspace
   created by the move lands on the focused monitor. If the target workspace
   did not exist before the move and the recorded `output` is connected,
   follow with `move workspace to output <output>` for that workspace, without
   switching to it.

Sessions with `workspace: null` go to the current workspace. When done, one
notification: "restored N sessions", plus anything that went wrong.

Restored sessions keep their icons and marks for free: both are stored by
session id, and `--resume` keeps the id.

### Configuration

The adapter runs from three places with different environments (the i3status
wrapper, i3 keybindings, the systemd watcher). To configure them all in one
place, the adapter reads `~/.config/agent-sessiond.env` (simple `KEY=VALUE`
lines, `#` comments) for `AGENT_SESSIONS_*` keys that are not already set in
its environment. New keys:

| variable | default | meaning |
| --- | --- | --- |
| `AGENT_SESSIONS_RESTORE_CMD` | the alacritty template above | how a restored session is launched |
| `AGENT_SESSIONS_BACKUPS` | `10` | backups kept |

The env file template and README document both.

### Other changes

- `examples/i3/i3-config.snippet`: optional `bindsym $mod+Shift+z exec … restore`
  (`$mod+Shift+c` is i3's default `reload`).
- README: a "Backup and restore" section (what is saved, when, where, how to
  restore, retention), `launch_cwd` in the data contract, and the new commands
  in the adapter's usage text.
- The watcher service already has `Restart=always`; no unit changes.

## Left to the builder

- How the watcher runs the 10-second sampler next to its blocking i3
  subscription (a thread is fine).
- Exact wording, colours and glyphs within the style already used by the
  adapter (Nerd Font MD glyphs, the existing palette).
- How to wait for windows (event subscription preferred; polling `get_tree`
  is acceptable).
- Tests: the repo has none today. Pure logic (change detection, stability
  rule, rotation and its exception, the chip's count, desktop id, the env-file
  reader, command template expansion, launch-folder selection in the daemon)
  should be testable without i3 by pointing `AGENT_SESSIOND_DIR` /
  `AGENT_SESSIOND_STATE_DIR` at temp folders.

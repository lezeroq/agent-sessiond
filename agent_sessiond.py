#!/usr/bin/env python3
"""agent-sessiond: track running Claude Code sessions for status bars.

One file, stdlib only:

  agent_sessiond.py daemon         long-running service; receives events on a unix
                                   socket and publishes sessions.json / sessions.txt
  agent_sessiond.py hook           called by Claude Code hooks; forwards one event
  agent_sessiond.py mark [TEXT]    mark the Claude session this runs inside
                                   (e.g. `! mark TODO: review PR`); default "TODO"
  agent_sessiond.py unmark         clear that mark
  agent_sessiond.py icon [NAME]    pick this session's bar icon (no NAME: list them)
  agent_sessiond.py list           print sessions.json

Output lives in $XDG_RUNTIME_DIR/agent-sessiond/ and is replaced atomically.
Bars never talk to the daemon; they read those files. Window-manager adapters
may send one extra event, {"event": "Focus", "session_id": ...}, so the daemon
knows which session you are looking at.

Optional environment (systemd: ~/.config/agent-sessiond.env):
  AGENT_SESSIOND_NOTIFY=0           disable desktop notifications
  AGENT_SESSIOND_FOCUS_CMD=...      command run by a notification's "Focus"
                                    action; "{id}" is replaced by the session id
  AGENT_SESSIOND_NOTIFY_TURN_S=60   only announce finished turns at least this long
"""

import json
import os
import socket
import stat
import sys
import time

# `hook` runs as a fresh process before and after every tool call, so modules
# only the daemon needs (glob, selectors, shlex, subprocess, threading) are
# imported where they are used.

def private_dir(path):
    """Create path (0700) if missing. True only if it is a real directory that only we can use."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    except OSError:
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077


RUNTIME = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/agent-sessiond-{os.getuid()}"
OUT_DIR = os.environ.get("AGENT_SESSIOND_DIR") or os.path.join(RUNTIME, "agent-sessiond")
# The /tmp fallback is shared: another local user could create it first, then own
# events.sock and read every event. It must be ours alone, or nothing is sent or read.
TRUSTED = (bool(os.environ.get("AGENT_SESSIOND_DIR") or os.environ.get("XDG_RUNTIME_DIR"))
           or private_dir(RUNTIME))
STATE_DIR = os.environ.get("AGENT_SESSIOND_STATE_DIR") or os.path.join(
    os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "agent-sessiond")
SOCK = os.path.join(OUT_DIR, "events.sock")
TICK_S = 2.0
SUBAGENT_STALE_S = 30 * 60
FORGET_MS = 30 * 86400 * 1000  # marks/icons of sessions not seen for a month
SEEN_SAVE_MS = 86400 * 1000    # a live session's mark/icon "last seen" is saved this often
CLAUDE_DIR = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
# Claude Code keeps one record per running process here: pid, sessionId, cwd,
# name and a coarse status. It lets us list sessions that never fired a hook.
CLAUDE_SESSIONS = os.path.join(CLAUDE_DIR, "sessions")

# Session icons: Nerd Font (Material Design) glyphs, each checked by rendering.
# Every session gets a stable one so you can recognise it in the bar.
ICONS = {
    "rocket": 0xF0463, "cat": 0xF011B, "dog": 0xF0A43, "fish": 0xF023A, "owl": 0xF03D2,
    "ghost": 0xF02A0, "anchor": 0xF0031, "flask": 0xF0093, "leaf": 0xF032A, "fire": 0xF0238,
    "coffee": 0xF0176, "music": 0xF075A, "star": 0xF04CE, "heart": 0xF02D1, "diamond": 0xF01C8,
    "compass": 0xF018B, "umbrella": 0xF054A, "key": 0xF0306, "duck": 0xF01E5, "rabbit": 0xF0907,
    "penguin": 0xF0EC0, "butterfly": 0xF1589, "mushroom": 0xF07DF, "pizza": 0xF0409,
    "bike": 0xF00A3, "airplane": 0xF001D, "car": 0xF010B, "train": 0xF052C, "bolt": 0xF140B,
    "snowflake": 0xF0717, "cloud": 0xF015F, "flower": 0xF024A, "crown": 0xF01A5,
    "puzzle": 0xF0431, "knight": 0xF0858, "alien": 0xF089A, "sword": 0xF04E5, "shield": 0xF0498,
    "bug": 0xF00E4, "skull": 0xF068C, "cookie": 0xF0198, "bee": 0xF0FA1, "cactus": 0xF0DB5,
}
ICON_NAMES = list(ICONS)

NOTIFY = os.environ.get("AGENT_SESSIOND_NOTIFY", "1") != "0"
FOCUS_CMD = os.environ.get("AGENT_SESSIOND_FOCUS_CMD", "")
try:
    NOTIFY_TURN_S = float(os.environ.get("AGENT_SESSIOND_NOTIFY_TURN_S") or 60)
except ValueError:  # a typo in the env file must not stop the daemon from starting
    NOTIFY_TURN_S = 60.0

# Main-session hook event -> state. Anything unlisted keeps the current state.
STATE_FOR_EVENT = {
    "SessionStart": "idle",
    "UserPromptSubmit": "working",
    "PreToolUse": "working",
    "PostToolUse": "working",
    "PermissionRequest": "waiting",
    "Stop": "idle",
}
STATE_ORDER = {"waiting": 0, "idle": 1, "working": 2}
GLYPH = {"waiting": "❗", "idle": "✳", "working": "⚙"}

# Environment variables that identify the terminal window a session runs in.
WINDOW_ENV = ("WINDOWID", "ALACRITTY_WINDOW_ID", "KITTY_WINDOW_ID", "KITTY_LISTEN_ON",
              "TMUX", "TMUX_PANE", "TERM_PROGRAM", "WEZTERM_PANE")
SHELL_MARKER = b"/shell-snapshots/"  # Claude Code wraps every Bash tool command with this
SHELLS = {"bash", "zsh", "fish", "sh", "dash", "nu", "tmux: server", "screen"}
# Transcript records we read; the last of each type wins.
TITLE_MARKERS = (b'"ai-title"', b'"custom-title"', b'"last-prompt"')


def now_ms():
    return int(time.time() * 1000)


def log(msg):
    print(f"agent-sessiond: {msg}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------- /proc helpers

def proc_stat(pid):
    """Return (comm, ppid, starttime) for pid, or None if it is gone."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            data = f.read()
    except OSError:
        return None
    lp, rp = data.index("("), data.rindex(")")  # comm may contain spaces
    rest = data[rp + 2:].split()
    return data[lp + 1:rp], int(rest[1]), int(rest[19])


def ancestors(pid, limit):
    """Yield (pid, comm) from pid upwards, stopping below init or at a vanished process."""
    for _ in range(limit):
        st = proc_stat(pid) if pid and pid > 1 else None
        if st is None:
            return
        yield pid, st[0]
        pid = st[1]


def find_agent_ancestor(start_pid):
    """Walk up from the calling process to the claude process; return its pid."""
    return next((pid for pid, comm in ancestors(start_pid, 16) if comm == "claude"), None)


def terminal_pid(agent_pid):
    """First ancestor above the agent's shell(s): usually the terminal emulator."""
    st = proc_stat(agent_pid)
    return next((pid for pid, comm in ancestors(st[1] if st else None, 8) if comm not in SHELLS),
                None)


def window_env(environ):
    return {k: environ[k] for k in WINDOW_ENV if environ.get(k)}


def proc_env(pid):
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            raw = f.read().split(b"\0")
    except OSError:
        return {}
    return window_env(dict(kv.decode(errors="replace").split("=", 1) for kv in raw if b"=" in kv))


def running_commands(pid):
    """Shell commands (foreground or background Bash tool calls) under a claude pid."""
    try:
        with open(f"/proc/{pid}/task/{pid}/children") as f:
            kids = f.read().split()
    except OSError:
        return 0
    n = 0
    for kid in kids:
        try:
            with open(f"/proc/{kid}/cmdline", "rb") as f:
                if SHELL_MARKER in f.read():
                    n += 1
        except OSError:
            pass
    return n


# ---------------------------------------------------------------- client side

def send(event):
    if not TRUSTED:
        return False
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(0.3)
        s.connect(SOCK)
        s.sendall((json.dumps(event) + "\n").encode())
        s.close()
        return True
    except OSError:
        return False


def summarize_tool(name, inp):
    """One short line describing a tool call, for 'what is it doing right now'."""
    if not isinstance(inp, dict):
        return name or ""
    for key in ("command", "description", "file_path", "pattern", "url", "query", "prompt"):
        val = inp.get(key)
        if isinstance(val, str) and val.strip():
            val = val.strip().splitlines()[0]
            if key == "file_path":
                val = os.path.basename(val)
            return f"{name}: {val[:80]}"
    return name or ""


def cmd_hook():
    """Read one hook payload from stdin and forward a compact event. Never fails loudly."""
    try:
        payload = json.load(sys.stdin)
    except (OSError, ValueError):
        return 0
    if not isinstance(payload, dict):
        return 0
    agent_pid = find_agent_ancestor(os.getppid())
    st = proc_stat(agent_pid) if agent_pid else None
    name = payload.get("hook_event_name")
    event = {
        "agent": "claude",
        "event": name,
        "session_id": payload.get("session_id"),
        "agent_id": payload.get("agent_id"),
        "agent_type": payload.get("agent_type"),
        "cwd": payload.get("cwd"),
        "transcript_path": payload.get("transcript_path"),
        "notification_type": payload.get("notification_type"),
        "message": (payload.get("message") or "")[:200],
        "activity": summarize_tool(payload.get("tool_name"), payload.get("tool_input"))
        if name in ("PreToolUse", "PermissionRequest") else None,
        "pid": agent_pid,
        "pid_start": st[2] if st else None,
        "terminal_pid": terminal_pid(agent_pid) if agent_pid else None,
        "env": window_env(os.environ),
        "ts_ms": now_ms(),
    }
    send(event)  # daemon not running: the agent must not care
    return 0


def send_from_session(cmd, usage, event):
    """Send an event tagged with the Claude Code process this command runs inside."""
    pid = find_agent_ancestor(os.getppid())
    if not pid:
        print(f"{cmd}: not running inside a Claude Code session (use `! {usage}` in Claude)",
              file=sys.stderr)
        return False
    if not TRUSTED:
        print(f"{cmd}: {RUNTIME} is not private, so nothing is sent. Set XDG_RUNTIME_DIR.",
              file=sys.stderr)
        return False
    if not send({**event, "pid": pid, "ts_ms": now_ms()}):
        print(f"{cmd}: agent-sessiond is not running", file=sys.stderr)
        return False
    return True


def cmd_mark(text):
    if not send_from_session("mark", "mark ...", {"event": "Mark", "text": text}):
        return 1
    print(f"marked: {text}" if text else "mark cleared")
    return 0


def cmd_icon(name):
    if not name:
        print(" ".join(ICON_NAMES))
        return 0
    if name not in ICONS:
        print(f"icon: unknown icon {name!r}; choose one of: {' '.join(ICON_NAMES)}", file=sys.stderr)
        return 1
    if not send_from_session("icon", "icon NAME", {"event": "Icon", "name": name}):
        return 1
    print(f"icon set: {name}")
    return 0


def cmd_list():
    if not TRUSTED:
        print(f"no data: {RUNTIME} is not private", file=sys.stderr)
        return 1
    try:
        with open(os.path.join(OUT_DIR, "sessions.json")) as f:
            sys.stdout.write(f.read())
    except OSError as e:
        print(f"no data: {e}", file=sys.stderr)
        return 1
    return 0


# ---------------------------------------------------------------- notifications

class Notifier:
    """Desktop notifications via notify-send; one live notification per session."""

    def __init__(self):
        import threading

        self.ids = {}  # session id -> notification id
        self.lock = threading.Lock()
        self.plain = False  # notify-send before 0.7.10 (Ubuntu 22.04): no -p, -r or -A

    def show(self, sid, summary, body, urgency):
        import threading

        if not NOTIFY:
            return
        threading.Thread(target=self._run, args=(sid, summary, body, urgency), daemon=True).start()

    def _run(self, sid, summary, body, urgency):
        import shlex
        import subprocess

        cmd = ["notify-send", "-a", "agent-sessiond", "-u", urgency]
        if not self.plain:
            cmd.append("-p")
            with self.lock:
                old = self.ids.get(sid)
            if old:
                cmd += ["-r", str(old)]
            if FOCUS_CMD:
                cmd += ["-A", "focus=Focus"]
        try:
            proc = subprocess.Popen(cmd + [summary, body], stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True)
        except OSError as e:
            log(f"notify-send failed: {e}")
            return
        with proc:
            first = proc.stdout.readline().strip()
            if first.isdigit():
                with self.lock:
                    self.ids[sid] = int(first)
            action = proc.stdout.read().strip()
        if proc.returncode and not first.isdigit() and not self.plain:
            # An old notify-send exits on the options it doesn't know: no replace, no Focus.
            self.plain = True
            self._run(sid, summary, body, urgency)
            return
        if action == "focus" and FOCUS_CMD:
            subprocess.run(shlex.split(FOCUS_CMD.replace("{id}", sid)), check=False)

    def close(self, sid):
        import subprocess

        with self.lock:
            nid = self.ids.pop(sid, None)
        if not nid:
            return
        try:  # busctl comes with systemd; gdbus may be missing (Ubuntu without libglib2.0-bin)
            subprocess.Popen(
                ["busctl", "--user", "call", "org.freedesktop.Notifications",
                 "/org/freedesktop/Notifications", "org.freedesktop.Notifications",
                 "CloseNotification", "u", str(nid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            log(f"busctl failed: {e}")


# ----------------------------------------------------------------- daemon side

class Session:
    PERSIST = ("id", "agent", "state", "state_since_ms", "unseen", "cwd", "launch_cwd",
               "transcript", "transcript_pos", "ai_title", "custom_title", "last_prompt",  # scan state
               "pid", "pid_start", "terminal_pid", "env", "turn_started_ms",
               "started_ms", "user_name", "status_seen_ms", "waiting_on", "state_before_wait",
               "last_event", "last_event_ms", "state_event_ms",  # so an older record can't win after a restart
               "interactive")

    def __init__(self, sid):
        self.id = sid
        self.agent = "claude"
        self.state = "idle"
        self.state_since_ms = now_ms()
        self.unseen = False
        self.turn_started_ms = None
        self.last_event = None
        self.last_event_ms = 0
        self.state_event_ms = 0     # last main-session event in STATE_FOR_EVENT
        self.activity = ""
        self.message = ""
        self.cwd = None
        self.launch_cwd = None      # folder the claude process started in (resume runs there)
        self.transcript = None
        self.transcript_pos = 0
        self.ai_title = None
        self.custom_title = None
        self.pid = None
        self.pid_start = None
        self.terminal_pid = None
        self.env = {}
        self.subagents = {}  # agent_id -> {"type", "started_ms", "last_ms", "activity"}
        self.commands = 0
        self.started_ms = now_ms()
        self.user_name = None       # name set with /rename (from Claude's session record)
        self.status_seen_ms = 0     # statusUpdatedAt of the last applied session record
        self.last_prompt = ""
        self.waiting_on = []        # whose permission prompts are open: subagent ids, None for the main session
        self.state_before_wait = None  # where the session goes back to when subagents' prompts are answered
        self.interactive = None     # False: a headless run (`claude -p`, SDK); None: no record yet

    @property
    def title(self):
        return self.custom_title or self.user_name or self.ai_title or self.project

    @property
    def project(self):
        return os.path.basename((self.cwd or "").rstrip("/")) or "~"

    def alive(self):
        if not self.pid:
            return True  # unknown pid: keep until SessionEnd
        st = proc_stat(self.pid)
        return st is not None and st[2] == self.pid_start

    def refresh_title(self):
        """Read new transcript lines and pick up title / last-prompt records."""
        # Transcripts reach hundreds of MB: stream them in bounded chunks, only
        # ever holding one chunk plus a partial line in memory. The position is
        # persisted, so a daemon restart does not rescan them.
        if not self.transcript:
            return
        try:
            with open(self.transcript, "rb") as f:
                if os.fstat(f.fileno()).st_size < self.transcript_pos:
                    self.transcript_pos = 0  # truncated or replaced
                f.seek(self.transcript_pos)
                carry = b""
                while True:
                    chunk = f.read(1 << 20)
                    if not chunk:
                        break
                    buf = carry + chunk
                    end = buf.rfind(b"\n")
                    if end < 0:
                        carry = buf if len(buf) < (8 << 20) else b""  # give up on absurd lines
                        continue
                    self._scan_titles(buf[:end])
                    carry = buf[end + 1:]
                self.transcript_pos = f.tell() - len(carry)
        except OSError:
            pass

    def _scan_titles(self, data):
        """Parse only the lines holding a marker; data is whole lines."""
        for marker in TITLE_MARKERS:
            pos = data.find(marker)
            while pos >= 0:
                start = data.rfind(b"\n", 0, pos) + 1
                end = data.find(b"\n", pos)
                end = len(data) if end < 0 else end
                self._apply_record(data[start:end])
                pos = data.find(marker, end)

    def _apply_record(self, line):
        try:
            rec = json.loads(line)
        except ValueError:
            return
        if not isinstance(rec, dict):
            return
        if rec.get("type") == "ai-title" and rec.get("aiTitle"):
            self.ai_title = rec["aiTitle"]
        elif rec.get("type") == "custom-title" and rec.get("customTitle"):
            self.custom_title = rec["customTitle"]
        elif rec.get("type") == "last-prompt" and isinstance(rec.get("lastPrompt"), str):
            self.last_prompt = " ".join(rec["lastPrompt"].split())[:300]

    def to_json(self, mark, focused, icon):
        wid = self.env.get("WINDOWID", "")
        name = self.custom_title or self.user_name  # set by you, not Claude's title or the folder
        if not mark and name and name.upper().startswith("TODO"):
            mark = name  # `/rename TODO: ...` counts as a mark too
        return {
            "id": self.id,
            "agent": self.agent,
            "state": self.state,
            "state_since_ms": self.state_since_ms,
            "unseen": self.unseen,
            "focused": focused,
            "title": self.title,
            "project": self.project,
            "cwd": self.cwd,
            "launch_cwd": self.launch_cwd,
            "interactive": self.interactive,
            "mark": mark,
            "icon": {"name": icon, "glyph": chr(ICONS[icon])} if icon in ICONS else None,
            "started_ms": self.started_ms,
            "last_prompt": self.last_prompt,
            "activity": self.activity,
            "message": self.message,
            "last_event": self.last_event,
            "last_event_ms": self.last_event_ms,
            "subagents": [{"id": k, **v} for k, v in self.subagents.items()],
            "commands": self.commands,
            "pid": self.pid,
            "window": {
                "terminal_pid": self.terminal_pid,
                "x11_window_id": int(wid) if wid.isdigit() else None,
                "env": self.env,
            },
            # internal, for restoring state after a daemon restart
            "_persist": {k: getattr(self, k) for k in self.PERSIST},
        }


class Daemon:
    def __init__(self):
        self.sessions = {}
        self.marks = load_json(state_path("marks.json"), {})  # sid -> {text, ts_ms}
        self.icons = load_json(state_path("icons.json"), {})  # sid -> {name, ts_ms}
        self.pending_marks = {}  # claude pid -> text, for sessions not seen yet
        self.focused = None
        self.notifier = Notifier()
        self.published = None  # last published content; identical output is not rewritten
        self.restore()

    # -- persistence

    def restore(self):
        doc = load_json(os.path.join(OUT_DIR, "sessions.json"), {})
        for item in doc.get("sessions", []):
            p = item.get("_persist") or {}
            if not p.get("id") or not isinstance(p["id"], str):
                continue
            s = Session(p["id"])
            for k, v in p.items():
                setattr(s, k, v)
            if s.alive():
                s.refresh_title()
                self.sessions[s.id] = s
                self.assign_icon(s.id)
        if self.sessions:
            log(f"restored {len(self.sessions)} session(s)")

    def icon_name(self, sid):
        return (self.icons.get(sid) or {}).get("name")

    def assign_icon(self, sid, name=None):
        """Stable per-session icon, distinct from the other live sessions when possible."""
        if name is None:
            if self.icon_name(sid) in ICONS:
                return
            used = {self.icon_name(o) for o in self.sessions if o != sid}
            start = int.from_bytes(sid.encode()[:8].ljust(8, b"\0"), "big") % len(ICON_NAMES)
            order = ICON_NAMES[start:] + ICON_NAMES[:start]
            name = next((n for n in order if n not in used), order[0])
        self.icons[sid] = {"name": name, "ts_ms": now_ms()}
        save_json(state_path("icons.json"), self.icons)

    def set_mark(self, sid, text):
        if text:
            self.marks[sid] = {"text": text, "ts_ms": now_ms()}
        else:
            self.marks.pop(sid, None)
        save_json(state_path("marks.json"), self.marks)

    # -- sessions

    def new_session(self, sid, pid=None):
        s = self.sessions[sid] = Session(sid)
        self.assign_icon(sid)
        if pid in self.pending_marks and sid not in self.marks:
            self.set_mark(sid, self.pending_marks.pop(pid))
        return s

    def drop(self, sid):
        if self.sessions.pop(sid, None) is not None:
            self.notifier.close(sid)

    def claim_pid(self, pid, keep=None):
        """One claude process hosts one live session: drop the ones /clear or /resume left."""
        for other in [o for o in self.sessions.values() if o is not keep and o.pid == pid]:
            self.drop(other.id)

    def session_by_pid(self, pid):
        return next((s for s in self.sessions.values() if s.pid == pid), None)

    # -- events

    def session_for(self, ev):
        sid = ev["session_id"]
        s = self.sessions.get(sid) or self.new_session(sid, ev.get("pid"))
        for attr in ("cwd", "pid", "pid_start", "terminal_pid"):
            if ev.get(attr):
                setattr(s, attr, ev[attr])
        if ev.get("cwd") and not s.launch_cwd:
            s.launch_cwd = ev["cwd"]  # the first hook's cwd, before any `cd`; the record wins later
        if ev.get("env"):
            s.env = ev["env"]
        if ev.get("transcript_path") and ev["transcript_path"] != s.transcript and not ev.get("agent_id"):
            s.transcript, s.transcript_pos = ev["transcript_path"], 0
        return s

    def apply(self, ev):
        name, sid = ev.get("event"), ev.get("session_id")
        if sid is not None and not isinstance(sid, str):
            return  # it would be published, and the next restore() would fail on it
        if name == "Focus":
            self.on_focus(sid)
            return
        if name == "Mark":
            self.on_mark(ev.get("pid"), ev.get("text") or "")
            return
        if name == "Icon":
            self.on_icon(ev.get("pid"), ev.get("name"))
            return
        if not sid or not name:
            return
        if name == "SessionEnd":
            self.drop(sid)
            return

        s = self.session_for(ev)
        ts = ev.get("ts_ms") or now_ms()
        s.last_event, s.last_event_ms = name, ts

        if ev.get("agent_id"):
            self.on_subagent(s, ev, name, ts)
        else:
            self.on_main(s, ev, name, ts)
        if s.pid:
            self.claim_pid(s.pid, keep=s)
        s.refresh_title()

    def transition(self, s, state, ts, turn_end=True):
        """Change state and run the side effects: notifications and the unseen flag.
        turn_end=False: back to idle after a prompt, nothing finished just now."""
        prev = s.state
        if state == prev:
            return
        s.state, s.state_since_ms = state, now_ms()
        if state != "waiting":
            s.waiting_on, s.state_before_wait = [], None
        looking = self.focused == s.id
        headless = s.interactive is False  # nobody sits at a `claude -p` run to be told
        if state == "working" and prev == "idle":
            s.turn_started_ms, s.unseen = ts, False
        if state != "waiting":
            s.message = ""
        if state == "waiting" and not looking and not headless:
            self.notifier.show(s.id, f"❗ {s.title}", s.message or "needs your input", "critical")
        elif prev == "waiting":
            self.notifier.close(s.id)
        if state == "idle":
            s.activity = ""
            turn_s = (ts - (s.turn_started_ms or ts)) / 1000
            if not looking and turn_end:
                s.unseen = True
                if turn_s >= NOTIFY_TURN_S and not headless:
                    self.notifier.show(s.id, f"✅ {s.title}", f"finished after {fmt_age(turn_s)}", "normal")

    def wait(self, s, who, ts):
        """A permission prompt is open. who: the subagent that asked, None for the main session."""
        if s.state != "waiting":
            s.state_before_wait = s.state
            self.transition(s, "waiting", ts)
        elif not s.waiting_on:
            s.waiting_on.append(None)  # a wait we can't name (a record): only a main event ends it
        if who not in s.waiting_on:
            s.waiting_on.append(who)

    def answered(self, s, aid, ts):
        """No hook says a subagent's prompt was answered: its next tool event or its end does."""
        if aid in s.waiting_on:
            s.waiting_on.remove(aid)
            if not s.waiting_on:
                self.transition(s, s.state_before_wait or "working", ts, turn_end=False)

    def on_main(self, s, ev, name, ts):
        if name == "Notification":
            if ev.get("notification_type") in ("permission_prompt", "elicitation_dialog"):
                s.message = ev.get("message") or s.message
                if s.state != "waiting":  # else most likely the prompt we wait on: it has no agent_id
                    self.wait(s, None, ts)
            return
        if name not in STATE_FOR_EVENT:
            return
        s.state_event_ms = ts
        if name == "UserPromptSubmit":
            s.turn_started_ms, s.unseen = ts, False
        if ev.get("activity"):
            s.activity = ev["activity"]
        if name == "PermissionRequest":
            s.message = ev.get("activity") or ""
            self.wait(s, None, ts)
            return
        self.transition(s, STATE_FOR_EVENT[name], ts)  # the main session moved on: any wait ends

    def on_subagent(self, s, ev, name, ts):
        aid = ev["agent_id"]
        if name == "SubagentStop":
            s.subagents.pop(aid, None)
            self.answered(s, aid, ts)
            return
        sub = s.subagents.setdefault(aid, {"type": ev.get("agent_type") or "agent",
                                           "started_ms": ts, "last_ms": ts, "activity": ""})
        sub["last_ms"] = ts
        if ev.get("agent_type"):
            sub["type"] = ev["agent_type"]
        if ev.get("activity"):
            sub["activity"] = ev["activity"]
        if name == "PermissionRequest":  # the prompt shows in the main session's UI
            s.message = f"[{sub['type']}] {ev.get('activity') or ''}".strip()
            self.wait(s, aid, ts)
        elif name in ("PreToolUse", "PostToolUse"):
            # shortcut: one subagent with two open prompts ends the wait on its first tool event
            self.answered(s, aid, ts)

    def on_focus(self, sid):
        s = self.sessions.get(sid) if sid else None
        self.focused = sid if s else None
        if s:
            s.unseen = False
            self.notifier.close(sid)

    def on_mark(self, pid, text):
        s = self.session_by_pid(pid)
        if s:
            self.set_mark(s.id, text)
        else:
            self.pending_marks[pid] = text  # session not known yet (no hook event so far)

    def on_icon(self, pid, name):
        s = self.session_by_pid(pid)
        if s and name in ICONS:
            self.assign_icon(s.id, name)

    # -- discovery

    def discover(self):
        """Pick up every running session from Claude Code's own per-process records."""
        import glob

        try:
            names = os.listdir(CLAUDE_SESSIONS)
        except OSError:
            return
        now = now_ms()
        for fname in names:
            if not fname.endswith(".json"):
                continue
            rec = load_json(os.path.join(CLAUDE_SESSIONS, fname), None)
            if not isinstance(rec, dict) or not rec.get("sessionId") or not rec.get("pid"):
                continue
            pid, sid = rec["pid"], rec["sessionId"]
            st = proc_stat(pid)
            if st is None or str(st[2]) != str(rec.get("procStart", st[2])):
                continue  # record left behind by a dead process
            s = self.sessions.get(sid)
            if s is None:
                self.claim_pid(pid)  # /clear or /resume replaced it
                s = self.new_session(sid, pid)
                s.pid, s.pid_start = pid, st[2]
                s.state_since_ms = rec.get("statusUpdatedAt") or s.state_since_ms
                s.terminal_pid = terminal_pid(pid)
                s.env = proc_env(pid)
            s.cwd = s.cwd or rec.get("cwd")
            if rec.get("cwd"):
                s.launch_cwd = rec["cwd"]  # where the process started: what `--resume` needs
            s.started_ms = rec.get("startedAt") or s.started_ms
            if not s.transcript:
                found = glob.glob(os.path.join(CLAUDE_DIR, "projects", "*", f"{sid}.jsonl"))
                if found:
                    s.transcript, s.transcript_pos = found[0], 0
            s.user_name = rec.get("name") if rec.get("nameSource") == "user" else None
            s.interactive = record_interactive(rec)
            # Hooks are richer (they know about permission prompts), so the record's
            # coarse status only wins when it is clearly newer than the last hook event.
            upd = rec.get("statusUpdatedAt") or 0
            state = record_state(rec.get("status"))
            # Esc fires no Stop hook: an idle record with no main-session state event since
            # then, for 1.5 s, ends the turn. Subagent events don't count: Esc stops subagents
            # too. Never a wait: hooks know about prompts, records lag.
            esc = state == "idle" and s.state == "working" and s.state_event_ms < upd <= now - 1500
            if state and upd > s.status_seen_ms and (upd > s.last_event_ms + 1500 or esc):
                s.status_seen_ms = upd
                self.transition(s, state, upd)

    # -- periodic work

    def tick(self):
        self.discover()
        now = now_ms()
        for s in list(self.sessions.values()):
            if not s.alive():
                self.drop(s.id)
                continue
            s.refresh_title()
            s.commands = running_commands(s.pid) if s.pid else 0
            s.subagents = {aid: sub for aid, sub in s.subagents.items()
                           if now - sub["last_ms"] <= SUBAGENT_STALE_S * 1000}
        # ts_ms is when the session was last seen. Saved, so a reboot doesn't lose it.
        for store, name in ((self.marks, "marks.json"), (self.icons, "icons.json")):
            changed = False
            for k, v in list(store.items()):
                if k in self.sessions and now - v.get("ts_ms", 0) > SEEN_SAVE_MS:
                    v["ts_ms"], changed = now, True
                elif k not in self.sessions and now - v.get("ts_ms", 0) > FORGET_MS:
                    del store[k]
                    changed = True
            if changed:
                save_json(state_path(name), store)

    def publish(self):
        """Write sessions.json / sessions.txt when their content changed."""
        items = sorted(self.sessions.values(),
                       key=lambda s: (STATE_ORDER.get(s.state, 9), not s.unseen, -s.state_since_ms))
        sessions = [s.to_json((self.marks.get(s.id) or {}).get("text"), s.id == self.focused,
                              self.icon_name(s.id))
                    for s in items]
        counts = {k: sum(1 for s in items if s.state == k) for k in STATE_ORDER}
        counts["unseen"] = sum(1 for s in items if s.unseen)
        counts["marked"] = sum(1 for j in sessions if j["mark"])
        content = json.dumps([counts, sessions], ensure_ascii=False)
        if content == self.published:
            return
        self.published = content
        save_json(os.path.join(OUT_DIR, "sessions.json"),
                  {"version": 1, "updated_ms": now_ms(), "counts": counts, "sessions": sessions})
        text = " ".join(f"{GLYPH[k]}{counts[k]}" for k in ("waiting", "working", "idle") if counts[k])
        write_atomic(os.path.join(OUT_DIR, "sessions.txt"), (text or "no agents") + "\n")


def record_state(status):
    """Map Claude Code's session-record status to our states (None: unknown)."""
    if not isinstance(status, str):
        return None
    if status == "busy":
        return "working"
    if status == "idle":
        return "idle"
    if any(w in status for w in ("wait", "permission", "input", "approval")):
        return "waiting"
    return None


def record_interactive(rec):
    """False for a headless run (`claude -p`, an SDK script), True for a terminal session,
    None if the record doesn't say (an older Claude Code)."""
    kind, entry = rec.get("kind"), rec.get("entrypoint")
    if kind is None and entry is None:
        return None
    # `claude -p` writes kind "interactive" too: only its entrypoint, "sdk-cli", differs.
    return kind in (None, "interactive") and not str(entry or "").startswith("sdk")


def fmt_age(seconds):
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    return f"{s // 3600}h{(s % 3600) // 60:02d}m"


def state_path(name):
    return os.path.join(STATE_DIR, name)


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_atomic(path, content):
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, path)


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    write_atomic(path, json.dumps(obj, ensure_ascii=False, indent=1) + "\n")


def cmd_daemon():
    import selectors

    if not TRUSTED:
        log(f"refusing to start: {RUNTIME} must be a directory of yours with mode 0700, "
            "not a symlink. Remove it, or set XDG_RUNTIME_DIR.")
        return 1
    os.makedirs(OUT_DIR, mode=0o700, exist_ok=True)
    try:
        os.unlink(SOCK)
    except FileNotFoundError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(SOCK)
    os.chmod(SOCK, 0o600)
    srv.listen(64)
    srv.setblocking(False)
    sel = selectors.DefaultSelector()
    sel.register(srv, selectors.EVENT_READ, None)
    buffers = {}
    d = Daemon()
    d.publish()
    log(f"listening on {SOCK}")
    next_tick = time.monotonic()
    while True:
        timeout = max(0.0, next_tick - time.monotonic())
        for key, _ in sel.select(timeout):
            if key.data is None:
                conn, _ = srv.accept()
                conn.setblocking(False)
                sel.register(conn, selectors.EVENT_READ, "conn")
                buffers[conn] = b""
                continue
            conn = key.fileobj
            try:
                data = conn.recv(65536)
            except OSError:
                data = b""
            if data:
                buffers[conn] += data
                continue
            sel.unregister(conn)
            conn.close()
            for line in buffers.pop(conn, b"").splitlines():
                try:
                    d.apply(json.loads(line))
                except Exception as e:  # noqa: BLE001 -- one bad event must not kill the daemon
                    log(f"bad event: {e!r}")
            try:
                d.publish()
            except Exception as e:  # noqa: BLE001 -- logged; the next round tries again
                log(f"publish failed: {e!r}")
        if time.monotonic() >= next_tick:
            try:
                d.tick()
                d.publish()
            except Exception as e:  # noqa: BLE001 -- one bad round must not kill the daemon
                log(f"tick failed: {e!r}")
            next_tick = time.monotonic() + TICK_S


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "hook":
        try:
            return cmd_hook()
        except Exception:  # noqa: BLE001 -- a hook must never break the Claude session
            return 0
    if cmd == "daemon":
        return cmd_daemon()
    if cmd == "mark":
        return cmd_mark(" ".join(argv[2:]).strip() or "TODO")
    if cmd == "unmark":
        return cmd_mark("")
    if cmd == "icon":
        return cmd_icon(argv[2] if len(argv) > 2 else "")
    if cmd == "list":
        return cmd_list()
    print(__doc__.strip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))

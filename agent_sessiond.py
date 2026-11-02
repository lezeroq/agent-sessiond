#!/usr/bin/env python3
"""agent-sessiond (spike): track running Claude Code sessions for status bars.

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

import glob
import json
import os
import selectors
import shlex
import socket
import subprocess
import sys
import threading
import time

RUNTIME = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/agent-sessiond-{os.getuid()}"
OUT_DIR = os.environ.get("AGENT_SESSIOND_DIR") or os.path.join(RUNTIME, "agent-sessiond")
STATE_DIR = os.environ.get("AGENT_SESSIOND_STATE_DIR") or os.path.join(
    os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "agent-sessiond")
SOCK = os.path.join(OUT_DIR, "events.sock")
TICK_S = 2.0
SUBAGENT_STALE_S = 30 * 60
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
NOTIFY_TURN_S = float(os.environ.get("AGENT_SESSIOND_NOTIFY_TURN_S", "60"))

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


def find_agent_ancestor(start_pid):
    """Walk up from the calling process to the claude process; return its pid."""
    pid = start_pid
    for _ in range(16):
        st = proc_stat(pid)
        if st is None or pid <= 1:
            return None
        if st[0] == "claude":
            return pid
        pid = st[1]
    return None


def terminal_pid(agent_pid):
    """First ancestor above the agent's shell(s): usually the terminal emulator."""
    shells = {"bash", "zsh", "fish", "sh", "dash", "nu", "tmux: server", "screen"}
    st = proc_stat(agent_pid)
    pid = st[1] if st else None
    for _ in range(8):
        st = proc_stat(pid) if pid else None
        if st is None:
            return None
        if st[0] not in shells:
            return pid
        pid = st[1]
    return None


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
    except Exception:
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
        "env": {k: os.environ[k] for k in WINDOW_ENV if os.environ.get(k)},
        "ts_ms": now_ms(),
    }
    send(event)  # daemon not running: the agent must not care
    return 0


def cmd_mark(text):
    pid = find_agent_ancestor(os.getppid())
    if not pid:
        print("mark: not running inside a Claude Code session (use `! mark ...` in Claude)",
              file=sys.stderr)
        return 1
    if not send({"event": "Mark", "pid": pid, "text": text, "ts_ms": now_ms()}):
        print("mark: agent-sessiond is not running", file=sys.stderr)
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
    pid = find_agent_ancestor(os.getppid())
    if not pid:
        print("icon: not running inside a Claude Code session (use `! icon NAME` in Claude)",
              file=sys.stderr)
        return 1
    if not send({"event": "Icon", "pid": pid, "name": name, "ts_ms": now_ms()}):
        print("icon: agent-sessiond is not running", file=sys.stderr)
        return 1
    print(f"icon set: {name}")
    return 0


def cmd_list():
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
        self.ids = {}  # session id -> notification id
        self.lock = threading.Lock()

    def show(self, sid, summary, body, urgency):
        if not NOTIFY:
            return
        threading.Thread(target=self._run, args=(sid, summary, body, urgency), daemon=True).start()

    def _run(self, sid, summary, body, urgency):
        cmd = ["notify-send", "-a", "agent-sessiond", "-u", urgency, "-p"]
        with self.lock:
            old = self.ids.get(sid)
        if old:
            cmd += ["-r", str(old)]
        if FOCUS_CMD:
            cmd += ["-A", "focus=Focus"]
        cmd += [summary, body]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except OSError as e:
            log(f"notify-send failed: {e}")
            return
        first = proc.stdout.readline().strip()
        if first.isdigit():
            with self.lock:
                self.ids[sid] = int(first)
        action = proc.stdout.read().strip()
        proc.wait()
        if action == "focus" and FOCUS_CMD:
            subprocess.run(shlex.split(FOCUS_CMD.replace("{id}", sid)), check=False)

    def close(self, sid):
        with self.lock:
            nid = self.ids.pop(sid, None)
        if nid:
            subprocess.Popen(
                ["gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications",
                 "--object-path", "/org/freedesktop/Notifications",
                 "--method", "org.freedesktop.Notifications.CloseNotification", str(nid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ----------------------------------------------------------------- daemon side

class Session:
    PERSIST = ("id", "agent", "state", "state_since_ms", "unseen", "cwd", "transcript",
               "pid", "pid_start", "terminal_pid", "env", "turn_started_ms", "started_ms",
               "user_name", "status_seen_ms")

    def __init__(self, sid):
        self.id = sid
        self.agent = "claude"
        self.state = "idle"
        self.state_since_ms = now_ms()
        self.unseen = False
        self.turn_started_ms = None
        self.last_event = None
        self.last_event_ms = 0
        self.activity = ""
        self.message = ""
        self.cwd = None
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

    @property
    def title(self):
        return self.custom_title or self.user_name or self.ai_title or self.project

    @property
    def project(self):
        return os.path.basename((self.cwd or "").rstrip("/")) or "~"

    def set_state(self, state):
        if state != self.state:
            self.state = state
            self.state_since_ms = now_ms()

    def alive(self):
        if not self.pid:
            return True  # unknown pid: keep until SessionEnd
        st = proc_stat(self.pid)
        return st is not None and st[2] == self.pid_start

    def refresh_title(self):
        """Read new transcript lines and pick up ai-title / custom-title entries."""
        # Transcripts reach hundreds of MB: stream them in bounded chunks, only
        # ever holding one chunk plus a partial line in memory.
        if not self.transcript:
            return False
        before = (self.ai_title, self.custom_title, self.last_prompt)
        try:
            with open(self.transcript, "rb") as f:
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
            return False
        return (self.ai_title, self.custom_title, self.last_prompt) != before

    def _scan_titles(self, data):
        if b'-title"' not in data and b'"last-prompt"' not in data:  # cheap prefilter
            return
        for line in data.split(b"\n"):
            if b'-title"' not in line and b'"last-prompt"' not in line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("type") == "ai-title" and rec.get("aiTitle"):
                self.ai_title = rec["aiTitle"]
            elif rec.get("type") == "custom-title" and rec.get("customTitle"):
                self.custom_title = rec["customTitle"]
            elif rec.get("type") == "last-prompt" and isinstance(rec.get("lastPrompt"), str):
                self.last_prompt = " ".join(rec["lastPrompt"].split())[:300]

    def to_json(self, mark, focused, icon):
        wid = self.env.get("WINDOWID", "")
        if not mark and self.title.upper().startswith("TODO"):
            mark = self.title  # `/rename TODO: ...` counts as a mark too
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
        self.marks = load_json(os.path.join(STATE_DIR, "marks.json"), {})
        self.icons = load_json(os.path.join(STATE_DIR, "icons.json"), {})  # sid -> {name, ts_ms}
        self.pending_marks = {}  # claude pid -> text, for sessions not seen yet
        self.focused = None
        self.notifier = Notifier()
        self.dirty = True
        self.restore()

    # -- persistence

    def restore(self):
        doc = load_json(os.path.join(OUT_DIR, "sessions.json"), {})
        for item in doc.get("sessions", []):
            p = item.get("_persist") or {}
            if not p.get("id"):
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

    def save_marks(self):
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        write_atomic(os.path.join(STATE_DIR, "marks.json"),
                     json.dumps(self.marks, ensure_ascii=False, indent=1) + "\n")

    def save_icons(self):
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        write_atomic(os.path.join(STATE_DIR, "icons.json"),
                     json.dumps(self.icons, ensure_ascii=False, indent=1) + "\n")

    def assign_icon(self, sid, name=None):
        """Stable per-session icon, distinct from the other live sessions when possible."""
        cur = (self.icons.get(sid) or {}).get("name")
        if name is None and cur in ICONS:
            return
        if name is None:
            used = {(self.icons.get(o) or {}).get("name") for o in self.sessions if o != sid}
            start = int.from_bytes(sid.encode()[:8].ljust(8, b"\0"), "big") % len(ICON_NAMES)
            name = next((ICON_NAMES[(start + i) % len(ICON_NAMES)] for i in range(len(ICON_NAMES))
                         if ICON_NAMES[(start + i) % len(ICON_NAMES)] not in used), ICON_NAMES[start])
        self.icons[sid] = {"name": name, "ts_ms": now_ms()}
        self.save_icons()

    def new_session(self, sid, pid=None):
        s = self.sessions[sid] = Session(sid)
        self.assign_icon(sid)
        if pid in self.pending_marks and sid not in self.marks:
            self.set_mark(sid, self.pending_marks.pop(pid))
        return s

    def set_mark(self, sid, text):
        if text:
            self.marks[sid] = {"text": text, "ts_ms": now_ms()}
        else:
            self.marks.pop(sid, None)
        self.save_marks()

    # -- events

    def session_for(self, ev):
        sid = ev["session_id"]
        s = self.sessions.get(sid) or self.new_session(sid, ev.get("pid"))
        for attr in ("cwd", "pid", "pid_start", "terminal_pid"):
            if ev.get(attr):
                setattr(s, attr, ev[attr])
        if ev.get("env"):
            s.env = ev["env"]
        if ev.get("transcript_path") and ev["transcript_path"] != s.transcript and not ev.get("agent_id"):
            s.transcript, s.transcript_pos = ev["transcript_path"], 0
        return s

    def apply(self, ev):
        name = ev.get("event")
        if name == "Focus":
            self.on_focus(ev.get("session_id"))
            return
        if name == "Mark":
            self.on_mark(ev.get("pid"), ev.get("text") or "")
            return
        if name == "Icon":
            for s in self.sessions.values():
                if s.pid == ev.get("pid") and ev.get("name") in ICONS:
                    self.assign_icon(s.id, ev["name"])
                    self.dirty = True
            return
        sid = ev.get("session_id")
        if not sid or not name:
            return
        if name == "SessionEnd":
            if self.sessions.pop(sid, None) is not None:
                self.notifier.close(sid)
                self.dirty = True
            return

        s = self.session_for(ev)
        ts = ev.get("ts_ms") or now_ms()
        s.last_event, s.last_event_ms = name, ts

        if ev.get("agent_id"):
            self.on_subagent(s, ev, name, ts)
        else:
            self.on_main(s, ev, name, ts)

        # One claude process hosts one live session: drop stale ones left
        # behind by /clear or /resume inside the same terminal.
        if s.pid:
            for other in [o for o in self.sessions.values() if o is not s and o.pid == s.pid]:
                del self.sessions[other.id]
                self.notifier.close(other.id)
        s.refresh_title()
        self.dirty = True

    def transition(self, s, state, ts):
        """Change state and run the side effects: notifications and the unseen flag."""
        prev = s.state
        if state == prev:
            return
        s.set_state(state)
        looking = self.focused == s.id
        if state == "working" and prev == "idle":
            s.turn_started_ms, s.unseen = ts, False
        if state != "waiting":
            s.message = ""
        if state == "waiting" and not looking:
            self.notifier.show(s.id, f"❗ {s.title}", s.message or "needs your input", "critical")
        elif prev == "waiting":
            self.notifier.close(s.id)
        if state == "idle":
            s.activity = ""
            turn_s = (ts - (s.turn_started_ms or ts)) / 1000
            if not looking:
                s.unseen = True
                if turn_s >= NOTIFY_TURN_S:
                    self.notifier.show(s.id, f"✅ {s.title}", f"finished after {fmt_age(turn_s)}", "normal")

    def on_main(self, s, ev, name, ts):
        if name == "Notification":
            if ev.get("notification_type") in ("permission_prompt", "elicitation_dialog"):
                s.message = ev.get("message") or s.message
                self.transition(s, "waiting", ts)
            return
        if name not in STATE_FOR_EVENT:
            return
        if name == "UserPromptSubmit":
            s.turn_started_ms, s.unseen = ts, False
        if ev.get("activity"):
            s.activity = ev["activity"]
        if name == "PermissionRequest":
            s.message = ev.get("activity") or ""
        self.transition(s, STATE_FOR_EVENT[name], ts)

    def on_subagent(self, s, ev, name, ts):
        aid = ev["agent_id"]
        if name == "SubagentStop":
            s.subagents.pop(aid, None)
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
            self.transition(s, "waiting", ts)

    def on_focus(self, sid):
        self.focused = sid if sid in self.sessions else None
        s = self.sessions.get(sid) if sid else None
        if s and s.unseen:
            s.unseen = False
        if s:
            self.notifier.close(sid)
        self.dirty = True

    def on_mark(self, pid, text):
        for s in self.sessions.values():
            if s.pid == pid:
                self.set_mark(s.id, text)
                self.dirty = True
                return
        self.pending_marks[pid] = text  # session not known yet (no hook event so far)

    # -- discovery

    def discover(self):
        """Pick up every running session from Claude Code's own per-process records."""
        try:
            names = os.listdir(CLAUDE_SESSIONS)
        except OSError:
            return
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
                for other in [o for o in self.sessions.values() if o.pid == pid]:
                    del self.sessions[other.id]  # /clear or /resume replaced it
                    self.notifier.close(other.id)
                s = self.new_session(sid, pid)
                s.pid, s.pid_start = pid, st[2]
                s.started_ms = rec.get("startedAt") or s.started_ms
                s.state_since_ms = rec.get("statusUpdatedAt") or s.state_since_ms
                s.terminal_pid = terminal_pid(pid)
                s.env = proc_env(pid)
                self.dirty = True
            s.cwd = s.cwd or rec.get("cwd")
            if rec.get("startedAt") and rec["startedAt"] != s.started_ms:
                s.started_ms, self.dirty = rec["startedAt"], True
            if not s.transcript:
                found = glob.glob(os.path.join(CLAUDE_DIR, "projects", "*", f"{sid}.jsonl"))
                if found:
                    s.transcript, s.transcript_pos = found[0], 0
            user_name = rec.get("name") if rec.get("nameSource") == "user" else None
            if user_name != s.user_name:
                s.user_name, self.dirty = user_name, True
            # Hooks are richer (they know about permission prompts), so the record's
            # coarse status only wins when it is clearly newer than the last hook event.
            upd = rec.get("statusUpdatedAt") or 0
            state = record_state(rec.get("status"))
            if state and upd > s.status_seen_ms and upd > s.last_event_ms + 1500:
                s.status_seen_ms = upd
                if s.state != state:
                    self.transition(s, state, upd)
                    self.dirty = True

    # -- periodic work

    def tick(self):
        self.discover()
        now = now_ms()
        for s in list(self.sessions.values()):
            if not s.alive():
                del self.sessions[s.id]
                self.notifier.close(s.id)
                self.dirty = True
                continue
            if s.refresh_title():
                self.dirty = True
            n = running_commands(s.pid) if s.pid else 0
            if n != s.commands:
                s.commands, self.dirty = n, True
            for aid, sub in list(s.subagents.items()):
                if now - sub["last_ms"] > SUBAGENT_STALE_S * 1000:
                    del s.subagents[aid]
                    self.dirty = True
        live = {s.id for s in self.sessions.values()}
        stale_marks = [k for k in self.marks if k not in live and
                       now - self.marks[k]["ts_ms"] > 30 * 86400 * 1000]
        for k in stale_marks:  # forget marks of sessions not seen for a month
            del self.marks[k]
        if stale_marks:
            self.save_marks()
        for k, v in list(self.icons.items()):
            if k in live:
                v["ts_ms"] = now  # in memory only; saved with the next change
            elif now - v.get("ts_ms", 0) > 30 * 86400 * 1000:
                del self.icons[k]

    def publish(self):
        if not self.dirty:
            return
        self.dirty = False
        items = sorted(self.sessions.values(),
                       key=lambda s: (STATE_ORDER.get(s.state, 9), not s.unseen, -s.state_since_ms))
        counts = {k: 0 for k in STATE_ORDER}
        for s in items:
            counts[s.state] = counts.get(s.state, 0) + 1
        sessions = [s.to_json((self.marks.get(s.id) or {}).get("text"), s.id == self.focused,
                              (self.icons.get(s.id) or {}).get("name"))
                    for s in items]
        counts["unseen"] = sum(1 for s in items if s.unseen)
        counts["marked"] = sum(1 for j in sessions if j["mark"])
        doc = {"version": 1, "updated_ms": now_ms(), "counts": counts, "sessions": sessions}
        text = " ".join(f"{GLYPH[k]}{counts[k]}" for k in ("waiting", "working", "idle") if counts[k])
        write_atomic(os.path.join(OUT_DIR, "sessions.json"),
                     json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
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


def proc_env(pid):
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            raw = f.read().split(b"\0")
    except OSError:
        return {}
    env = dict(kv.decode(errors="replace").split("=", 1) for kv in raw if b"=" in kv)
    return {k: env[k] for k in WINDOW_ENV if env.get(k)}


def fmt_age(seconds):
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    return f"{s // 3600}h{(s % 3600) // 60:02d}m"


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


def cmd_daemon():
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
                except Exception as e:  # one bad event must not kill the daemon
                    log(f"bad event: {e!r}")
            d.publish()
        if time.monotonic() >= next_tick:
            d.tick()
            d.publish()
            next_tick = time.monotonic() + TICK_S


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "hook":
        return cmd_hook()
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

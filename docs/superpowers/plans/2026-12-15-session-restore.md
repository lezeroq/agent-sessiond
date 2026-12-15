# Session Backup and Restore Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rolling backups of open Claude sessions and their i3 workspaces, plus a bar chip and a rofi list that bring them back after a reboot or X crash.

**Architecture:** The daemon gains one published field (`launch_cwd`). Everything else lives in the i3 adapter (`adapters/i3/agent-sessions-i3`): the focus watcher samples state every 10 s and writes backups to `$STATE_DIR/backups/`; `blocks` adds a `↻ N` chip; `save` and `restore` commands are reachable from the chip, the agents list and a keybinding.

**Tech Stack:** Python 3 standard library only (`unittest` for tests), i3 IPC via `i3-msg`, rofi, alacritty.

**Spec:** `docs/superpowers/specs/2026-12-15-session-restore-design.md` (read it before starting; this plan does not repeat its reasoning).

## Global Constraints

- Standard library only; no new dependencies, no pytest.
- Tests: `python3 -m unittest discover -s tests -v` from the repo root. Lint: `ruff check .` (config in `ruff.toml` already covers the adapter).
- The adapter runs as `python3 -I adapters/i3/agent-sessions-i3 …`, so it cannot import sibling modules: all new adapter code stays in that one file, in new sections (`# --- settings`, `# --- backups`, `# --- restore`).
- Module-level paths are read from the environment at import; tests load a fresh module per test with every path pointed at a temp sandbox (Task 1's `tests/support.py`). New code reads module globals at call time so this works.
- Pinned values: sample every `10` s; a state must hold `30_000` ms; at least `60_000` ms between automatic backups; keep `10` backups (`AGENT_SESSIONS_BACKUPS`); wait `15` s for a restored window; a launched session counts as running for `120_000` ms.
- Paths: backups in `$STATE_DIR/backups/YYYYmmdd-HHMMSS[-manual].json`; dismissal in `$STATE_DIR/dismissed`; recently launched ids in `$STATE_DIR/launched.json`; restore lock `$STATE_DIR/restore.lock`. `$STATE_DIR` resolves exactly as in the daemon.
- Desktop id: `f"{boot_id}:{i3_pid}:{i3_start_time}"`.
- `blocks` runs every second from the bar and must always print valid JSON; the hook path in the daemon (`cmd_hook`) is not touched.
- Commit to `main`, one commit per task, only with tests and lint green. Every commit message ends with a blank line and `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **Restore pressed twice** (double click, chip then menu row) before the daemon sees the new processes: must not start a second `claude` on the same session. Pinned by `test_second_restore_does_not_relaunch` (Task 6).
2. **Two sessions with the same title and no `WINDOWID`** (title fallback): each window is matched to one session, not both to the first. Pinned by `test_same_title_windows_go_to_different_sessions` (Task 3).
3. **i3 unreachable** while the bar refreshes or the watcher samples: no chip, no crash, valid JSON. Pinned by `test_blocks_without_i3_has_no_chip` (Task 4) and `test_desktop_id_none_without_i3` (Task 2).
4. **Workspace names with spaces or quotes** (`3: "web"`): the i3 move command stays one valid argument. Pinned by `test_quotes_in_workspace_names` (Task 6).
5. **Launch folders with spaces**: stay one argv word for the terminal. Pinned by `test_default_template` (Task 6).

---

### Task 0: Baseline (done by the coordinator)

Work happens directly on `main` (the user's choice: no branch). Already done before execution starts:

- [x] The user's pending edits committed on their own (`e381a4e`).
- [x] The spec and this plan committed.
- [x] `ruff check .` passes on the baseline.

Each later task commits to `main` once its tests and lint pass; never commit a red state.

---

### Task 1: Test harness and `launch_cwd` in the daemon

**Files:**
- Create: `tests/support.py`, `tests/test_daemon_launch_cwd.py`
- Modify: `agent_sessiond.py` (`Session.__init__`, `Session.PERSIST`, `Session.to_json`, `Daemon.session_for`, `Daemon.discover`)
- Modify: `README.md` (data contract: add `launch_cwd` after `cwd`)

**Interfaces:**
- Produces: `tests/support.py` with `REPO`, `load(path, name)`, `write_json(path, obj)`, `fake_session(...)`, `entry(...)`, `fake_tree(...)`, and `class Sandbox(unittest.TestCase)` with attributes `root, out_dir, state_dir, claude_dir, config_dir` and methods `adapter()` / `daemon()` returning freshly loaded modules.
- Produces: `sessions.json` entries carry `"launch_cwd": str | None`.

- [ ] **Step 1: Write `tests/support.py`**

```python
"""Test helpers: load the daemon or the adapter with every path in a temp sandbox."""
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(path, name):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f)


def fake_session(sid, title, wid=None, cwd="/w", launch_cwd="/launch", icon="owl"):
    """One sessions.json entry with the fields the adapter reads."""
    return {"id": sid, "title": title, "project": os.path.basename(cwd), "cwd": cwd,
            "launch_cwd": launch_cwd, "icon": {"name": icon, "glyph": "x"},
            "state": "idle", "state_since_ms": 0, "window": {"x11_window_id": wid}}


def entry(sid, workspace="1", output="eDP-1"):
    """One backup entry."""
    return {"id": sid, "cwd": "/w", "title": sid, "project": "w", "icon": None,
            "workspace": workspace, "output": output}


def fake_tree(*outputs):
    """outputs: (name, [(workspace, [(con_id, x11_window_id, title), ...]), ...])."""
    return {"nodes": [{"name": "__i3", "nodes": []}] + [
        {"name": out, "type": "output", "nodes": [{"type": "con", "name": "content", "nodes": [
            {"type": "workspace", "name": ws, "nodes": [
                {"id": cid, "window": wid, "name": title, "nodes": []} for cid, wid, title in wins]}
            for ws, wins in workspaces]}]}
        for out, workspaces in outputs]}


class Sandbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.out_dir, self.state_dir, self.claude_dir, self.config_dir, xdg = (
            os.path.join(self.root, d) for d in ("run", "state", "claude", "config", "xdg"))
        env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_SESSIONS_")}
        env.update(AGENT_SESSIOND_DIR=self.out_dir, AGENT_SESSIOND_STATE_DIR=self.state_dir,
                   CLAUDE_CONFIG_DIR=self.claude_dir, XDG_CONFIG_HOME=self.config_dir,
                   XDG_RUNTIME_DIR=xdg, AGENT_SESSIOND_NOTIFY="0",
                   I3SOCK=f"/nonexistent/i3/ipc-socket.{os.getpid()}")
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def adapter(self):
        return load(os.path.join(REPO, "adapters", "i3", "agent-sessions-i3"), "agent_sessions_i3")

    def daemon(self):
        return load(os.path.join(REPO, "agent_sessiond.py"), "agent_sessiond")
```

(The fake `I3SOCK` ends in the test process's own pid, so `desktop_id()` is deterministic in tests.)

- [ ] **Step 2: Write the failing tests** in `tests/test_daemon_launch_cwd.py` (class `LaunchCwdTest(Sandbox)`):

```python
def test_first_hook_cwd_becomes_launch_cwd(self):
    d = self.daemon().Daemon()
    d.apply({"event": "SessionStart", "session_id": "s1", "cwd": "/a"})
    d.apply({"event": "PreToolUse", "session_id": "s1", "cwd": "/a/sub"})
    s = d.sessions["s1"]
    self.assertEqual((s.cwd, s.launch_cwd), ("/a/sub", "/a"))

def test_claude_record_cwd_wins(self):
    m = self.daemon()
    d = m.Daemon()
    pid, start = os.getpid(), m.proc_stat(os.getpid())[2]
    d.apply({"event": "PreToolUse", "session_id": "s1", "cwd": "/a/sub", "pid": pid, "pid_start": start})
    write_json(os.path.join(self.claude_dir, "sessions", f"{pid}.json"),
               {"pid": pid, "sessionId": "s1", "cwd": "/launch", "procStart": str(start)})
    d.discover()
    self.assertEqual(d.sessions["s1"].launch_cwd, "/launch")

def test_launch_cwd_published_and_survives_restart(self):
    m = self.daemon()
    pid, start = os.getpid(), m.proc_stat(os.getpid())[2]
    d = m.Daemon()
    d.apply({"event": "SessionStart", "session_id": "s1", "cwd": "/a", "pid": pid, "pid_start": start})
    d.publish()
    with open(os.path.join(self.out_dir, "sessions.json")) as f:
        self.assertEqual(json.load(f)["sessions"][0]["launch_cwd"], "/a")
    self.assertEqual(m.Daemon().sessions["s1"].launch_cwd, "/a")
```

- [ ] **Step 3: Run them to see them fail**

Run: `python3 -m unittest discover -s tests -v`
Expected: 3 errors/failures, `AttributeError: 'Session' object has no attribute 'launch_cwd'` (or `KeyError: 'launch_cwd'`).

- [ ] **Step 4: Implement**

In `agent_sessiond.py`: `Session.__init__` sets `self.launch_cwd = None`; add `"launch_cwd"` to `Session.PERSIST`; `to_json` emits `"launch_cwd": self.launch_cwd` right after `"cwd"`. In `Daemon.session_for`, after copying `cwd`: if the event has a `cwd` and `s.launch_cwd` is unset, set it. In `Daemon.discover`, for every live record: if `rec.get("cwd")`, set `s.launch_cwd = rec["cwd"]` (the record always wins). In `README.md`'s data contract add `"launch_cwd": "/home/me/src",  // folder the claude process started in (resume runs here); null if unknown` after `cwd`.

- [ ] **Step 5: Run the tests and lint**

Run: `python3 -m unittest discover -s tests -v && ruff check .`
Expected: `OK` (3 tests), `All checks passed!`

- [ ] **Step 6: Commit**

```bash
git add tests/support.py tests/test_daemon_launch_cwd.py agent_sessiond.py README.md
git commit -m "Publish each session's launch folder as launch_cwd"
```

---

### Task 2: Adapter settings and desktop id

**Files:**
- Modify: `adapters/i3/agent-sessions-i3` (new `# --- settings` section after the constants; `MAX_CHIPS`/`TITLE_LEN` switch to `setting()`)
- Test: `tests/test_adapter_settings.py`

**Interfaces:**
- Produces: module globals `STATE_DIR`, `BACKUP_DIR = STATE_DIR/backups`, `ENV_FILE = ($XDG_CONFIG_HOME or ~/.config)/agent-sessiond.env`.
- Produces: `read_env_file(path: str) -> dict[str, str]`; `setting(name: str, default: str) -> str` (environment, then `ENV_FILE`, then default; the file is parsed once per process); `i3_pid_from_socket(path: str) -> int | None`; `desktop_id() -> str | None`.

- [ ] **Step 1: Write the failing tests** (`class SettingsTest(Sandbox)`):

```python
def test_env_file_values_and_quotes(self):
    os.makedirs(self.config_dir)
    with open(os.path.join(self.config_dir, "agent-sessiond.env"), "w") as f:
        f.write('# comment\nAGENT_SESSIONS_BACKUPS=7\n'
                'AGENT_SESSIONS_RESTORE_CMD="env X=1 alacritty -e {shell}"\nnot a setting\n')
    a = self.adapter()
    self.assertEqual(a.setting("AGENT_SESSIONS_BACKUPS", "10"), "7")
    self.assertEqual(a.setting("AGENT_SESSIONS_RESTORE_CMD", ""), "env X=1 alacritty -e {shell}")
    self.assertEqual(a.setting("AGENT_SESSIONS_NOPE", "dflt"), "dflt")

def test_environment_wins_over_file(self):
    os.makedirs(self.config_dir)
    with open(os.path.join(self.config_dir, "agent-sessiond.env"), "w") as f:
        f.write("AGENT_SESSIONS_BACKUPS=7\n")
    os.environ["AGENT_SESSIONS_BACKUPS"] = "3"
    self.assertEqual(self.adapter().setting("AGENT_SESSIONS_BACKUPS", "10"), "3")

def test_i3_pid_from_socket(self):
    a = self.adapter()
    self.assertEqual(a.i3_pid_from_socket("/run/user/1000/i3/ipc-socket.7003"), 7003)
    self.assertIsNone(a.i3_pid_from_socket("/tmp/whatever"))

def test_desktop_id_from_i3sock(self):
    pid = os.getpid()
    with open("/proc/sys/kernel/random/boot_id") as f:
        boot = f.read().strip()
    with open(f"/proc/{pid}/stat") as f:
        start = f.read().rsplit(")", 1)[1].split()[19]
    self.assertEqual(self.adapter().desktop_id(), f"{boot}:{pid}:{start}")

def test_desktop_id_none_without_i3(self):
    del os.environ["I3SOCK"]
    a = self.adapter()
    a.run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
    self.assertIsNone(a.desktop_id())
```

- [ ] **Step 2: Run to see them fail**

Run: `python3 -m unittest tests.test_adapter_settings -v`
Expected: `AttributeError: module 'agent_sessions_i3' has no attribute 'setting'` (and the others).

- [ ] **Step 3: Implement** in the adapter. `read_env_file`: skip blank and `#` lines and lines without `=` or whose key is not an identifier; the value is everything after the first `=`, stripped, with one pair of matching surrounding `'` or `"` removed; missing file gives `{}`. `desktop_id`: socket path from `$I3SOCK`, else `run(["i3", "--get-socketpath"]).stdout`, else the newest `$XDG_RUNTIME_DIR/i3/ipc-socket.*`; pid from its name; start time is field 22 of `/proc/<pid>/stat` (split after the last `)`; index 19 of the rest); `None` if any part is missing or the process is gone. `MAX_CHIPS = int(setting("AGENT_SESSIONS_MAX_CHIPS", "12"))`, likewise `TITLE_LEN`.

- [ ] **Step 4: Run tests and lint**

Run: `python3 -m unittest discover -s tests -v && ruff check .`
Expected: `OK`, `All checks passed!`

- [ ] **Step 5: Commit** `tests/test_adapter_settings.py` and the adapter: `"i3 adapter: read agent-sessiond.env, compute the desktop session id"`.

---

### Task 3: Backup storage

**Files:**
- Modify: `adapters/i3/agent-sessions-i3` (start the `# --- backups` section)
- Test: `tests/test_backups.py`

**Interfaces:**
- Consumes: `BACKUP_DIR`, `session_for_window`, `title_matches`, `leaves` (existing).
- Produces:
  - `snapshot(doc: dict, tree: dict) -> list[dict]`: entries `{id, cwd, title, project, icon, workspace, output}` in tree order (outputs, then workspaces, then windows; the `__i3` output, which holds the scratchpad, is skipped); `cwd` is `launch_cwd` or else `cwd`; `icon` is the icon name or `None`; each session is matched at most once; unmatched sessions follow with `workspace`/`output` `None`.
  - `state_key(entries: list[dict]) -> frozenset[tuple[str, str, str | None]]` over `(id, cwd, workspace)`.
  - `write_backup(entries: list[dict], kind: str, desktop: str, now_ms: int) -> str`: writes `{version: 1, saved_ms, desktop, kind, sessions}` to `BACKUP_DIR/<local time YYYYmmdd-HHMMSS>[-manual].json` through a temp file in the same dir, `fsync`, `os.replace`; returns the path.
  - `list_backups() -> list[tuple[str, dict]]`: newest first by `saved_ms`; skips files that do not parse or lack `saved_ms` (int) and `sessions` (list of dicts with a str `id`); missing dir gives `[]`.
  - `prune(keep: int, protected: set[str]) -> None`: sort `BACKUP_DIR/*.json` by name; delete every file that is neither among the newest `keep` names nor in `protected`; also delete leftover temp files.

- [ ] **Step 1: Write the failing tests** (`class SnapshotTest(Sandbox)` and `class StorageTest(Sandbox)`; `entry` comes from `tests/support.py`):

```python
def test_tree_order_workspace_output_and_launch_cwd(self):
    a = self.adapter()
    doc = {"sessions": [fake_session("s1", "one", wid=11),
                        fake_session("s2", "two", wid=22, cwd="/cur", launch_cwd=None),
                        fake_session("s3", "three")]}
    tree = fake_tree(("eDP-1", [("1", [(101, 22, "✳ two")])]), ("DP-1", [("5", [(102, 11, "✳ one")])]))
    snap = a.snapshot(doc, tree)
    self.assertEqual([(s["id"], s["workspace"], s["output"], s["cwd"]) for s in snap],
                     [("s2", "1", "eDP-1", "/cur"), ("s1", "5", "DP-1", "/launch"), ("s3", None, None, "/launch")])
    self.assertEqual(snap[1]["icon"], "owl")

def test_same_title_windows_go_to_different_sessions(self):
    a = self.adapter()
    doc = {"sessions": [fake_session("s1", "dup"), fake_session("s2", "dup")]}
    tree = fake_tree(("eDP-1", [("1", [(101, 1, "✳ dup")]), ("2", [(102, 2, "✳ dup")])]))
    self.assertEqual(sorted(s["workspace"] for s in a.snapshot(doc, tree)), ["1", "2"])

def test_title_change_keeps_state_key(self):
    a = self.adapter()
    self.assertEqual(a.state_key([entry("s1")]), a.state_key([{**entry("s1"), "title": "renamed"}]))

def test_write_then_list_newest_first_skipping_broken(self):
    a = self.adapter()
    a.write_backup([entry("s1")], "auto", "d1", 1_000_000)
    a.write_backup([entry("s1"), entry("s2")], "manual", "d1", 2_000_000)
    with open(os.path.join(a.BACKUP_DIR, "29991231-235959.json"), "w") as f:
        f.write('{"truncated')
    write_json(os.path.join(a.BACKUP_DIR, "29991231-235958.json"), {"saved_ms": 5, "sessions": "x"})
    got = a.list_backups()
    self.assertEqual([d["kind"] for _, d in got], ["manual", "auto"])
    self.assertTrue(got[0][0].endswith("-manual.json"))
    self.assertEqual(got[0][1]["desktop"], "d1")

def test_missing_backup_dir_lists_nothing(self):
    self.assertEqual(self.adapter().list_backups(), [])

def test_write_leaves_no_temp_files(self):
    a = self.adapter()
    a.write_backup([entry("s1")], "auto", "d1", 1_000_000)
    self.assertEqual(len(os.listdir(a.BACKUP_DIR)), 1)

def test_prune_keeps_newest_and_protected(self):
    a = self.adapter()
    paths = [a.write_backup([entry("s1")], "auto", "d1", 1_000_000 + i * 60_000) for i in range(12)]
    a.prune(10, {paths[0]})
    self.assertEqual(sorted(os.listdir(a.BACKUP_DIR)),
                     sorted(os.path.basename(p) for p in [paths[0], *paths[2:]]))
```

- [ ] **Step 2: Run to see them fail**

Run: `python3 -m unittest tests.test_backups -v`
Expected: `AttributeError: … has no attribute 'snapshot'` (and the others).

- [ ] **Step 3: Implement** the five functions with the signatures above. `snapshot` walks `tree["nodes"]` (outputs) → the `content` con → `type == "workspace"` nodes → `leaves(ws)`, and calls `session_for_window(leaf, remaining)`, removing each match from `remaining`.

- [ ] **Step 4: Run tests and lint**

Run: `python3 -m unittest discover -s tests -v && ruff check .`
Expected: `OK`, `All checks passed!`

- [ ] **Step 5: Commit** `tests/test_backups.py` and the adapter: `"i3 adapter: snapshot sessions per workspace and store rotating backups"`.

---

### Task 4: "Before restart" status, dismissal, rotation and the bar chip

**Files:**
- Modify: `adapters/i3/agent-sessions-i3` (`# --- backups` section; `cmd_blocks`)
- Test: `tests/test_restore_status.py`

**Interfaces:**
- Consumes: `list_backups`, `prune`, `desktop_id`, `setting` (Tasks 2–3).
- Produces:
  - `running_ids(doc: dict | None) -> set[str]`
  - `pre_restart(backups: list[tuple[str, dict]], desktop: str) -> list[tuple[str, dict]]`: backups whose `desktop` differs, newest first.
  - `missing(backup: dict, running: set[str]) -> list[dict]`: its entries whose id is not in `running`, in backup order.
  - `is_dismissed(desktop: str) -> bool`; `dismiss(desktop: str) -> None` (file `STATE_DIR/dismissed` holds the desktop id).
  - `chip_count(backups, running: set[str], desktop: str) -> int`: 0 if dismissed for `desktop` or no pre-restart backup; else `len(missing(newest pre-restart, running))`.
  - `rotate(desktop: str, running: set[str]) -> None`: `prune(int(setting("AGENT_SESSIONS_BACKUPS", "10")), protected)` where `protected` is the pre-restart paths when `chip_count(...) > 0`, else empty.
  - `cmd_blocks` appends `{"name": "agent_sessions", "instance": "restore", "markup": "pango", "full_text": '<span foreground="#FFB86C">↻ N</span>'}` after the session chips when the daemon's doc is present, `desktop_id()` is not `None` and `chip_count > 0`.

- [ ] **Step 1: Write the failing tests** (`class RestoreStatusTest(Sandbox)`; `setUp` loads `self.a`, sets `self.d = self.a.desktop_id()`):

```python
def test_chip_counts_newest_pre_restart_backup_minus_running(self):
    a = self.a
    a.write_backup([entry("s1"), entry("s2"), entry("s3")], "auto", "old", 1_000_000)
    a.write_backup([entry("s1")], "auto", self.d, 2_000_000)
    self.assertEqual(a.chip_count(a.list_backups(), {"s2"}, self.d), 2)

def test_no_chip_without_pre_restart_backup(self):
    self.a.write_backup([entry("s1")], "auto", self.d, 1_000_000)
    self.assertEqual(self.a.chip_count(self.a.list_backups(), set(), self.d), 0)

def test_dismiss_hides_chip_for_this_desktop_only(self):
    a = self.a
    a.write_backup([entry("s1")], "auto", "old", 1_000_000)
    a.dismiss("another-desktop")
    self.assertEqual(a.chip_count(a.list_backups(), set(), self.d), 1)
    a.dismiss(self.d)
    self.assertEqual(a.chip_count(a.list_backups(), set(), self.d), 0)

def test_rotation_protects_pre_restart_while_chip_shows(self):
    a = self.a
    for i in range(3):
        a.write_backup([entry("s1")], "auto", "old", 1_000_000 + i * 60_000)
    for i in range(10):
        a.write_backup([entry("s9")], "auto", self.d, 9_000_000 + i * 60_000)
    a.rotate(self.d, set())
    self.assertEqual(len(a.list_backups()), 13)
    a.dismiss(self.d)
    a.rotate(self.d, set())
    self.assertEqual({d["desktop"] for _, d in a.list_backups()}, {self.d})

def test_blocks_shows_restore_chip(self):
    write_json(os.path.join(self.out_dir, "sessions.json"), {"sessions": []})
    self.a.write_backup([entry("s1"), entry("s2")], "auto", "old", 1_000_000)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        self.a.cmd_blocks()
    last = json.loads(out.getvalue())[-1]
    self.assertEqual(last["instance"], "restore")
    self.assertIn("↻ 2", last["full_text"])

def test_blocks_without_i3_has_no_chip(self):
    os.environ["I3SOCK"] = "/nonexistent/no-pid-here"
    a = self.adapter()
    a.run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
    write_json(os.path.join(self.out_dir, "sessions.json"), {"sessions": []})
    a.write_backup([entry("s1")], "auto", "old", 1_000_000)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        a.cmd_blocks()
    self.assertNotIn("restore", [b.get("instance") for b in json.loads(out.getvalue())])
```

- [ ] **Step 2: Run to see them fail**

Run: `python3 -m unittest tests.test_restore_status -v`
Expected: `AttributeError: … has no attribute 'chip_count'` (and the others).

- [ ] **Step 3: Implement** the functions and the chip. In `cmd_blocks`, add the chip before the existing code that strips the separator from the last block, and give the session chips' last block its separator back when the chip follows (same `separator: False, separator_block_width: 14` style as the "more" chip).

- [ ] **Step 4: Run tests and lint**

Run: `python3 -m unittest discover -s tests -v && ruff check .`
Expected: `OK`, `All checks passed!`

- [ ] **Step 5: Commit** `tests/test_restore_status.py` and the adapter: `"i3 adapter: ↻ chip for sessions from before the restart"`.

---

### Task 5: Automatic backups in the watcher, and `save`

**Files:**
- Modify: `adapters/i3/agent-sessions-i3` (`# --- backups`; `cmd_watch`; `main`; module docstring usage lines for `save`)
- Test: `tests/test_autobackup.py`

**Interfaces:**
- Consumes: `snapshot`, `state_key`, `write_backup`, `list_backups`, `rotate`, `running_ids`, `desktop_id`, `load`, `i3`, `notify`.
- Produces:
  - `system_stopping() -> bool`: `systemctl is-system-running` printed `stopping`.
  - `class AutoBackup` with `__init__(self)` (its `last_auto_ms` starts at the newest `auto` backup's `saved_ms`, else 0) and `sample(self, doc: dict, tree: dict, desktop: str, now_ms: int, stopping=system_stopping) -> str | None` implementing spec rules 1–5 in this order: track when the current `state_key` was first seen; return `None` if there are no sessions, if the key equals the newest backup's key, if it has held < 30 000 ms, if < 60 000 ms since `last_auto_ms`, or if `stopping()`; otherwise write an `auto` backup, update `last_auto_ms`, `rotate(desktop, running_ids(doc))`, and return the path.
  - `current_state() -> tuple[dict | None, dict | None, str | None]`: `(load(), parsed get_tree or None, desktop_id())`.
  - `cmd_save() -> int`: manual backup now; `notify("no sessions to save")` and return 1 when the snapshot is empty (or i3/the daemon cannot be read); else write `manual`, rotate, `notify(f"saved {n} sessions")`, return 0.
  - `cmd_watch` starts a daemon thread running `AutoBackup().sample(...)` every 10 s from `current_state()`, skipping the round when any part is `None`, catching and logging any exception per round (stderr) so the thread never dies.
  - `main` handles `save`.

- [ ] **Step 1: Write the failing tests** (`class AutoBackupTest(Sandbox)`: `T0 = 1_800_000_000_000`; `setUp` builds `self.a`, `self.d = self.a.desktop_id()`, `self.doc` with `fake_session("s1", "one", wid=11)` and `fake_session("s2", "two", wid=22)`, `self.tree` with both on workspace `"1"` of `eDP-1`, `self.tree2` with `s2` moved to workspace `"2"`, `self.ab = self.a.AutoBackup()`, and `self.sample(t, doc=None, tree=None)` calling `self.ab.sample(doc or self.doc, tree or self.tree, self.d, t, stopping=lambda: False)`):

```python
def test_writes_after_state_holds_30s(self):
    self.assertIsNone(self.sample(self.T0))
    self.assertIsNone(self.sample(self.T0 + 29_999))
    self.assertIsNotNone(self.sample(self.T0 + 30_000))
    self.assertEqual(self.a.list_backups()[0][1]["kind"], "auto")

def test_nothing_without_sessions(self):
    empty = {"sessions": []}
    self.assertIsNone(self.sample(self.T0, doc=empty))
    self.assertIsNone(self.sample(self.T0 + 60_000, doc=empty))
    self.assertEqual(self.a.list_backups(), [])

def test_nothing_when_same_as_newest_backup(self):
    self.sample(self.T0)
    self.sample(self.T0 + 30_000)
    self.assertIsNone(self.sample(self.T0 + 200_000))
    self.assertEqual(len(self.a.list_backups()), 1)

def test_title_change_is_not_a_change(self):
    self.sample(self.T0)
    self.sample(self.T0 + 30_000)
    renamed = {"sessions": [{**self.doc["sessions"][0], "title": "new"}, self.doc["sessions"][1]]}
    self.assertIsNone(self.sample(self.T0 + 100_000, doc=renamed))

def test_at_least_60s_between_automatic_backups(self):
    self.sample(self.T0)
    self.sample(self.T0 + 30_000)
    self.assertIsNone(self.sample(self.T0 + 40_000, tree=self.tree2))
    self.assertIsNone(self.sample(self.T0 + 70_000, tree=self.tree2))
    self.assertIsNotNone(self.sample(self.T0 + 90_000, tree=self.tree2))

def test_skips_while_system_is_stopping(self):
    for t in (self.T0, self.T0 + 30_000):
        self.assertIsNone(self.ab.sample(self.doc, self.tree, self.d, t, stopping=lambda: True))

def test_save_writes_manual_backup(self):
    write_json(os.path.join(self.out_dir, "sessions.json"), self.doc)
    self.a.i3 = lambda *args: json.dumps(self.tree) if args == ("-t", "get_tree") else "[]"
    notes = []
    self.a.notify = notes.append
    self.assertEqual(self.a.cmd_save(), 0)
    self.assertEqual(self.a.list_backups()[0][1]["kind"], "manual")
    self.assertEqual(notes, ["saved 2 sessions"])

def test_save_without_sessions_writes_nothing(self):
    write_json(os.path.join(self.out_dir, "sessions.json"), {"sessions": []})
    self.a.i3 = lambda *args: json.dumps(self.tree)
    notes = []
    self.a.notify = notes.append
    self.assertEqual(self.a.cmd_save(), 1)
    self.assertEqual((self.a.list_backups(), notes), ([], ["no sessions to save"]))
```

- [ ] **Step 2: Run to see them fail**

Run: `python3 -m unittest tests.test_autobackup -v`
Expected: `AttributeError: … has no attribute 'AutoBackup'` (and `cmd_save`).

- [ ] **Step 3: Implement** `system_stopping`, `AutoBackup`, `current_state`, `cmd_save`, the watcher thread and the `save` command.

- [ ] **Step 4: Run tests and lint**

Run: `python3 -m unittest discover -s tests -v && ruff check .`
Expected: `OK`, `All checks passed!`

- [ ] **Step 5: Commit** `tests/test_autobackup.py` and the adapter: `"i3 adapter: automatic backups from the watcher, save command"`.

---

### Task 6: Restore: the list, launching, placement, routing

**Files:**
- Modify: `adapters/i3/agent-sessions-i3` (new `# --- restore` section; extract rofi/dmenu selection out of `cmd_pick`; `cmd_pick`/`cmd_focus` route instance `restore`; `main`; docstring usage for `restore`)
- Test: `tests/test_restore.py`

**Interfaces:**
- Consumes: everything from Tasks 2–5; `popup_placement`, `THEME`, `row` (existing).
- Produces:
  - `DEFAULT_RESTORE_CMD = "alacritty --class Alacritty,agent-{short} --working-directory {cwd} -e {shell} -ic 'claude --resume {id}; exec {shell}'"`
  - `choose(rows: list[str], plain: list[str], selected: int, prompt: str, at) -> int`: rofi with today's `cmd_pick` flags (markup rows, `\x1f` separator, `-eh 2`, theme, placement, mouse flags) when `shutil.which("rofi")`, else dmenu on `plain`; returns the chosen index or -1. `cmd_pick` is rewritten to use it, behavior unchanged.
  - `restore_command(template: str, session: dict, shell: str) -> list[str]`: `shlex.split(template)` first, then replace `{short}` (first 8 chars of the id), `{id}`, `{cwd}`, `{shell}` inside each word, so every value stays inside its word; raises `ValueError` unless the id matches `^[0-9a-fA-F-]{8,64}$`.
  - `ensure_folder(path: str) -> bool`: exists, or created with `os.makedirs`; `False` on `OSError`.
  - `placement_commands(con_id: int, session: dict, existing_ws: set[str], active_outputs: set[str]) -> list[str]`: `[]` when `workspace` is `None`; else `[con_id=N] move container to workspace "<ws>"`, plus `[con_id=N] move workspace to output "<output>"` when the workspace is not in `existing_ws` and the output is in `active_outputs`; names are double-quoted with `\` and `"` backslash-escaped.
  - `launch_and_place(sessions: list[dict]) -> list[str]`: returns problem descriptions. Reads existing workspaces and active outputs, starts `i3-msg -t subscribe -m '["window"]'` before launching, then for each session: `ensure_folder` (else problem "<title>: cannot create <cwd>", skip), `subprocess.Popen(restore_command(setting("AGENT_SESSIONS_RESTORE_CMD", DEFAULT_RESTORE_CMD), s, os.environ.get("SHELL") or "/bin/sh"), cwd=…, start_new_session=True, stdin/stdout/stderr=DEVNULL)`. Reads `new` window events (selectors, 15 s deadline) and runs `placement_commands` for windows whose `window_properties.instance` is `agent-<short>`; windows not seen by the deadline become problems ("<title>: window not placed").
  - `recently_launched(now_ms: int) -> set[str]` and `note_launched(ids: list[str], now_ms: int) -> None` over `STATE_DIR/launched.json` (ids launched within the last 120 000 ms).
  - `backup_row(doc: dict, desktop: str, markup: bool, now: float | None = None) -> str`: headline `"<when>  ·  <n> session(s)[  ·  manual][  ·  before restart]"`, where `<when>` is `%H:%M` today and `%b %d %H:%M` otherwise, plus (markup) a second line with the titles joined by `", "` cut by `short(…, 90)`; plain is the headline only.
  - `cmd_restore(at=None) -> int`: takes `STATE_DIR/restore.lock` with `fcntl.flock(LOCK_EX | LOCK_NB)` (busy: `notify("restore already in progress")`, return 1); no backups: `notify("no backups yet")`, return 1. Rows: every backup, then `✕  Dismiss` when `chip_count > 0`; preselect the newest pre-restart backup's row, else 0. A chosen backup: `todo = missing(doc, running_ids(load()) | recently_launched(now))`; empty: `notify("all sessions in that backup are already running")`, return 0; otherwise `note_launched`, dismiss when the backup is pre-restart, `problems = launch_and_place(todo)`, `notify(f"restored {len(todo)} sessions" + "".join("\n" + p for p in problems))`. Dismiss row: `dismiss(desktop)`.
  - `cmd_pick("restore", at)` and `cmd_focus("restore")` call `cmd_restore(at)` / `cmd_restore()`; `main` handles `restore [--at X,Y]` with the same `--at` parsing as `pick` (move it into a helper).

- [ ] **Step 1: Write the failing tests**:

```python
class RestoreCommandTest(Sandbox):
    def test_default_template(self):
        a = self.adapter()
        s = {"id": "4277ad37-d337-44ae-933e-c9badd59cfd8", "cwd": "/home/me/my dir"}
        self.assertEqual(a.restore_command(a.DEFAULT_RESTORE_CMD, s, "/bin/bash"), [
            "alacritty", "--class", "Alacritty,agent-4277ad37", "--working-directory", "/home/me/my dir",
            "-e", "/bin/bash", "-ic", "claude --resume 4277ad37-d337-44ae-933e-c9badd59cfd8; exec /bin/bash"])

    def test_env_prefix_template(self):
        a = self.adapter()
        cmd = a.restore_command("env WINIT_X11_SCALE_FACTOR=1 alacritty -e claude --resume {id}",
                                {"id": "4277ad37-d337", "cwd": "/w"}, "/bin/bash")
        self.assertEqual(cmd[:3], ["env", "WINIT_X11_SCALE_FACTOR=1", "alacritty"])

    def test_rejects_non_uuid_id(self):
        a = self.adapter()
        with self.assertRaises(ValueError):
            a.restore_command(a.DEFAULT_RESTORE_CMD, {"id": "x; rm -rf ~", "cwd": "/w"}, "/bin/sh")

    def test_ensure_folder_creates_missing(self):
        path = os.path.join(self.root, "gone", "deeper")
        self.assertTrue(self.adapter().ensure_folder(path))
        self.assertTrue(os.path.isdir(path))


class PlacementTest(Sandbox):
    def test_move_to_existing_workspace(self):
        self.assertEqual(self.adapter().placement_commands(7, {"workspace": "5", "output": "DP-1"}, {"5"}, {"DP-1"}),
                         ['[con_id=7] move container to workspace "5"'])

    def test_new_workspace_goes_to_recorded_output(self):
        self.assertEqual(self.adapter().placement_commands(7, {"workspace": "5", "output": "DP-1"}, set(), {"DP-1"}),
                         ['[con_id=7] move container to workspace "5"', '[con_id=7] move workspace to output "DP-1"'])

    def test_disconnected_output_is_ignored(self):
        self.assertEqual(len(self.adapter().placement_commands(7, {"workspace": "5", "output": "DP-1"}, set(), {"eDP-1"})), 1)

    def test_no_workspace_stays_put(self):
        self.assertEqual(self.adapter().placement_commands(7, {"workspace": None, "output": None}, set(), set()), [])

    def test_quotes_in_workspace_names(self):
        self.assertEqual(self.adapter().placement_commands(7, {"workspace": '3: "web"', "output": None}, {'3: "web"'}, set()),
                         ['[con_id=7] move container to workspace "3: \\"web\\""'])


class RestoreFlowTest(Sandbox):
    def setUp(self):
        super().setUp()
        a = self.a = self.adapter()
        self.d = a.desktop_id()
        write_json(os.path.join(self.out_dir, "sessions.json"), {"sessions": [fake_session("s2", "two")]})
        a.write_backup([entry("s1"), entry("s2"), entry("s3")], "auto", "old", 1_000_000)
        a.write_backup([entry("s2")], "auto", self.d, 2_000_000)
        self.launched, self.notes, self.pick, self.rofi = [], [], "", None
        a.launch_and_place = lambda ss: self.launched.extend(s["id"] for s in ss) or []
        a.notify = self.notes.append
        which = mock.patch.object(a.shutil, "which", lambda name: "/usr/bin/" + name)
        which.start()
        self.addCleanup(which.stop)
        a.popup_placement = lambda at: []

        def fake_run(cmd, **kw):
            self.rofi = (cmd, kw)
            return subprocess.CompletedProcess(cmd, 0, stdout=self.pick, stderr="")
        a.run = fake_run

    def test_preselects_newest_pre_restart_backup(self):
        self.a.cmd_restore()
        cmd = self.rofi[0]
        self.assertEqual(cmd[cmd.index("-selected-row") + 1], "1")

    def test_restores_missing_sessions_and_dismisses(self):
        self.pick = "1"
        self.assertEqual(self.a.cmd_restore(), 0)
        self.assertEqual(self.launched, ["s1", "s3"])
        self.assertTrue(self.a.is_dismissed(self.d))
        self.assertEqual(self.notes[-1], "restored 2 sessions")

    def test_second_restore_does_not_relaunch(self):
        self.pick = "1"
        self.a.cmd_restore()
        self.a.cmd_restore()
        self.assertEqual(self.launched, ["s1", "s3"])
        self.assertEqual(self.notes[-1], "all sessions in that backup are already running")

    def test_dismiss_row(self):
        self.pick = "2"
        self.a.cmd_restore()
        self.assertEqual((self.launched, self.a.is_dismissed(self.d)), ([], True))

    def test_no_backups(self):
        shutil.rmtree(self.a.BACKUP_DIR)
        self.assertEqual(self.a.cmd_restore(), 1)
        self.assertEqual(self.notes, ["no backups yet"])

    def test_chip_clicks_open_restore(self):
        calls = []
        self.a.cmd_restore = lambda at=None: calls.append(at) or 0
        self.a.cmd_pick("restore", (10, 20))
        self.a.cmd_focus("restore")
        self.assertEqual(calls, [(10, 20), None])
```

- [ ] **Step 2: Run to see them fail**

Run: `python3 -m unittest tests.test_restore -v`
Expected: `AttributeError: … has no attribute 'restore_command'` (and the others).

- [ ] **Step 3: Implement** the functions above; extract `choose` from `cmd_pick` first and re-run the whole suite before adding the rest.

- [ ] **Step 4: Run tests and lint**

Run: `python3 -m unittest discover -s tests -v && ruff check .`
Expected: `OK`, `All checks passed!`

- [ ] **Step 5: Commit** `tests/` and the adapter: `"i3 adapter: restore sessions from a backup onto their workspaces"`.

---

### Task 7: Agents-list rows, docs, the user's setup, end-to-end check

**Files:**
- Modify: `adapters/i3/agent-sessions-i3` (`cmd_pick`)
- Modify: `README.md`, `config/agent-sessiond.env.example`, `examples/i3/i3-config.snippet`
- Test: `tests/test_pick_actions.py`
- Outside the repo, only with the user's OK at this step: `~/.config/agent-sessiond.env`, `~/.config/i3/config`

**Interfaces:**
- Consumes: `choose`, `cmd_save`, `cmd_restore`, `list_backups`, `chip_count`, `running_ids`, `desktop_id`, `age`.
- Produces: `cmd_pick` lists the sessions, then two action rows: `"\U000f0193  Save sessions now"` with detail `last backup <age> ago` (or `no backups yet`), and `"↻  Restore sessions…"` with detail `<n> from before restart` when `chip_count > 0`, else `<k> backups` (or `no backups yet`). Index `len(sessions)` runs `cmd_save()`, `len(sessions) + 1` runs `cmd_restore(at)`. It opens even with no sessions (the "no running agent sessions" notification goes).

- [ ] **Step 1: Write the failing tests** (`class PickActionsTest(Sandbox)`, with the same `fake_run` / `which` / `popup_placement` stubs as `RestoreFlowTest`):

```python
def rows(self):
    return self.rofi[1]["input"].split("\x1f")

def test_rows_end_with_save_and_restore(self):
    write_json(os.path.join(self.out_dir, "sessions.json"), {"sessions": [fake_session("s1", "one")]})
    self.a.cmd_pick()
    rows = self.rows()
    self.assertEqual(len(rows), 3)
    self.assertIn("Save sessions now", rows[1])
    self.assertIn("Restore sessions…", rows[2])

def test_opens_without_sessions(self):
    write_json(os.path.join(self.out_dir, "sessions.json"), {"sessions": []})
    self.a.cmd_pick()
    self.assertEqual(len(self.rows()), 2)

def test_action_rows_dispatch(self):
    write_json(os.path.join(self.out_dir, "sessions.json"), {"sessions": [fake_session("s1", "one")]})
    calls = []
    self.a.cmd_save = lambda: calls.append("save") or 0
    self.a.cmd_restore = lambda at=None: calls.append(("restore", at)) or 0
    self.pick = "1"
    self.a.cmd_pick(at=(5, 6))
    self.pick = "2"
    self.a.cmd_pick(at=(5, 6))
    self.assertEqual(calls, ["save", ("restore", (5, 6))])
```

- [ ] **Step 2: Run to see them fail**

Run: `python3 -m unittest tests.test_pick_actions -v`
Expected: failures (`len(rows) == 1`, notify path taken without sessions).

- [ ] **Step 3: Implement** the rows in `cmd_pick`.

- [ ] **Step 4: Docs**: README gets a "Backup and restore" section (what is saved and when, where the files live, the 10-backup rule and its exception, the ↻ chip, the two list rows, `$mod+Shift+z`, that restore runs `claude --resume` without the original flags), two rows in "i3 controls", two rows in the configuration table (`AGENT_SESSIONS_RESTORE_CMD`, `AGENT_SESSIONS_BACKUPS`), `tests/` in "Layout" with the test command. `config/agent-sessiond.env.example` gets both keys, commented out, with the default template. `examples/i3/i3-config.snippet` gets `bindsym $mod+Shift+z exec --no-startup-id ~/workspace/agent-sessiond/adapters/i3/agent-sessions-i3 restore` (`$mod+Shift+c` is i3's default `reload`). Update the adapter's docstring with `save` and `restore [--at X,Y]`.

- [ ] **Step 5: Run tests and lint**

Run: `python3 -m unittest discover -s tests -v && ruff check .`
Expected: `OK`, `All checks passed!`

- [ ] **Step 6: Commit** the adapter, `tests/test_pick_actions.py`, README, env example and snippet: `"i3 adapter: save/restore rows in the agents list; document backup and restore"`.

- [ ] **Step 7: The user's setup (ask first)**: with the user's OK, append to `~/.config/agent-sessiond.env`:

```
AGENT_SESSIONS_RESTORE_CMD=env WINIT_X11_SCALE_FACTOR=1 alacritty --class Alacritty,agent-{short} --working-directory {cwd} -e {shell} -ic 'claude --resume {id}; exec {shell}'
```

and add the `$mod+Shift+z` line to `~/.config/i3/config` next to the existing `$mod+c`/`$mod+z` lines. Then `systemctl --user restart agent-sessions-i3.service` and `i3-msg reload`.

- [ ] **Step 8: End-to-end check on the real desktop** (the user runs the parts that touch their windows):
  1. `adapters/i3/agent-sessions-i3 save` → notification "saved N sessions"; `ls ~/.local/state/agent-sessiond/backups/` shows one `-manual.json`.
  2. Within 2 minutes of moving one Claude window to another workspace, a new automatic backup appears (`journalctl --user -u agent-sessions-i3` shows no errors).
  3. Simulate a restart: copy the newest backup to a new name one minute newer, change its `desktop` to `"test"`, and keep only one session in it: a throwaway session started in `/tmp/restore-test` on workspace 9 and then exited with `/exit`. The bar shows `↻ 1`.
  4. Click the chip, press Enter on the preselected row → a terminal opens on workspace 9 running `claude --resume`, the view does not leave the current workspace, the chip disappears, and the notification says "restored 1 sessions".
  5. Delete the test backup file.

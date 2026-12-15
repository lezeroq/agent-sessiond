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

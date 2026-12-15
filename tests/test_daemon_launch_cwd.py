import json
import os
import unittest

from support import Sandbox, write_json


class LaunchCwdTest(Sandbox):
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


if __name__ == "__main__":
    unittest.main()

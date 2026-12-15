import os
import subprocess
import unittest
from unittest import mock

from support import Sandbox, fake_session, write_json


class PickActionsTest(Sandbox):
    def setUp(self):
        super().setUp()
        a = self.a = self.adapter()
        self.notes, self.pick, self.rofi = [], "", None
        a.notify = self.notes.append
        which = mock.patch.object(a.shutil, "which", lambda name: "/usr/bin/" + name)
        which.start()
        self.addCleanup(which.stop)
        a.popup_placement = lambda at: []

        def fake_run(cmd, **kw):
            self.rofi = (cmd, kw)
            return subprocess.CompletedProcess(cmd, 0, stdout=self.pick, stderr="")
        a.run = fake_run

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


if __name__ == "__main__":
    unittest.main()

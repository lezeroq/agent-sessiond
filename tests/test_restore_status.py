import contextlib
import io
import json
import os
import subprocess
import unittest

from support import Sandbox, entry, write_json


class RestoreStatusTest(Sandbox):
    def setUp(self):
        super().setUp()
        self.a = self.adapter()
        self.d = self.a.desktop_id()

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

    def test_rotation_protects_only_the_last_restart(self):
        a = self.a
        for n, desktop in enumerate(["A", "B", self.d]):
            for i in range(10):
                a.write_backup([entry("s1")], "auto", desktop, (n + 1) * 10_000_000 + i * 60_000)
        a.rotate(self.d, set())
        self.assertEqual({d["desktop"] for _, d in a.list_backups()}, {"B", self.d})
        self.assertEqual(len(a.list_backups()), 20)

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


if __name__ == "__main__":
    unittest.main()

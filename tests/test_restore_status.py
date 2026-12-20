import contextlib
import io
import json
import os
import socket
import subprocess
import unittest

from support import Sandbox, entry, fake_session, write_json


class RestoreStatusTest(Sandbox):
    def setUp(self):
        super().setUp()
        self.a = self.adapter()
        self.a.daemon_alive = lambda: True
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
        a.daemon_alive = lambda: True
        a.run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
        write_json(os.path.join(self.out_dir, "sessions.json"), {"sessions": []})
        a.write_backup([entry("s1")], "auto", "old", 1_000_000)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            a.cmd_blocks()
        self.assertNotIn("restore", [b.get("instance") for b in json.loads(out.getvalue())])

    def blocks(self, sessions):
        write_json(os.path.join(self.out_dir, "sessions.json"), {"sessions": sessions})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.a.cmd_blocks()
        return [b["instance"] for b in json.loads(out.getvalue())]

    def test_blocks_leave_out_headless_sessions(self):
        headless = {**fake_session("s1", "one"), "interactive": False}
        self.assertEqual(self.blocks([headless]), ["none"])
        self.assertEqual(self.blocks([headless, fake_session("s2", "two")]), ["s2"])

    def test_blocks_off_with_a_stale_file(self):
        write_json(os.path.join(self.out_dir, "sessions.json"), {"sessions": [fake_session("s1", "one")]})
        self.a.write_backup([entry("s1"), entry("s2")], "auto", "old", 1_000_000)
        self.a.daemon_alive = lambda: False  # sessions.json in /run outlives the daemon
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.a.cmd_blocks()
        blocks = json.loads(out.getvalue())
        self.assertEqual([b["instance"] for b in blocks], ["none"])
        self.assertIn("off", blocks[0]["full_text"])

    def test_daemon_alive_connects_to_the_socket(self):
        a = self.adapter()
        self.assertFalse(a.daemon_alive())
        os.makedirs(self.out_dir, exist_ok=True)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
            srv.bind(a.SOCK)
            srv.listen(1)
            self.assertTrue(a.daemon_alive())
        self.assertFalse(a.daemon_alive())  # the socket file is left, nobody listens


if __name__ == "__main__":
    unittest.main()

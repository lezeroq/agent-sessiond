import json
import os
import unittest

from support import Sandbox, fake_session, fake_tree, write_json


class AutoBackupTest(Sandbox):
    T0 = 1_800_000_000_000

    def setUp(self):
        super().setUp()
        self.a = self.adapter()
        self.d = self.a.desktop_id()
        self.doc = {"sessions": [fake_session("s1", "one", wid=11), fake_session("s2", "two", wid=22)]}
        self.tree = fake_tree(("eDP-1", [("1", [(101, 11, "✳ one"), (102, 22, "✳ two")])]))
        self.tree2 = fake_tree(("eDP-1", [("1", [(101, 11, "✳ one")]), ("2", [(102, 22, "✳ two")])]))
        self.ab = self.a.AutoBackup()

    def sample(self, t, doc=None, tree=None):
        return self.ab.sample(doc or self.doc, tree or self.tree, self.d, t, stopping=lambda: False)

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

    def future_backups(self):
        for i in range(10):
            self.a.write_backup([], "auto", self.d, self.T0 + 10**9 + i * 60_000)

    def test_save_keeps_its_backup_when_the_clock_went_back(self):
        self.future_backups()
        write_json(os.path.join(self.out_dir, "sessions.json"), self.doc)
        self.a.i3 = lambda *args: json.dumps(self.tree) if args == ("-t", "get_tree") else "[]"
        self.a.notify = lambda msg: None
        self.a.clock_ms = lambda: self.T0
        self.a.cmd_save()
        self.assertIn("manual", [b["kind"] for _, b in self.a.list_backups()])

    def test_automatic_backup_kept_when_the_clock_went_back(self):
        self.future_backups()
        self.sample(self.T0)
        path = self.sample(self.T0 + 30_000)
        self.assertTrue(path and os.path.exists(path))

    def test_save_without_sessions_writes_nothing(self):
        write_json(os.path.join(self.out_dir, "sessions.json"), {"sessions": []})
        self.a.i3 = lambda *args: json.dumps(self.tree)
        notes = []
        self.a.notify = notes.append
        self.assertEqual(self.a.cmd_save(), 1)
        self.assertEqual((self.a.list_backups(), notes), ([], ["no sessions to save"]))


if __name__ == "__main__":
    unittest.main()

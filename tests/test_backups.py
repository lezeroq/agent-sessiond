import os
import unittest

from support import Sandbox, entry, fake_session, fake_tree, write_json


class SnapshotTest(Sandbox):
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

    def test_window_id_match_beats_an_earlier_title_match(self):
        # Ledger ruling (Task 3): a WINDOWID match is never stolen by the title fallback.
        a = self.adapter()
        doc = {"sessions": [fake_session("b", "x", wid=22), fake_session("a", "x")]}
        tree = fake_tree(("eDP-1", [("1", [(101, 33, "✳ x")]), ("2", [(102, 22, "✳ x")])]))
        self.assertEqual({s["id"]: s["workspace"] for s in a.snapshot(doc, tree)}, {"a": "1", "b": "2"})

    def test_headless_sessions_are_not_backed_up(self):
        a = self.adapter()
        doc = {"sessions": [{**fake_session("s1", "one"), "interactive": False},
                            {**fake_session("s2", "two"), "interactive": None}, fake_session("s3", "three")]}
        self.assertEqual([s["id"] for s in a.snapshot(doc, fake_tree())], ["s2", "s3"])

    def test_title_change_keeps_state_key(self):
        a = self.adapter()
        self.assertEqual(a.state_key([entry("s1")]), a.state_key([{**entry("s1"), "title": "renamed"}]))


class StorageTest(Sandbox):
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

    def test_prune_orders_by_saved_ms_not_name(self):
        a = self.adapter()
        os.makedirs(a.BACKUP_DIR)
        for name, saved in [("20300101-000000", 1_000), ("20200101-000000", 3_000), ("20250101-000000", 2_000)]:
            write_json(os.path.join(a.BACKUP_DIR, name + ".json"),
                       {"version": 1, "saved_ms": saved, "desktop": "d1", "kind": "auto", "sessions": []})
        with open(os.path.join(a.BACKUP_DIR, "20990101-000000.json"), "w") as f:
            f.write("not json")  # broken files count as the oldest
        a.prune(2, set())
        self.assertEqual(sorted(os.listdir(a.BACKUP_DIR)), ["20200101-000000.json", "20250101-000000.json"])

    def test_backup_just_written_survives_a_clock_that_went_back(self):
        a = self.adapter()
        for i in range(10):
            a.write_backup([entry("s1")], "auto", "d1", 2_000_000_000_000 + i * 60_000)
        path = a.write_backup([entry("s1"), entry("s2")], "manual", "d1", 1_000_000_000_000)
        a.rotate("d1", {"s1", "s2"}, path)
        self.assertTrue(os.path.exists(path))
        self.assertEqual(len(a.list_backups()), 10)


if __name__ == "__main__":
    unittest.main()

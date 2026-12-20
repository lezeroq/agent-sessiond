import unittest

from support import Sandbox, fake_tree


def no_tree():
    raise AssertionError("the tree should not be read")


class FocusChangeTest(Sandbox):
    def setUp(self):
        super().setUp()
        self.a = self.adapter()
        self.tree = fake_tree(("eDP-1", [("1", [(101, 11, "✳ one")]), ("2", [])]))
        self.leaf = self.tree["nodes"][1]["nodes"][0]["nodes"][0]["nodes"][0]

    def test_empty_workspace_means_no_window(self):
        # i3 sends no window event when focus moves to an empty workspace.
        ev = {"change": "focus", "current": {"name": "2", "nodes": []}, "old": {"name": "1"}}
        self.assertEqual(self.a.focus_change(ev, lambda: self.tree), (True, None))

    def test_workspace_focus_reads_the_focused_window(self):
        self.leaf["focused"] = True
        ev = {"change": "focus", "current": {"name": "1"}, "old": {"name": "2"}}
        self.assertEqual(self.a.focus_change(ev, lambda: self.tree), (True, self.leaf))

    def test_window_events(self):
        con = {"id": 1, "window": 11, "focused": True}
        self.assertEqual(self.a.focus_change({"change": "focus", "container": con}, no_tree), (True, con))
        self.assertEqual(self.a.focus_change({"change": "title", "container": con}, no_tree), (True, con))
        unfocused = {**con, "focused": False}
        self.assertEqual(self.a.focus_change({"change": "title", "container": unfocused}, no_tree), (False, None))
        self.assertEqual(self.a.focus_change({"change": "new", "container": con}, no_tree), (False, None))
        self.assertEqual(self.a.focus_change({"change": "init", "current": {}}, no_tree), (False, None))


if __name__ == "__main__":
    unittest.main()

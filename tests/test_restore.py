import json
import os
import shutil
import subprocess
import unittest
from unittest import mock

from support import Sandbox, entry, fake_session, write_json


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

    def test_values_inside_a_shell_string_are_quoted(self):
        # Ledger ruling (Task 6): the spec wants {cwd}/{id} shell-quoted; inside a word that
        # another shell parses (it contains spaces), values are quoted, elsewhere kept as-is.
        a = self.adapter()
        cmd = a.restore_command("sh -c 'cd {cwd} && claude --resume {id}'",
                                {"id": "4277ad37-d337", "cwd": "/w/my dir"}, "/bin/sh")
        self.assertEqual(cmd, ["sh", "-c", "cd '/w/my dir' && claude --resume 4277ad37-d337"])

    def test_ensure_folder_creates_missing(self):
        path = os.path.join(self.root, "gone", "deeper")
        self.assertTrue(self.adapter().ensure_folder(path))
        self.assertTrue(os.path.isdir(path))


class PlacementTest(Sandbox):
    def test_move_to_existing_workspace(self):
        self.assertEqual(self.adapter().placement_commands(7, {"workspace": "5", "output": "DP-1"}, {"5"}, {"DP-1"}),
                         ['[con_id=7] move --no-auto-back-and-forth container to workspace "5"'])

    def test_new_workspace_goes_to_recorded_output(self):
        self.assertEqual(self.adapter().placement_commands(7, {"workspace": "5", "output": "DP-1"}, set(), {"DP-1"}),
                         ['[con_id=7] move --no-auto-back-and-forth container to workspace "5"', '[con_id=7] move workspace to output "DP-1"'])

    def test_disconnected_output_is_ignored(self):
        self.assertEqual(len(self.adapter().placement_commands(7, {"workspace": "5", "output": "DP-1"}, set(), {"eDP-1"})), 1)

    def test_no_workspace_stays_put(self):
        self.assertEqual(self.adapter().placement_commands(7, {"workspace": None, "output": None}, set(), set()), [])

    def test_quotes_in_workspace_names(self):
        self.assertEqual(self.adapter().placement_commands(7, {"workspace": '3: "web"', "output": None}, {'3: "web"'}, set()),
                         ['[con_id=7] move --no-auto-back-and-forth container to workspace "3: \\"web\\""'])


class FakeSubscriber:
    """Stands in for `i3-msg -t subscribe -m '["window"]'`: a real pipe with canned lines."""

    def __init__(self, events, eof=True):
        r, w = os.pipe()
        os.write(w, "".join(json.dumps(e) + "\n" for e in events).encode())
        if eof:
            os.close(w)
        else:
            self.w = w
        self.stdout = os.fdopen(r, "rb")

    def terminate(self):
        if hasattr(self, "w"):
            os.close(self.w)

    def wait(self, timeout=None):
        return 0


class LaunchTest(Sandbox):
    SID = "4277ad37-d337-44ae-933e-c9badd59cfd8"

    def setUp(self):
        super().setUp()
        a = self.a = self.adapter()
        a.SUBSCRIBE_SETTLE_S = 0
        a.WINDOW_WAIT_S = 0.3
        self.spawned, self.commands, self.tree = [], [], {"nodes": []}
        a.spawn = lambda cmd, cwd: self.spawned.append((cmd, cwd))

        def fake_i3(*args):
            if args == ("-t", "get_workspaces"):
                return json.dumps([{"name": "1"}])
            if args == ("-t", "get_outputs"):
                return json.dumps([{"name": "DP-1", "active": True}, {"name": "HDMI-1", "active": False}])
            if args == ("-t", "get_tree"):
                return json.dumps(self.tree)
            self.commands.append(args[0])
            return '[{"success":true}]'
        a.i3 = fake_i3
        self.folder = os.path.join(self.root, "proj")
        self.session = {**entry(self.SID, workspace="5", output="DP-1"), "cwd": self.folder}

    def new_window(self, con_id, sid):
        return {"change": "new", "container": {"id": con_id, "window_properties": {"instance": f"agent-{sid[:8]}"}}}

    def test_new_window_moves_to_its_workspace_and_output(self):
        other = {**entry("11112222-3333", workspace=None, output=None), "cwd": self.folder}
        self.a.subscribe_windows = lambda: FakeSubscriber([{"success": True}, self.new_window(42, self.SID)])
        self.assertEqual(self.a.launch_and_place([self.session, other]), ([self.SID, other["id"]], []))
        self.assertEqual([cwd for _, cwd in self.spawned], [self.folder, self.folder])
        self.assertTrue(os.path.isdir(self.folder))
        self.assertEqual(self.commands, ['[con_id=42] move --no-auto-back-and-forth container to workspace "5"',
                                         '[con_id=42] move workspace to output "DP-1"'])

    def test_window_that_never_shows_is_reported(self):
        self.a.subscribe_windows = lambda: FakeSubscriber([{"success": True}], eof=False)
        self.assertEqual(self.a.launch_and_place([self.session]), ([self.SID], [f"{self.SID}: window not placed"]))
        self.assertEqual(self.commands, [])

    def test_missed_event_is_caught_from_the_tree(self):
        self.a.subscribe_windows = lambda: FakeSubscriber([])
        self.tree = {"nodes": [{"id": 77, "window": 5, "nodes": [],
                                "window_properties": {"instance": f"agent-{self.SID[:8]}"}}]}
        self.assertEqual(self.a.launch_and_place([self.session]), ([self.SID], []))
        self.assertEqual(self.commands[0], '[con_id=77] move --no-auto-back-and-forth container to workspace "5"')

    def test_folder_that_cannot_be_created_is_skipped(self):
        blocker = os.path.join(self.root, "file")
        with open(blocker, "w"):
            pass
        bad = {**self.session, "cwd": os.path.join(blocker, "sub")}
        self.a.subscribe_windows = lambda: FakeSubscriber([])
        started, problems = self.a.launch_and_place([bad])
        self.assertEqual((self.spawned, started, len(problems)), ([], [], 1))
        self.assertIn("cannot create", problems[0])

    def test_terminal_that_fails_to_start_is_not_counted(self):
        def spawn(cmd, cwd):
            if "agent-11112222" in " ".join(cmd):
                raise OSError("no such terminal")
            self.spawned.append((cmd, cwd))
        self.a.spawn = spawn
        self.a.subscribe_windows = lambda: FakeSubscriber([self.new_window(42, self.SID)])
        broken = {**entry("11112222-3333", workspace="6"), "cwd": self.folder}
        started, problems = self.a.launch_and_place([self.session, broken])
        self.assertEqual(started, [self.SID])
        self.assertEqual(problems, ["11112222-3333: cannot start: no such terminal"])


class RestoreFlowTest(Sandbox):
    def setUp(self):
        super().setUp()
        a = self.a = self.adapter()
        self.d = a.desktop_id()
        write_json(os.path.join(self.out_dir, "sessions.json"), {"sessions": [fake_session("s2", "two")]})
        a.write_backup([entry("s1"), entry("s2"), entry("s3")], "auto", "old", 1_000_000)
        a.write_backup([entry("s2")], "auto", self.d, 2_000_000)
        self.launched, self.notes, self.pick, self.rofi, self.alive = [], [], "", None, True
        a.daemon_alive = lambda: self.alive
        a.launch_and_place = lambda ss: (self.launched.extend(s["id"] for s in ss) or [s["id"] for s in ss], [])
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

    def test_refuses_without_the_daemon(self):
        os.unlink(os.path.join(self.out_dir, "sessions.json"))
        self.pick = "1"
        self.assertEqual(self.a.cmd_restore(), 1)
        self.assertEqual((self.launched, self.rofi), ([], None))
        self.assertEqual(self.notes, ["agent-sessiond is not running"])

    def test_refuses_with_a_stale_file_when_the_daemon_is_stopped(self):
        self.alive = False  # sessions.json in /run outlives the daemon
        self.pick = "1"
        self.assertEqual(self.a.cmd_restore(), 1)
        self.assertEqual((self.launched, self.rofi), ([], None))
        self.assertEqual(self.notes, ["agent-sessiond is not running"])

    def test_refuses_when_the_daemon_stops_while_the_list_is_open(self):
        def pick_after_daemon_stops(cmd, **kw):
            os.unlink(os.path.join(self.out_dir, "sessions.json"))
            return subprocess.CompletedProcess(cmd, 0, stdout="1", stderr="")
        self.a.run = pick_after_daemon_stops
        self.assertEqual(self.a.cmd_restore(), 1)
        self.assertEqual((self.launched, self.notes), ([], ["agent-sessiond is not running"]))

    def test_refuses_when_the_daemon_stops_while_the_list_is_open_leaving_its_file(self):
        def pick_after_daemon_stops(cmd, **kw):
            self.alive = False
            return subprocess.CompletedProcess(cmd, 0, stdout="1", stderr="")
        self.a.run = pick_after_daemon_stops
        self.assertEqual(self.a.cmd_restore(), 1)
        self.assertEqual((self.launched, self.notes), ([], ["agent-sessiond is not running"]))

    def test_failed_start_can_be_retried_and_is_not_counted(self):
        self.a.launch_and_place = lambda ss: (["s1"], ["s3: cannot start: boom"])
        self.pick = "1"
        self.a.cmd_restore()
        self.assertEqual(self.notes[-1], "restored 1 of 2 sessions\ns3: cannot start: boom")
        self.assertEqual(self.a.recently_launched(self.a.clock_ms()), {"s1"})

    def test_chip_clicks_open_restore(self):
        calls = []
        self.a.cmd_restore = lambda at=None: calls.append(at) or 0
        self.a.cmd_pick("restore", (10, 20))
        self.a.cmd_focus("restore")
        self.assertEqual(calls, [(10, 20), None])


if __name__ == "__main__":
    unittest.main()

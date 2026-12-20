import os
import unittest

from support import Sandbox, write_json


class BadInputTest(Sandbox):
    def test_non_string_session_id_is_ignored(self):
        d = self.daemon().Daemon()
        d.apply({"event": "SessionStart", "session_id": 123})
        d.apply({"event": "Focus", "session_id": None})
        self.assertEqual(d.sessions, {})

    def test_restore_skips_bad_ids(self):
        write_json(os.path.join(self.out_dir, "sessions.json"),
                   {"sessions": [{"_persist": {"id": 123}}, {"_persist": {"id": "s1"}}]})
        self.assertEqual(list(self.daemon().Daemon().sessions), ["s1"])


class SettingsTest(Sandbox):
    def test_bad_notify_turn_falls_back(self):
        for value in ("sixty", ""):
            os.environ["AGENT_SESSIOND_NOTIFY_TURN_S"] = value
            self.assertEqual(self.daemon().NOTIFY_TURN_S, 60)


class MarkTest(Sandbox):
    def test_only_a_name_you_set_counts_as_a_mark(self):
        s = self.daemon().Session("s1")
        s.cwd = "/home/me/todo-app"
        self.assertIsNone(s.to_json(None, False, None)["mark"])
        s.ai_title = "TODO list cleanup"
        self.assertIsNone(s.to_json(None, False, None)["mark"])
        s.user_name = "todo: later"  # /rename
        self.assertEqual(s.to_json(None, False, None)["mark"], "todo: later")
        s.custom_title = "TODO: x"
        self.assertEqual(s.to_json(None, False, None)["mark"], "TODO: x")


class ForgetTest(Sandbox):
    def test_marks_and_icons_last_30_days_after_the_session_was_last_seen(self):
        m = self.daemon()
        old = m.now_ms() - 31 * 86400 * 1000
        write_json(os.path.join(self.state_dir, "marks.json"), {"s1": {"text": "TODO", "ts_ms": old}})
        write_json(os.path.join(self.state_dir, "icons.json"), {"s1": {"name": "owl", "ts_ms": old}})
        d = m.Daemon()
        d.apply({"event": "SessionStart", "session_id": "s1"})  # no pid: alive until SessionEnd
        d.tick()
        for name in ("marks.json", "icons.json"):  # on disk, so a reboot keeps it
            self.assertGreater(m.load_json(os.path.join(self.state_dir, name), {})["s1"]["ts_ms"], old)
        d.apply({"event": "SessionEnd", "session_id": "s1"})
        d.tick()
        d = m.Daemon()
        self.assertEqual((d.marks["s1"]["text"], d.icons["s1"]["name"]), ("TODO", "owl"))


class SubagentPromptTest(Sandbox):
    def setUp(self):
        super().setUp()
        self.d = self.daemon().Daemon()

    def ev(self, name, agent=None, **kw):
        self.d.apply({"event": name, "session_id": "s1", "agent_id": agent, **kw})
        return self.d.sessions["s1"].state

    def test_answered_subagent_prompt_clears_waiting(self):
        self.ev("UserPromptSubmit")
        self.assertEqual(self.ev("PermissionRequest", "a1"), "waiting")
        self.assertEqual(self.ev("PostToolUse", "a2"), "waiting")  # another subagent
        self.assertEqual(self.ev("PostToolUse", "a1"), "working")

    def test_main_session_prompt_is_not_cleared_by_a_subagent(self):
        self.ev("UserPromptSubmit")
        self.assertEqual(self.ev("PermissionRequest"), "waiting")
        self.ev("PermissionRequest", "a1")  # asks too, while the main session waits
        self.assertEqual(self.ev("PreToolUse", "a1"), "waiting")
        self.assertEqual(self.ev("PostToolUse"), "working")  # the main session moved on

    def test_notification_for_a_subagent_prompt_keeps_it_answerable(self):
        self.ev("UserPromptSubmit")
        self.ev("PermissionRequest", "a1")
        self.ev("Notification", notification_type="permission_prompt")  # comes without agent_id
        self.assertEqual(self.ev("PostToolUse", "a1"), "working")

    def test_two_subagent_prompts(self):
        self.ev("UserPromptSubmit")
        self.ev("PermissionRequest", "a1")
        self.ev("PermissionRequest", "a2")
        self.assertEqual(self.ev("PostToolUse", "a1"), "waiting")  # a2's prompt is still on screen
        self.assertEqual(self.ev("SubagentStop", "a2"), "working")

    def test_background_agent_prompt_returns_to_idle(self):
        shown = []
        self.d.notifier.show = lambda *args: shown.append(args)
        self.ev("UserPromptSubmit", ts_ms=1)
        self.ev("Stop", ts_ms=2)
        self.d.apply({"event": "Focus", "session_id": "s1"})  # you saw it finish
        self.d.apply({"event": "Focus", "session_id": None})
        shown.clear()
        self.ev("PermissionRequest", "a1", ts_ms=10_000_000)
        self.d.publish()
        self.d = self.daemon().Daemon()  # the wait survives a daemon restart
        self.d.notifier.show = lambda *args: shown.append(args)
        self.assertEqual(self.ev("PostToolUse", "a1", ts_ms=10_000_100), "idle")
        self.assertFalse(self.d.sessions["s1"].unseen)
        self.assertEqual([args[1][0] for args in shown], ["❗"])  # no "✅ finished after 2h"


class RecordStatusTest(Sandbox):
    """The status in Claude's per-process record against the hook events."""

    def setUp(self):
        super().setUp()
        self.m = self.daemon()
        self.d = self.m.Daemon()
        self.pid, self.start = os.getpid(), self.m.proc_stat(os.getpid())[2]
        self.t = self.m.now_ms() - 10_000

    def hook(self, name, ts):
        self.d.apply({"event": name, "session_id": "s1", "pid": self.pid, "pid_start": self.start, "ts_ms": ts})

    def record(self, status, updated_ms, **extra):
        write_json(os.path.join(self.claude_dir, "sessions", f"{self.pid}.json"),
                   {"pid": self.pid, "sessionId": "s1", "procStart": str(self.start),
                    "status": status, "statusUpdatedAt": updated_ms, **extra})

    def state_after_discover(self):
        self.d.discover()
        return self.d.sessions["s1"].state

    def test_esc_right_after_a_hook_ends_the_turn(self):
        self.hook("PreToolUse", self.t)
        self.record("idle", self.t + 500)  # Esc: Claude Code fires no Stop hook
        self.assertEqual(self.state_after_discover(), "idle")

    def test_esc_with_a_subagent_event_after_it_still_ends_the_turn(self):
        self.hook("PreToolUse", self.t)
        self.record("idle", self.t + 500)
        self.d.apply({"event": "SubagentStop", "session_id": "s1", "agent_id": "a1", "ts_ms": self.t + 510})
        self.d.publish()
        self.d = self.m.Daemon()  # and across a daemon restart
        self.assertEqual(self.state_after_discover(), "idle")

    def test_fresh_idle_record_gives_hooks_time_to_arrive(self):
        now = self.m.now_ms()
        self.hook("PreToolUse", now - 600)
        self.record("idle", now - 100)
        self.assertEqual(self.state_after_discover(), "working")

    def test_idle_record_never_ends_a_wait(self):
        self.hook("PermissionRequest", self.t)
        self.record("idle", self.t + 500)
        self.assertEqual(self.state_after_discover(), "waiting")

    def test_waiting_survives_a_daemon_restart(self):
        self.hook("PermissionRequest", self.t)
        self.d.publish()
        self.record("busy", self.t - 60_000)  # older than the last hook
        self.d = self.m.Daemon()
        self.assertEqual(self.state_after_discover(), "waiting")


    def interactive(self):
        return self.d.sessions["s1"].to_json(None, False, None)["interactive"]

    def test_headless_run_is_marked_and_never_announced(self):
        shown = []
        self.d.notifier.show = lambda *args: shown.append(args)
        self.hook("UserPromptSubmit", self.t)
        self.assertIsNone(self.interactive())  # no record seen yet
        self.record("busy", self.t, kind="interactive", entrypoint="sdk-cli")  # what `claude -p` writes
        self.d.discover()
        self.hook("PermissionRequest", self.t + 1_000)
        self.hook("Stop", self.t + 120_000)
        self.assertEqual((self.interactive(), shown), (False, []))

    def test_terminal_session_is_interactive(self):
        self.record("idle", self.t, kind="interactive", entrypoint="cli")
        self.d.discover()
        self.assertIs(self.interactive(), True)
        self.record("idle", self.t)  # an older Claude Code writes neither field
        self.d.discover()
        self.assertIsNone(self.interactive())


if __name__ == "__main__":
    unittest.main()

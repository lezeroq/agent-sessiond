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
        self.ev("Stop")
        self.ev("UserPromptSubmit")
        self.ev("PermissionRequest", "a1")
        self.ev("Notification", notification_type="permission_prompt")  # the main session's own
        self.assertEqual(self.ev("PostToolUse", "a1"), "waiting")


if __name__ == "__main__":
    unittest.main()

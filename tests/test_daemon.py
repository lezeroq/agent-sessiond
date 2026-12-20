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


if __name__ == "__main__":
    unittest.main()

import os
import unittest

from support import Sandbox

# notify-send before 0.7.10 (Ubuntu 22.04) exits on the -p, -r and -A it doesn't know.
OLD_NOTIFY_SEND = """#!/bin/sh
echo "$*" >>"$LOG"
case " $* " in *" -p "*) echo "Unknown option -p" >&2; exit 1;; esac
"""
NEW_NOTIFY_SEND = """#!/bin/sh
echo "$*" >>"$LOG"
echo 42
"""


class NotifierTest(Sandbox):
    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.root, "bin")
        os.makedirs(self.bin)
        os.environ.update(PATH=self.bin, LOG=os.path.join(self.root, "log"))
        self.n = self.daemon().Notifier()

    def fake(self, name, script):
        path = os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write(script)
        os.chmod(path, 0o755)

    def calls(self):
        with open(os.environ["LOG"]) as f:
            return f.read().splitlines()

    def test_old_notify_send_falls_back_to_the_plain_form(self):
        self.fake("notify-send", OLD_NOTIFY_SEND)
        self.n._run("s1", "one", "body", "critical")
        self.n._run("s1", "two", "body", "normal")
        self.assertEqual(self.calls(), ["-a agent-sessiond -u critical -p one body",
                                        "-a agent-sessiond -u critical one body",
                                        "-a agent-sessiond -u normal two body"])

    def test_new_notify_send_replaces_the_last_notification(self):
        self.fake("notify-send", NEW_NOTIFY_SEND)
        self.n._run("s1", "one", "body", "critical")
        self.n._run("s1", "two", "body", "normal")
        self.assertEqual(self.calls(), ["-a agent-sessiond -u critical -p one body",
                                        "-a agent-sessiond -u normal -p -r 42 two body"])

    def test_close_without_busctl(self):
        self.n.ids["s1"] = 7
        self.n.close("s1")  # no busctl on PATH: logged, not raised
        self.assertEqual(self.n.ids, {})


if __name__ == "__main__":
    unittest.main()

import contextlib
import io
import os
import socket
import stat
import unittest
from unittest import mock

from support import Sandbox, fake_session, write_json


class PrivateDirTest(Sandbox):
    """Without XDG_RUNTIME_DIR both modules fall back to /tmp/agent-sessiond-<uid>,
    which another local user could create first."""

    def test_only_our_own_0700_directory_is_used(self):
        for m in (self.daemon(), self.adapter()):
            with self.subTest(m.__name__):
                path = os.path.join(self.root, m.__name__)
                self.assertTrue(m.private_dir(path))  # created
                self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o700)
                self.assertTrue(m.private_dir(path))  # already there
                os.chmod(path, 0o777)
                self.assertFalse(m.private_dir(path))
                os.chmod(path, 0o700)
                os.symlink(path, path + "-link")
                self.assertFalse(m.private_dir(path + "-link"))

    def test_untrusted_runtime_dir_is_not_used(self):
        m = self.daemon()
        os.makedirs(self.out_dir)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
            srv.bind(m.SOCK)
            srv.listen(1)
            self.assertTrue(m.send({"event": "x"}))
            m.TRUSTED = False
            self.assertFalse(m.send({"event": "x"}))
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(m.cmd_daemon(), 1)
        self.assertIn("XDG_RUNTIME_DIR", err.getvalue())
        a = self.adapter()
        write_json(a.DATA, {"sessions": [fake_session("s1", "one")]})
        a.TRUSTED = False
        self.assertIsNone(a.load())

    def test_refused_fallback_at_import(self):
        del os.environ["AGENT_SESSIOND_DIR"], os.environ["XDG_RUNTIME_DIR"]
        # Someone else's 0777 /tmp/agent-sessiond-<uid>, faked so the real /tmp is untouched.
        theirs = os.stat_result((stat.S_IFDIR | 0o777, 0, 0, 0, os.getuid() + 1, 0, 0, 0, 0, 0))
        with mock.patch("os.mkdir", side_effect=FileExistsError), mock.patch("os.lstat", return_value=theirs):
            m, a = self.daemon(), self.adapter()
        self.assertEqual(m.RUNTIME, f"/tmp/agent-sessiond-{os.getuid()}")
        self.assertFalse(m.TRUSTED)
        self.assertFalse(a.TRUSTED)
        m.find_agent_ancestor = lambda pid: 4242
        for cmd in (lambda: m.cmd_mark("TODO"), lambda: m.cmd_icon("owl")):
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(cmd(), 1)
            self.assertIn("is not private", err.getvalue())


if __name__ == "__main__":
    unittest.main()

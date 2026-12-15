import json
import os
import subprocess
import sys
import unittest

from support import REPO, Sandbox


class SettingsTest(Sandbox):
    def test_env_file_values_and_quotes(self):
        os.makedirs(self.config_dir)
        with open(os.path.join(self.config_dir, "agent-sessiond.env"), "w") as f:
            f.write('# comment\nAGENT_SESSIONS_BACKUPS=7\n'
                    'AGENT_SESSIONS_RESTORE_CMD="env X=1 alacritty -e {shell}"\nnot a setting\n')
        a = self.adapter()
        self.assertEqual(a.setting("AGENT_SESSIONS_BACKUPS", "10"), "7")
        self.assertEqual(a.setting("AGENT_SESSIONS_RESTORE_CMD", ""), "env X=1 alacritty -e {shell}")
        self.assertEqual(a.setting("AGENT_SESSIONS_NOPE", "dflt"), "dflt")

    def test_environment_wins_over_file(self):
        os.makedirs(self.config_dir)
        with open(os.path.join(self.config_dir, "agent-sessiond.env"), "w") as f:
            f.write("AGENT_SESSIONS_BACKUPS=7\n")
        os.environ["AGENT_SESSIONS_BACKUPS"] = "3"
        self.assertEqual(self.adapter().setting("AGENT_SESSIONS_BACKUPS", "10"), "3")

    def test_bad_number_in_env_file_falls_back(self):
        os.makedirs(self.config_dir)
        with open(os.path.join(self.config_dir, "agent-sessiond.env"), "w") as f:
            f.write("AGENT_SESSIONS_MAX_CHIPS=twelve\nAGENT_SESSIONS_TITLE_LEN=wide\n")
        a = self.adapter()
        self.assertEqual((a.MAX_CHIPS, a.TITLE_LEN), (12, 0))
        out = subprocess.run([sys.executable, "-I", os.path.join(REPO, "adapters/i3/agent-sessions-i3"), "blocks"],
                             capture_output=True, text=True, env=os.environ, check=False)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIsInstance(json.loads(out.stdout), list)

    def test_i3_pid_from_socket(self):
        a = self.adapter()
        self.assertEqual(a.i3_pid_from_socket("/run/user/1000/i3/ipc-socket.7003"), 7003)
        self.assertIsNone(a.i3_pid_from_socket("/tmp/whatever"))

    def test_desktop_id_from_i3sock(self):
        pid = os.getpid()
        with open("/proc/sys/kernel/random/boot_id") as f:
            boot = f.read().strip()
        with open(f"/proc/{pid}/stat") as f:
            start = f.read().rsplit(")", 1)[1].split()[19]
        self.assertEqual(self.adapter().desktop_id(), f"{boot}:{pid}:{start}")

    def test_desktop_id_none_without_i3(self):
        del os.environ["I3SOCK"]
        a = self.adapter()
        a.run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
        self.assertIsNone(a.desktop_id())


if __name__ == "__main__":
    unittest.main()

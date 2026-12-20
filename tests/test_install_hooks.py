import json
import os
import shlex
import shutil
import subprocess
import unittest

from support import REPO, Sandbox, write_json

EVENTS = ["SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest",
          "Notification", "Stop", "SessionEnd", "SubagentStart", "SubagentStop"]


@unittest.skipUnless(shutil.which("jq"), "needs jq")
class InstallHooksTest(Sandbox):
    def install(self, here):
        out = subprocess.run(["sh", os.path.join(here, "install-claude-hooks.sh")], capture_output=True,
                             text=True, check=False, env={**os.environ, "CLAUDE_SETTINGS": self.settings})
        self.assertEqual(out.returncode, 0, out.stderr)
        with open(self.settings) as f:
            return json.load(f)["hooks"]

    def test_reinstall_from_a_new_path_replaces_the_old_hook(self):
        here = os.path.join(self.root, "it's a checkout")  # a space and a single quote
        os.makedirs(here)
        shutil.copy(os.path.join(REPO, "install-claude-hooks.sh"), here)
        self.settings = os.path.join(self.root, "settings.json")
        old = {"type": "command", "command": "python3 -I -S /old/place/agent_sessiond.py hook", "timeout": 5}
        other = {"type": "command", "command": "notify-me"}
        write_json(self.settings, {"hooks": {"Stop": [{"hooks": [old]}, {"hooks": [other]}],
                                             "PreToolUse": [{"matcher": "Bash", "hooks": [old, other]}]}})
        self.install(here)
        hooks = self.install(here)  # again: its own quoted entry is replaced too
        for event in EVENTS:
            ours = [h["command"] for g in hooks[event] for h in g["hooks"] if "agent_sessiond.py" in h["command"]]
            self.assertEqual(len(ours), 1, event)
        self.assertEqual(shlex.split(ours[0]),
                         ["python3", "-I", "-S", os.path.join(here, "agent_sessiond.py"), "hook", "||", "true"])
        self.assertIn({"hooks": [other]}, hooks["Stop"])
        self.assertIn({"matcher": "Bash", "hooks": [other]}, hooks["PreToolUse"])
        # agent_sessiond.py isn't there (the checkout moved): exit 2 would block Claude.
        out = subprocess.run(["sh", "-c", ours[0]], input="{}", capture_output=True, text=True, check=False)
        self.assertEqual(out.returncode, 0)


if __name__ == "__main__":
    unittest.main()

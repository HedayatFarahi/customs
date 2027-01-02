"""Proposed tests/test_onboarding.py: install, uninstall, dry run, home screen, doctor.
Every test uses a temp HOME/USERPROFILE/CUSTOMS_HOME and CUSTOMS_NO_MODIFY_PATH=1."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.environ.get("CUSTOMS_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "customs.py")
sys.path.insert(0, ROOT)
import customs  # noqa: E402


class Onboarding(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        self.env = dict(os.environ, HOME=self.home, USERPROFILE=self.home, NO_COLOR="1",
                        CUSTOMS_HOME=os.path.join(self.home, ".customs"), CUSTOMS_NO_MODIFY_PATH="1",
                        CODEX_HOME=os.path.join(self.home, ".codex"),
                        XDG_CONFIG_HOME=os.path.join(self.home, ".config"))
        for k in ("CUSTOMS_MODE", "CUSTOMS_DRY_RUN", "MSYSTEM"):
            self.env.pop(k, None)
        self.sp = os.path.join(self.home, ".claude", "settings.json")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, code=0):
        p = subprocess.run([sys.executable, SCRIPT] + list(args), env=self.env, capture_output=True,
                           text=True, encoding="utf-8", stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def test_backup_keeps_the_settings_from_before_customs(self):
        os.makedirs(os.path.dirname(self.sp))
        with open(self.sp, "w") as f:
            json.dump({"model": "x"}, f)
        self.run_cli("install")
        self.run_cli("install")
        with open(self.sp + ".customs-backup") as f:
            self.assertEqual(json.load(f), {"model": "x"})

    def test_dry_run_writes_nothing(self):
        out = self.run_cli("install", "--dry-run")
        self.assertIn("would be created", out)
        self.assertFalse(os.path.exists(self.sp))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".customs")))

    def test_uninstall_all_leaves_nothing_behind(self):
        self.run_cli("install")
        logs = os.path.join(self.home, ".customs", "logs")
        os.makedirs(logs)
        with open(os.path.join(logs, "s.jsonl"), "w") as f:
            f.write("{}\n")
        self.run_cli("uninstall", "--all")
        self.assertEqual(os.listdir(self.home), [])

    def test_uninstall_keeps_logs_and_says_how_to_erase(self):
        self.run_cli("install")
        logs = os.path.join(self.home, ".customs", "logs")
        os.makedirs(logs)
        with open(os.path.join(logs, "s.jsonl"), "w") as f:
            f.write("{}\n")
        out = self.run_cli("uninstall")
        self.assertIn("erase all", out)
        self.assertTrue(os.path.exists(os.path.join(logs, "s.jsonl")))
        self.assertFalse(os.path.exists(self.sp))

    def test_uninstall_when_not_installed_creates_nothing(self):
        proj = os.path.join(self.home, "p")
        os.makedirs(proj)
        out = self.run_cli("uninstall", "--project", proj)
        self.assertIn("not set up", out)
        self.assertEqual(os.listdir(proj), [])

    def test_home_screen_and_help(self):
        out = self.run_cli()
        self.assertIn("not set up", out)
        self.assertIn("demo", out)
        self.assertNotIn("Usage", out)
        self.assertIn("doctor", self.run_cli("--help"))
        self.assertEqual(self.run_cli("version").strip(), "customs %s" % customs.__version__)

    def test_unknown_command_suggests_the_near_one(self):
        self.assertIn("Did you mean `demo`?", self.run_cli("demoo", code=2))

    def test_doctor_exits_1_until_set_up(self):
        self.assertIn("to fix", self.run_cli("doctor", code=1))
        self.run_cli("install")
        out = self.run_cli("doctor")
        self.assertIn("Everything is set up.", out)
        self.assertIn("Claude Code     on, and it caught a test guess", out)  # a real search went through the hook

    def test_doctor_finds_a_broken_hook(self):
        import shutil
        copy = os.path.join(self.home, "copy", "customs.py")
        os.makedirs(os.path.dirname(copy))
        shutil.copy(SCRIPT, copy)
        p = subprocess.run([sys.executable, copy, "install"], env=self.env, capture_output=True, stdin=subprocess.DEVNULL)
        self.assertEqual(p.returncode, 0)
        os.remove(copy)  # the hook now runs a file that is gone
        out = self.run_cli("doctor", code=1)
        self.assertIn("the customs.py its hook runs is missing", out)

    def test_moved_script_does_not_block(self):
        """The hook must never exit 2 (Claude Code's "block") when customs.py is gone."""
        h = customs.exec_handler(script=os.path.join(self.home, "gone", "customs.py"))
        p = subprocess.run([h["command"]] + h["args"], input="{}", capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 2)

    def test_agents_table_is_made_from_agents(self):
        table = customs.agents_table_md()
        for a in customs.AGENTS:
            self.assertIn("| %s |" % a["name"], table)
        self.assertEqual([a["id"] for a in customs.AGENTS if a["status"] == "hook"], ["claude-code", "codex", "gemini", "opencode", "grok", "copilot"])


if __name__ == "__main__":
    unittest.main()

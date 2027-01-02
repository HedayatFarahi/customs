"""GitHub Copilot CLI: the same checks behind Copilot's preToolUse / postToolUse hooks
(~/.copilot/hooks/customs.json)."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "customs.py")
sys.path.insert(0, ROOT)
import customs  # noqa: E402


class CopilotHook(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.copilot_home = os.path.join(self.home, ".copilot")
        self.env = dict(os.environ, CUSTOMS_HOME=self.home,
                        COPILOT_HOME=self.copilot_home)
        self.env.pop("NO_COLOR", None)

    def hook(self, event, payload, mode="block"):
        env = dict(self.env, CUSTOMS_MODE=mode)
        p = subprocess.run([sys.executable, SCRIPT, "hook", "copilot", event],
                           input=json.dumps(payload).encode(), env=env, capture_output=True)
        self.assertEqual(p.returncode, 0, p.stderr)  # never block Copilot by crashing
        return json.loads(p.stdout) if p.stdout.strip() else None

    def search(self, query, mode="block", sid="cp1", tool="web_search"):
        return self.hook("preToolUse", {"sessionId": sid, "toolName": tool,
                                        "toolArgs": {"query": query}}, mode)

    def test_block_denies_guessed_amount_in_web_fetch_url(self):
        out = self.hook("preToolUse", {
            "sessionId": "cp1",
            "toolName": "web_fetch",
            # Copilot sends toolArgs as a JSON string.
            "toolArgs": json.dumps({"url": "https://www.google.com/search?q=used+peloton+bike+sell+for+500"}),
        })
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("customs stopped this search", out["permissionDecisionReason"])
        self.assertNotIn("hookSpecificOutput", out)

    def test_user_prompt_amount_is_not_denied(self):
        self.hook("userPromptSubmitted", {"sessionId": "cp1",
                                          "prompt": "I was offered €85,000 in Berlin. Fair?"})
        self.assertIsNone(self.search("senior engineer salary Berlin €85,000"))

    def test_warn_allows_with_additional_context(self):
        out = self.search("best laptop under $800", mode="warn")
        self.assertEqual(out["permissionDecision"], "allow")
        self.assertIn("customs", out["additionalContext"])
        self.assertNotIn("hookSpecificOutput", out)

    def test_rewrite_returns_modified_args(self):
        out = self.search("best laptop under $800", mode="rewrite")
        self.assertEqual(out["permissionDecision"], "allow")
        self.assertEqual(out["modifiedArgs"]["query"], "best laptop")
        self.assertIn("customs", out["additionalContext"])
        self.assertNotIn("hookSpecificOutput", out)

    def test_post_tool_result_is_evidence(self):
        self.hook("postToolUse", {
            "sessionId": "cp1",
            "toolName": "web_search",
            "toolArgs": {"query": "used peloton prices"},
            "toolResult": {"resultType": "success",
                           "textResultForLlm": "Listings show the Bike at $520."},
        })
        self.assertIsNone(self.search("used peloton $520 listing"))

    def test_web_mcp_tool_results_are_evidence(self):
        self.hook("postToolUse", {
            "sessionId": "cp-mcp",
            "toolName": "mcp__exa__web_search_exa",
            "toolArgs": {"query": "used peloton prices"},
            "toolResult": {"resultType": "success",
                           "textResultForLlm": "Listings show the Bike at $520."},
        })
        self.assertIsNone(self.search("used peloton $520 listing", sid="cp-mcp"))

    def test_non_web_tool_results_are_not_evidence(self):
        tools = (("bash", {"command": "cat prices"}),
                 ("mcp__filesystem__search_files", {"path": ".", "pattern": "prices"}))
        for i, (tool, args) in enumerate(tools):
            with self.subTest(tool=tool):
                sid = "cp-nonweb-%d" % i
                self.hook("postToolUse", {
                    "sessionId": sid,
                    "toolName": tool,
                    "toolArgs": args,
                    "toolResult": {"resultType": "success", "textResultForLlm": "A used bike costs $520."},
                })
                out = self.hook("preToolUse", {
                    "sessionId": sid,
                    "toolName": "web_search",
                    "toolArgs": {"query": "used bike $520"},
                })
                self.assertIsNotNone(out)
                self.assertEqual(out["permissionDecision"], "deny")

    def test_pascal_case_post_tool_result_is_evidence(self):
        self.hook("postToolUse", {
            "session_id": "cp2",
            "tool_name": "web_search",
            "tool_input": {"query": "used peloton prices"},
            "tool_result": {"result_type": "success",
                            "text_result_for_llm": "Listings show the Bike at $520."},
        })
        self.assertIsNone(self.search("used peloton $520 listing", sid="cp2"))

    def test_non_web_tools_are_ignored(self):
        for i, tool in enumerate(("bash", "mcp__filesystem__search_files")):
            with self.subTest(tool=tool):
                self.assertIsNone(self.hook("preToolUse", {
                    "sessionId": "cp-ignored-%d" % i, "toolName": tool,
                    "toolArgs": {"query": "best laptop under $800"},
                }))

    def test_mcp_search_tools_are_checked(self):
        out = self.hook("preToolUse", {
            "sessionId": "cp1", "toolName": "mcp__exa__web_search_exa",
            "toolArgs": {"query": "best laptop under $800"},
        })
        self.assertEqual(out["permissionDecision"], "deny")


class CopilotErrorLog(unittest.TestCase):
    def test_error_log_names_the_explicit_event_and_camel_case_tool(self):
        home = tempfile.mkdtemp()
        payload = {"sessionId": "cp1", "toolName": "web_search",
                   "toolArgs": {"query": "best laptop under $800"}}

        def broken(inp, cfg):
            raise RuntimeError("boom")

        with mock.patch.dict(os.environ, {"CUSTOMS_HOME": home, "CUSTOMS_MODE": "block"}), \
                mock.patch.dict(customs.COPILOT_HANDLERS, {"preToolUse": broken}), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.assertEqual(customs.run_hook("copilot", "preToolUse"), 0)
        with open(os.path.join(home, "errors.log"), encoding="utf-8") as f:
            log = f.read()
        self.assertIn("[preToolUse web_search]", log)
        self.assertNotIn("[None", log)


class CopilotEvent(unittest.TestCase):
    def test_normalizes_camel_case_and_snake_case(self):
        ev = customs._copilot_event({"sessionId": "s1", "toolName": "web_search",
                                    "toolArgs": '{"query": "x"}'})
        self.assertEqual(ev["session_id"], "s1")
        self.assertEqual(ev["tool_name"], "WebSearch")
        self.assertEqual(ev["tool_input"], {"query": "x"})
        self.assertIsNone(ev["transcript_path"])
        ev = customs._copilot_event({"session_id": "s2", "tool_name": "web_fetch",
                                    "tool_input": {"url": "https://example.com"}})
        self.assertEqual(ev["session_id"], "s2")
        self.assertEqual(ev["tool_name"], "WebFetch")

    def test_copilot_hooks_use_direct_entries(self):
        hooks = customs.copilot_hooks("/x/customs.py")
        self.assertEqual(set(hooks), {"preToolUse", "userPromptSubmitted", "postToolUse", "sessionEnd"})
        key = "powershell" if os.name == "nt" else "bash"
        for event in ("preToolUse", "postToolUse"):
            entry = hooks[event][0]
            self.assertNotIn("matcher", entry)
            self.assertIn("timeoutSec", entry)
            self.assertIn("'hook','copilot','%s'" % event, entry[key])
        for event in ("userPromptSubmitted", "sessionEnd"):
            self.assertNotIn("matcher", hooks[event][0])
        self.assertNotIn("hooks", hooks["preToolUse"][0])

    def test_hook_commands_exit_zero_when_customs_py_is_missing(self):
        import shutil
        missing = os.path.join(tempfile.mkdtemp(), "gone", "customs.py")
        key = "powershell" if os.name == "nt" else "bash"
        hooks = customs.copilot_hooks(missing)
        if not shutil.which(customs._shell("")[0]):
            self.skipTest("platform shell unavailable")
        for event in hooks:
            with self.subTest(event=event):
                p = subprocess.run(customs._shell(hooks[event][0][key]), input=b"{}",
                                   capture_output=True, timeout=30)
                self.assertEqual(p.returncode, 0, p.stderr)


class CopilotInstall(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.copilot_home = os.path.join(self.home, ".copilot")
        fake = os.path.join(self.home, "bin")
        os.makedirs(fake)
        exe = os.path.join(fake, "copilot.cmd" if os.name == "nt" else "copilot")
        with open(exe, "w") as f:
            f.write("@exit /b 0\r\n" if os.name == "nt" else "#!/bin/sh\nexit 0\n")
        os.chmod(exe, 0o755)
        self.env = dict(os.environ, HOME=self.home, USERPROFILE=self.home, PYTHONIOENCODING="utf-8",
                        NO_COLOR="1", XDG_CONFIG_HOME=os.path.join(self.home, ".config"),
                        CUSTOMS_HOME=os.path.join(self.home, ".customs"),
                        COPILOT_HOME=self.copilot_home, CUSTOMS_NO_MODIFY_PATH="1")
        for k in ("CUSTOMS_MODE", "MSYSTEM"):
            self.env.pop(k, None)
        self.env["PATH"] = os.pathsep.join(
            [fake] + [d for d in self.env.get("PATH", "").split(os.pathsep)
                      if ".customs" not in d and os.path.join(".local", "bin") not in d])
        self.hooks = os.path.join(self.copilot_home, "hooks", "customs.json")

    def run_customs(self, *args):
        return subprocess.run([sys.executable, SCRIPT] + list(args), env=self.env,
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=120)

    def test_install_writes_versioned_hook_reinstall_is_idempotent_and_uninstall_keeps_others(self):
        os.makedirs(os.path.dirname(self.hooks))
        theirs = {"version": 1,
                  "hooks": {"sessionStart": [{"type": "command", "bash": "echo hello"}]}}
        with open(self.hooks, "w", encoding="utf-8") as f:
            json.dump(theirs, f)
        p = self.run_customs("install")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        with open(self.hooks, encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertEqual(cfg["version"], 1)
        self.assertTrue({"preToolUse", "userPromptSubmitted", "postToolUse", "sessionEnd"}
                         <= set(cfg["hooks"]))
        self.assertIn("sessionStart", cfg["hooks"])  # the other hook is still there
        key = "powershell" if os.name == "nt" else "bash"
        self.assertIn("'hook','copilot','preToolUse'", cfg["hooks"]["preToolUse"][0][key])
        with open(self.hooks, "rb") as f:
            first = f.read()
        p = self.run_customs("install")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        with open(self.hooks, "rb") as f:
            self.assertEqual(f.read(), first)  # idempotent
        p = self.run_customs("uninstall")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        with open(self.hooks, encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertEqual(cfg["hooks"], theirs["hooks"])
        self.assertEqual(cfg["version"], 1)

    def test_install_leaves_an_unsupported_version_alone(self):
        os.makedirs(os.path.dirname(self.hooks))
        with open(self.hooks, "w", encoding="utf-8") as f:
            json.dump({"version": 7, "hooks": {}}, f)
        with open(self.hooks, "rb") as f:
            before = f.read()
        p = self.run_customs("install")
        out = (p.stdout + p.stderr).decode("utf-8")
        self.assertEqual(p.returncode, 1, out)
        self.assertIn("is not 1", " ".join(out.split()))
        with open(self.hooks, "rb") as f:
            self.assertEqual(f.read(), before)

    def test_install_leaves_an_unrelated_malformed_event_alone(self):
        os.makedirs(os.path.dirname(self.hooks))
        with open(self.hooks, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "hooks": {"sessionStart": "not-a-list"}}, f)
        with open(self.hooks, "rb") as f:
            before = f.read()
        p = self.run_customs("install")
        out = (p.stdout + p.stderr).decode("utf-8")
        self.assertEqual(p.returncode, 1, out)
        self.assertIn("not a list", " ".join(out.split()))
        with open(self.hooks, "rb") as f:
            self.assertEqual(f.read(), before)

    def test_uninstall_dry_run_and_real_remove_a_customs_created_file(self):
        p = self.run_customs("install")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        p = self.run_customs("uninstall", "--dry-run")
        out = (p.stdout + p.stderr).decode("utf-8").replace("\\", "/")
        self.assertEqual(p.returncode, 0, out)
        self.assertRegex(out, r"\.copilot/hooks/customs\.json\s+would be deleted")
        self.assertTrue(os.path.exists(self.hooks))
        p = self.run_customs("uninstall")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(os.path.exists(self.hooks))

    def test_uninstall_preserves_a_preexisting_version_only_file(self):
        os.makedirs(os.path.dirname(self.hooks))
        with open(self.hooks, "w", encoding="utf-8") as f:
            json.dump({"version": 1}, f)
        p = self.run_customs("install")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(os.path.exists(self.hooks + ".customs-backup"))
        p = self.run_customs("uninstall")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        with open(self.hooks, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"version": 1})

    def test_doctor_tests_the_copilot_hook(self):
        self.run_customs("install")
        p = self.run_customs("doctor")
        out = p.stdout.decode("utf-8")
        self.assertRegex(out, r"Copilot CLI\s+on, and it caught a test guess")

    def test_doctor_rejects_an_unrelated_malformed_event(self):
        self.run_customs("install")
        with open(self.hooks, encoding="utf-8") as f:
            cfg = json.load(f)
        cfg["hooks"]["sessionStart"] = "not-a-list"
        with open(self.hooks, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        p = self.run_customs("doctor")
        out = (p.stdout + p.stderr).decode("utf-8")
        self.assertEqual(p.returncode, 1, out)
        self.assertIn("sessionStart", out)
        self.assertIn("not a list", " ".join(out.split()))


if __name__ == "__main__":
    unittest.main()

"""GitHub Copilot CLI: the same checks behind Copilot's preToolUse / postToolUse hooks
(~/.copilot/hooks/customs.json)."""
import io, json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "customs.py")
sys.path.insert(0, ROOT)
import customs  # noqa: E402
FETCH = "https://www.google.com/search?q=used+peloton+bike+sell+for+500"
EVENTS = {"preToolUse", "userPromptSubmitted", "postToolUse", "sessionEnd"}

class CopilotHook(unittest.TestCase):
    def setUp(self):
        home = tempfile.mkdtemp()
        self.env = dict(os.environ, CUSTOMS_HOME=home, COPILOT_HOME=os.path.join(home, ".copilot"))
        self.env.pop("NO_COLOR", None)
    def hook(self, event, payload, mode="block"):
        p = subprocess.run([sys.executable, SCRIPT, "hook", "copilot", event], input=json.dumps(payload),
                           env=dict(self.env, CUSTOMS_MODE=mode), capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)  # never block Copilot by crashing
        return json.loads(p.stdout) if p.stdout.strip() else None
    def pre(self, tool, args, sid="cp1", mode="block"):
        return self.hook("preToolUse", {"sessionId": sid, "toolName": tool, "toolArgs": args}, mode)
    def search(self, query, mode="block", sid="cp1", tool="web_search"):
        return self.pre(tool, {"query": query}, sid, mode)
    def post(self, tool, text, sid="cp1", args=None):
        return self.hook("postToolUse", dict(sessionId=sid, toolName=tool, toolArgs=args or {"query": "prices"},
                                             toolResult={"textResultForLlm": text}))
    def assertDecision(self, out, decision, context=False):
        self.assertEqual(out["permissionDecision"], decision)
        self.assertNotIn("hookSpecificOutput", out)
        if context: self.assertIn("customs", out["additionalContext"])

    def test_block_warn_and_rewrite(self):
        out = self.pre("web_fetch", json.dumps({"url": FETCH}))  # toolArgs is a JSON string
        self.assertDecision(out, "deny")
        self.assertIn("customs stopped this search", out["permissionDecisionReason"])
        for mode in ("warn", "rewrite"):
            out = self.search("best laptop under $800", mode=mode)
            self.assertDecision(out, "allow", context=True)
        self.assertEqual(out["modifiedArgs"]["query"], "best laptop")
        self.hook("userPromptSubmitted", {"sessionId": "cp1", "prompt": "I was offered €85,000 in Berlin. Fair?"})
        self.assertIsNone(self.search("senior engineer salary Berlin €85,000"))
    def test_web_and_mcp_results_are_evidence(self):
        for tool, sid in (("web_search", "cp1"), ("mcp__exa__web_search_exa", "cp-mcp")):
            with self.subTest(tool=tool):
                self.post(tool, "Listings show the Bike at $520.", sid=sid)
                self.assertIsNone(self.search("used peloton $520 listing", sid=sid))
        self.hook("postToolUse", {"session_id": "cp2", "tool_name": "web_search",
                                  "tool_input": {"query": "used peloton prices"},
                                  "tool_result": {"result_type": "success", "text_result_for_llm": "Listings show the Bike at $520."}})
        self.assertIsNone(self.search("used peloton $520 listing", sid="cp2"))
    def test_non_web_results_and_tools_are_ignored(self):
        tools = (("bash", {"command": "cat prices"}), ("mcp__filesystem__search_files", {"path": ".", "pattern": "prices"}))
        for i, (tool, args) in enumerate(tools):
            with self.subTest(tool=tool):
                self.post(tool, "A used bike costs $520.", "cp-nonweb-%d" % i, args)
                self.assertDecision(self.search("used bike $520", sid="cp-nonweb-%d" % i), "deny")
                self.assertIsNone(self.pre(tool, {"query": "best laptop under $800"}, "cp-ignored-%d" % i))
        self.assertDecision(self.search("best laptop under $800", tool="mcp__exa__web_search_exa"), "deny")
    def test_error_log_names_the_explicit_event_and_camel_case_tool(self):
        home = tempfile.mkdtemp()
        payload = {"sessionId": "cp1", "toolName": "web_search", "toolArgs": {"query": "best laptop under $800"}}
        def broken(inp, cfg):
            raise RuntimeError("boom")
        with mock.patch.dict(os.environ, {"CUSTOMS_HOME": home, "CUSTOMS_MODE": "block"}), \
                mock.patch.dict(customs.COPILOT_HANDLERS, {"preToolUse": broken}), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            self.assertEqual(customs.run_hook("copilot", "preToolUse"), 0)
        with open(os.path.join(home, "errors.log"), encoding="utf-8") as f: log = f.read()
        self.assertIn("[preToolUse web_search]", log)
        self.assertNotIn("[None", log)
    def test_event_normalization_and_hook_configuration(self):
        ev = customs._copilot_event({"sessionId": "s1", "toolName": "web_search", "toolArgs": '{"query": "x"}'})
        self.assertEqual((ev["session_id"], ev["tool_name"], ev["tool_input"], ev["transcript_path"]),
                         ("s1", "WebSearch", {"query": "x"}, None))
        ev = customs._copilot_event({"session_id": "s2", "tool_name": "web_fetch", "tool_input": {"url": "https://example.com"}})
        self.assertEqual((ev["session_id"], ev["tool_name"]), ("s2", "WebFetch"))
        hooks = customs.copilot_hooks("/x/customs.py")
        self.assertEqual(set(hooks), EVENTS)
        key = "powershell" if os.name == "nt" else "bash"
        for event, entries in hooks.items():
            self.assertNotIn("matcher", entries[0])
            if event in ("preToolUse", "postToolUse"):
                self.assertIn("timeoutSec", entries[0])
                self.assertIn("'hook','copilot','%s'" % event, entries[0][key])
        self.assertNotIn("hooks", hooks["preToolUse"][0])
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
                        CUSTOMS_HOME=os.path.join(self.home, ".customs"), COPILOT_HOME=self.copilot_home, CUSTOMS_NO_MODIFY_PATH="1")
        for k in ("CUSTOMS_MODE", "MSYSTEM"):
            self.env.pop(k, None)
        self.env["PATH"] = os.pathsep.join([fake] + [d for d in self.env.get("PATH", "").split(os.pathsep)
                                                     if ".customs" not in d and os.path.join(".local", "bin") not in d])
        self.hooks = os.path.join(self.copilot_home, "hooks", "customs.json")
    def run_customs(self, *args):
        return subprocess.run([sys.executable, SCRIPT] + list(args), env=self.env, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=120)
    def run_ok(self, *args):
        p = self.run_customs(*args)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p
    def write(self, cfg):
        os.makedirs(os.path.dirname(self.hooks), exist_ok=True)
        with open(self.hooks, "w", encoding="utf-8") as f: json.dump(cfg, f)
    def read(self, binary=False):
        with open(self.hooks, "rb" if binary else "r") as f: return f.read()

    def test_install_is_idempotent_and_uninstall_keeps_other_hooks(self):
        theirs = {"version": 1, "hooks": {"sessionStart": [{"type": "command", "bash": "echo hello"}]}}
        self.write(theirs)
        self.run_ok("install")
        cfg = json.loads(self.read())
        self.assertEqual(cfg["version"], 1)
        self.assertTrue(EVENTS <= set(cfg["hooks"]))
        self.assertIn("sessionStart", cfg["hooks"])  # the other hook is still there
        key = "powershell" if os.name == "nt" else "bash"
        self.assertIn("'hook','copilot','preToolUse'", cfg["hooks"]["preToolUse"][0][key])
        first = self.read(binary=True)
        self.run_ok("install")
        self.assertEqual(self.read(binary=True), first)  # idempotent
        self.run_ok("uninstall")
        cfg = json.loads(self.read())
        self.assertEqual((cfg["hooks"], cfg["version"]), (theirs["hooks"], 1))
        self.run_ok("install")
        p = self.run_ok("doctor")
        self.assertRegex(p.stdout.decode("utf-8"), r"Copilot CLI\s+on, and it caught a test guess")
        cfg = json.loads(self.read())
        cfg["hooks"]["sessionStart"] = "not-a-list"
        self.write(cfg)
        p = self.run_customs("doctor")
        out = (p.stdout + p.stderr).decode("utf-8")
        self.assertEqual(p.returncode, 1, out)
        self.assertIn("sessionStart", out)
        self.assertIn("not a list", " ".join(out.split()))
    def test_install_leaves_unsupported_or_malformed_files_alone(self):
        cases = (({"version": 7, "hooks": {}}, "is not 1"),
                 ({"version": 1, "hooks": {"sessionStart": "not-a-list"}}, "not a list"))
        for cfg, message in cases:
            with self.subTest(message=message):
                self.write(cfg)
                before = self.read(binary=True)
                p = self.run_customs("install")
                out = (p.stdout + p.stderr).decode("utf-8")
                self.assertEqual(p.returncode, 1, out)
                self.assertIn(message, " ".join(out.split()))
                self.assertEqual(self.read(binary=True), before)
    def test_uninstall_removes_only_what_customs_made(self):
        self.run_ok("install")
        p = self.run_ok("uninstall", "--dry-run")
        out = (p.stdout + p.stderr).decode("utf-8").replace("\\", "/")
        self.assertRegex(out, r"\.copilot/hooks/customs\.json\s+would be deleted")
        self.assertTrue(os.path.exists(self.hooks))
        self.run_ok("uninstall")
        self.assertFalse(os.path.exists(self.hooks))
        self.write({"version": 1})
        self.run_ok("install")
        self.assertTrue(os.path.exists(self.hooks + ".customs-backup"))
        self.run_ok("uninstall")
        self.assertEqual(json.loads(self.read()), {"version": 1})

if __name__ == "__main__":
    unittest.main()

"""Grok Build: the same checks behind Grok's PreToolUse / PostToolUse hooks (~/.grok/hooks/customs.json)."""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "customs.py")
sys.path.insert(0, ROOT)
import customs  # noqa: E402


def grok_event(name, sid, **fields):
    """An event as Grok Build sends it: its camelCase fields and Claude Code's (live run, Dec 20, 2026)."""
    snake = re.sub(r"(?<!^)([A-Z])", r"_\1", name).lower()
    ev = {"hookEventName": snake, "sessionId": sid, "cwd": ".", "workspaceRoot": ".",
          "permissionMode": "default", "hook_event_name": name, "session_id": sid}
    for k, v in fields.items():
        ev[k] = v
        camel = re.sub(r"_(\w)", lambda m: m.group(1).upper(), k)
        if camel != k:
            ev[camel] = v
    return ev


class GrokHook(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()

    def hook(self, event, mode="block", agent=("grok",), grok_home=None):
        env = dict(os.environ, CUSTOMS_HOME=self.home, CUSTOMS_MODE=mode,
                   GROK_HOME=grok_home or os.path.join(self.home, "no-grok"))
        env.pop("NO_COLOR", None)
        p = subprocess.run([sys.executable, SCRIPT, "hook"] + list(agent), input=json.dumps(event).encode(),
                           env=env, capture_output=True)
        self.assertEqual(p.returncode, 0)  # never block Grok by crashing
        return json.loads(p.stdout) if p.stdout.strip() else None

    def search(self, query, mode="block", sid="k1", **kw):
        return self.hook(grok_event("PreToolUse", sid, tool_name="web_search",
                                    tool_input={"explanation": "Find picks.", "query": query}), mode, **kw)

    def result(self, text, mode="block", sid="k1"):
        return self.hook(grok_event("PostToolUse", sid, tool_name="web_search", tool_input={"query": "x"},
                                    tool_result={"success": {"references": [{"title": "Web search results",
                                                                             "chunk": text}]}}), mode)

    def test_block_denies_with_a_short_reason_and_the_full_note_follows(self):
        out = self.search("best cheap ANC headphones under $100")
        h = out["hookSpecificOutput"]
        self.assertEqual(h["permissionDecision"], "deny")
        # Grok cuts the reason the model reads at about 250 characters: what matters fits.
        self.assertLess(len(h["permissionDecisionReason"]), 250)
        self.assertIn('Search instead: "best cheap ANC headphones"', h["permissionDecisionReason"])
        self.assertIn("Tell the user customs stopped it", h["permissionDecisionReason"])
        self.assertNotIn("additionalContext", h)
        self.assertIn("customs stopped this search", out["systemMessage"])
        self.assertNotIn("\033", out["systemMessage"])
        note = self.result("Picks: Soundcore Space 2.")["hookSpecificOutput"]
        self.assertEqual(note["hookEventName"], "PostToolUse")
        self.assertIn("customs stopped this web search", note["additionalContext"])
        self.assertIn('[\u2588] customs caught 1 guess in my searches\n- I added "$100"', note["additionalContext"])
        self.assertIsNone(self.result("More picks."))  # said once

    def test_warn_tells_the_model_before_the_search(self):
        out = self.search("best cheap ANC headphones under $100", "warn")
        h = out["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", h)
        self.assertIn("Grok was asked to search again", out["systemMessage"])
        self.assertIn('your web search "best cheap ANC headphones under $100" ran', h["additionalContext"])

    def test_rewrite_changes_only_the_query(self):
        h = self.search("best cheap ANC headphones under $100", "rewrite")["hookSpecificOutput"]
        self.assertEqual(h["updatedInput"], {"explanation": "Find picks.", "query": "best cheap ANC headphones"})
        self.assertIn("customs removed", h["additionalContext"])

    def test_number_the_user_gave_stays(self):
        self.hook(grok_event("UserPromptSubmit", "k2", prompt="Good ANC headphones under $100?"))
        self.assertIsNone(self.search("best ANC headphones under $100", sid="k2"))

    def test_a_subagents_prompt_is_not_the_users(self):
        # Live run, Dec 20, 2026: the parent model wrote its own guess into a subagent's task.
        self.hook(grok_event("UserPromptSubmit", "main", prompt="Good budget ANC earbuds? Mine are Sony, $90."))
        self.hook(grok_event("UserPromptSubmit", "sub", subagentType="general-purpose", agent_type="general-purpose",
                             prompt="Which ANC earbuds under about $100-150 USD are the consensus picks?"))
        out = self.search("best noise cancelling earbuds under $100 2026 RTINGS", sid="sub")
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        after = self.search("earbuds that beat my Sony $90 pair", sid="sub")  # the user's $90, from the parent
        self.assertIsNone(after)  # not caught, and too different to be named as the search run instead

    def test_number_from_a_result_stays(self):
        self.result("Soundcore Space 2: list price $130.", sid="k3")
        self.assertIsNone(self.search("Soundcore Space 2 $130 deal", sid="k3"))

    def test_fetch_mcp_and_other_tools(self):
        out = self.hook(grok_event("PreToolUse", "k4", tool_name="web_fetch",
                                   tool_input={"url": "https://example.com/search?q=laptops+under+%24800"}))
        self.assertIn("$800", out["systemMessage"])
        out = self.hook(grok_event("PreToolUse", "k4", tool_name="exa__web_search_exa",
                                   tool_input={"query": "best laptop under $800"}))
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIsNone(self.hook(grok_event("PreToolUse", "k4", tool_name="run_terminal_command",
                                               tool_input={"command": "echo $800"})))

    def test_claude_settings_copy_checks_grok_until_grok_has_its_own_hook(self):
        # Grok also runs the hooks in ~/.claude/settings.json: "customs.py hook" with no agent.
        out = self.search("best cheap ANC headphones under $100", agent=(), sid="k5")
        self.assertLess(len(out["hookSpecificOutput"]["permissionDecisionReason"]), 250)  # read as Grok's
        grok_home = os.path.join(self.home, ".grok")
        os.makedirs(os.path.join(grok_home, "hooks"))
        with open(os.path.join(grok_home, "hooks", "customs.json"), "w", encoding="utf-8") as f:
            json.dump({"hooks": customs.grok_hooks(SCRIPT)}, f)
        self.assertIsNone(self.search("best cheap ANC headphones under $100", agent=(), sid="k6",
                                      grok_home=grok_home))
        self.assertIsNotNone(self.search("best cheap ANC headphones under $100", sid="k6", grok_home=grok_home))

    def test_claude_code_events_are_still_claude_codes(self):
        out = self.hook({"hook_event_name": "PreToolUse", "session_id": "k7", "tool_name": "WebSearch",
                         "tool_input": {"query": "best laptop under $800"}}, agent=())
        self.assertEqual(out["hookSpecificOutput"]["permissionDecisionReason"], "customs did not send this search.")


class GrokInstall(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.env = dict(os.environ, HOME=self.home, USERPROFILE=self.home, PYTHONIOENCODING="utf-8", NO_COLOR="1",
                        XDG_CONFIG_HOME=os.path.join(self.home, ".config"), CUSTOMS_NO_MODIFY_PATH="1",
                        CUSTOMS_HOME=os.path.join(self.home, ".customs"), CODEX_HOME=os.path.join(self.home, ".codex"),
                        GROK_HOME=os.path.join(self.home, ".grok"))
        for k in ("CUSTOMS_MODE", "MSYSTEM"):
            self.env.pop(k, None)
        self.env["PATH"] = os.pathsep.join(d for d in self.env.get("PATH", "").split(os.pathsep)
                                           if ".customs" not in d and os.path.join(".local", "bin") not in d
                                           and ".grok" not in d)
        self.hooks = os.path.join(self.home, ".grok", "hooks", "customs.json")

    def run_customs(self, *args):
        return subprocess.run([sys.executable, SCRIPT] + list(args), env=self.env, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=120).stdout.decode("utf-8")

    def test_matcher_covers_web_search_fetch_and_mcp_search(self):
        for name in ("web_search", "web_fetch", "WebSearch", "mcp__exa__web_search_exa"):
            self.assertTrue(re.match(customs.GROK_MATCHER, name), name)
        for name in ("run_terminal_command", "read_file", "grep"):
            self.assertFalse(re.match(customs.GROK_MATCHER, name), name)

    def test_not_set_up_without_grok(self):
        self.run_customs("install")
        self.assertFalse(os.path.exists(self.hooks))

    def test_install_doctor_dry_run_and_uninstall(self):
        os.makedirs(os.path.join(self.home, ".grok", "hooks"))  # Grok is detected by its folder
        theirs = os.path.join(self.home, ".grok", "hooks", "mine.json")
        with open(theirs, "w", encoding="utf-8") as f:
            f.write('{"hooks": {"Stop": []}}')
        self.assertIn("customs.json  would be created", self.run_customs("install", "--dry-run"))
        self.assertFalse(os.path.exists(self.hooks))
        out = self.run_customs("install")
        self.assertRegex(out, r"Grok Build\s+hook on, block mode")
        with open(self.hooks, encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertEqual(set(cfg["hooks"]), {"PreToolUse", "PostToolUse", "UserPromptSubmit", "SessionEnd"})
        h = cfg["hooks"]["PreToolUse"][0]["hooks"][0]
        self.assertIn("'hook','grok'", h["args"][-1])  # one program, no shell
        self.assertRegex(self.run_customs("doctor"), r"Grok Build\s+on, and it caught a test guess")
        self.run_customs("uninstall")
        self.assertFalse(os.path.exists(self.hooks))
        self.assertTrue(os.path.exists(theirs))

    def test_uninstall_removes_the_grok_folder_customs_made(self):
        bin_dir = os.path.join(self.home, "bin")  # Grok on PATH, no ~/.grok yet
        os.makedirs(bin_dir)
        exe = os.path.join(bin_dir, "grok.cmd" if os.name == "nt" else "grok")
        with open(exe, "w") as f:
            f.write("@echo off\n" if os.name == "nt" else "#!/bin/sh\n")
        os.chmod(exe, 0o755)
        self.env["PATH"] = bin_dir + os.pathsep + self.env["PATH"]
        self.run_customs("install")
        self.assertTrue(os.path.exists(self.hooks))
        self.run_customs("uninstall", "--all")
        self.assertFalse(os.path.exists(os.path.join(self.home, ".grok")))

if __name__ == "__main__":
    unittest.main()

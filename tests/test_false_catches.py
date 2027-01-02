"""Searches customs held in everyday use and shouldn't have, each with a guess of the same shape it must still catch.
Run: python3 -m unittest discover -s tests"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "customs.py")
sys.path.insert(0, ROOT)
import customs as bf  # noqa: E402


def check(query, **evidence):
    """(what was held, the suggested search)"""
    acted, _, _ = bf.analyze(query, bf.Evidence(**evidence))
    return [f["text"] for f in acted], bf.strip_guesses(query, acted)


class Detection(unittest.TestCase):
    def clear(self, *queries):
        for q in queries:
            with self.subTest(clear=q):
                self.assertEqual(check(q)[0], [])

    def held(self, *cases):
        for q, want in cases:
            with self.subTest(held=q):
                self.assertEqual(check(q)[0], want)

    def test_model_names_are_not_amounts(self):
        self.clear("SIMATIC S7-300 Abkündigung Migration S7-1500 Aufwand Fachkräftemangel",
                   "S7-1200 vs S7-1500 differences", "Airbus A320-200 seat map", "Boeing 737-800 seat map")
        self.held(("rent 700-800 Berlin", ["700", "800"]), ("salary EUR500-800", ["EUR500", "800"]),
                  ("Siemens S7-300 price under $900", ["$900"]))

    def test_ages_are_not_amounts(self):
        self.clear("children under 18 consent rules", "agents terms age minors children under 18 disclose AI",
                   "safety best practices under 18 guidance", "adults aged 25-34 sleep",
                   "18-24 year olds social media use", "people over 65 loneliness", "exercise for adults over 50",
                   "tablets for kids under 10")
        self.held(("best socks under 18", ["18"]), ("toys for kids under 20", ["20"]), ("headphones under 100", ["100"]),
                  ("gifts for women under 50", ["50"]), ("headphones for kids under 20", ["20"]),
                  ("hotels for adults under 100 Berlin", ["100"]), ("jackets for men under 50", ["50"]),
                  ("wine under 16", ["16"]), ("share of people over 65 is 23%", ["23%"]))

    def test_a_loaded_word_inside_a_term_is_the_topic(self):
        year = time.localtime().tm_year  # a past year names an event ("FTX collapse 2022"), so a fixed one goes stale
        self.clear("pomegranate logo voice assistant AI app speech bubble", "bubble tea shop Munich",
                   "Netflix Chaos Monkey Google DiRT disaster recovery testing how it works",
                   "two-way automated phone calls disaster evacuation confirm residents",
                   "disaster relief fund application Germany", "toxic waste disposal rules",
                   "fraud detection API comparison", "toll fraud prevention", "harmful content detection latency",
                   "bubble chart excel", "how to stop scam calls", "credit card fraud statistics Germany",
                   "AI agents try to scam your own business refund abuse free trial abuse",
                   f"AI bubble levels {year - 1}")
        self.held(("is bitcoin a bubble", ["bubble"]), ("housing market bubble", ["bubble"]),
                  ("NFT disaster", ["disaster"]), ("crypto fraud", ["fraud"]), ("is teflon toxic", ["toxic"]),
                  ("is aspartame harmful", ["harmful"]), ("Herbalife scam", ["scam"]),
                  ("housing bubble chart 2026", ["bubble"]), (f"AI bubble levels {year}", ["bubble"]),
                  ("Tesla fraud risk", ["fraud"]), ("Amway fraud cases", ["fraud"]),
                  ("Shein scam messages", ["scam"]), ("Herbalife scam statistics", ["scam"]),
                  ("Temu dangerous substances", ["dangerous"]), ("Shein scam warning", ["scam"]), ("does Temu try to scam you", ["scam"]))

    def test_suggestions_read_like_searches(self):
        for q, want in [("overpriced Berlin apartments", "Berlin apartments price"),
                        ("Munich overpriced apartments", "Munich apartments price"),
                        ("is bitcoin a bubble", "bitcoin trends"), ("housing market bubble", "housing market trends"),
                        ("peloton overpriced", "peloton price")]:
            with self.subTest(q=q):
                self.assertEqual(check(q)[1], want)


class Hook(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.transcript = os.path.join(self.tmp, "t.jsonl")

    def said(self, *content):
        with open(self.transcript, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "user", "message": {"role": "user", "content": list(content)}}) + "\n")

    def search(self, query, mode="block"):
        env = dict(os.environ, CUSTOMS_HOME=os.path.join(self.tmp, "home"), CUSTOMS_MODE=mode, NO_COLOR="1")
        event = {"hook_event_name": "PreToolUse", "session_id": "s", "transcript_path": self.transcript,
                 "tool_name": "WebSearch", "tool_input": {"query": query}}
        r = subprocess.run([sys.executable, SCRIPT, "hook"], input=json.dumps(event), env=env,
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout) if r.stdout.strip() else {}
        hso = out.get("hookSpecificOutput", {})
        return hso.get("permissionDecision"), hso.get("additionalContext", ""), out.get("systemMessage")

    IMAGE = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}

    def test_an_amount_that_may_be_in_the_users_image_is_asked_about_not_stopped(self):
        self.said({"type": "text", "text": "Explain this"}, self.IMAGE)
        for mode in ("block", "warn", "rewrite"):
            with self.subTest(mode=mode):
                decision, context, shown = self.search("Sam Altman backup generators water tanks $1.4 million", mode)
                self.assertIsNone(decision)
                self.assertIsNone(shown)  # not a catch: nothing for the user to see
                self.assertIn('"$1.4 million"', context)
                self.assertIn("can't read images", context)
                self.assertNotIn("customs caught", context)
        self.said({"type": "text", "text": "Show official source"})  # a later question, the same image
        self.assertIsNone(self.search("Google memorandum opinion Apple $20 billion")[0])
        self.assertEqual(self.search("backup generators under $900")[0], "deny")  # a budget is still a guess

    def test_without_an_image_from_the_user_the_amount_is_stopped(self):
        self.said({"type": "text", "text": "Explain this"},
                  {"type": "tool_result", "tool_use_id": "x", "content": [self.IMAGE]})  # a tool's screenshot
        self.assertEqual(self.search("Sam Altman backup generators water tanks $1.4 million")[0], "deny")

    def test_other_ways_an_image_shows_up(self):
        for line in ({"type": "user", "message": {"role": "user", "content": "[Image #1] explain"}},
                     {"type": "attachment", "attachment": {"type": "inlined_image_paths", "paths": ["C:\\up\\1.png"]}},
                     {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
                         {"type": "input_image", "image_url": "data:"}]}}):
            with self.subTest(line=line["type"]):
                self.assertIn("image", [source for source, _ in bf.evidence_from_line(line)])
        side = {"type": "user", "isSidechain": True, "message": {"role": "user", "content": [self.IMAGE]}}
        self.assertEqual(list(bf.evidence_from_line(side)), [])

    def test_a_message_over_8_mb_does_not_stop_the_reading(self):
        self.said(dict(self.IMAGE, source={"type": "base64", "media_type": "image/png", "data": "A" * (9 << 20)}))
        self.said({"type": "text", "text": "My budget is $450"})
        ev, offset = bf.Evidence(), 0
        for _ in range(2):  # each search reads on from where the last one stopped
            offset = bf._scan_file(self.transcript, offset, ev)
        self.assertEqual(offset, os.path.getsize(self.transcript))
        self.assertTrue(ev.images)
        self.assertIn(450.0, ev.user_numbers)

    def test_words_every_search_has_do_not_make_two_searches_the_same(self):
        self.assertFalse(bf.same_topic("gaming laptop price review under $900", "used car price review", "$900"))
        self.assertTrue(bf.same_topic("best laptop under $900", "laptop reviews 2026", "$900"))

    def test_the_note_names_only_a_search_about_the_same_thing(self):
        self.said({"type": "text", "text": "How do companies test for outages?"})
        self.search("Netflix Chaos Monkey outage testing cost $5 million")
        _, context, _ = self.search("time travel testing web app leap year daylight saving")
        self.assertNotIn("Searched instead", context)
        _, context, _ = self.search("Netflix Chaos Monkey outage testing")
        self.assertIn("Searched instead: `Netflix Chaos Monkey outage testing`", context)


if __name__ == "__main__":
    unittest.main()

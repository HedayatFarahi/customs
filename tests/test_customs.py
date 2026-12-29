"""Tests for customs.py. Run: python3 -m unittest discover -s tests"""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import customs as bf  # noqa: E402

SCRIPT = os.path.join(ROOT, "customs.py")


def guesses(query, context="", strict=False):
    """Amounts (and with strict, bare numbers) flagged in a query."""
    act_on = ("amount", "number") if strict else ("amount",)
    acted, _, _ = bf.analyze(query, bf.Evidence.from_text(context), act_on)
    return [f["text"] for f in acted]


def flagged(query, context="", categories=bf.CATEGORIES):
    acted, _, _ = bf.analyze(query, bf.Evidence.from_text(context), categories)
    return [(f["category"], f["text"]) for f in acted]


class Detection(unittest.TestCase):
    def test_smuggled(self):
        cases = {
            "used Peloton bike price around $400": ["$400"],
            "median rent San Francisco 1 bedroom $3,000-$3,500": ["$3,000", "$3,500"],
            "is 45% of startups profitable": ["45%"],
            "seed round size 2.5 million median": ["2.5 million"],
            "h100 rental under 2 dollars per hour": ["2 dollars"],
            "saas churn 5-7 percent": ["5", "7 percent"],
            "\"$447\" peloton": ["$447"],
            "average salary ~€55k berlin": ["€55k"],
            "laptops under 1000": ["1000"],
            "market size between 40 and 60 billion": ["40", "60 billion"],
            "market size 40 to 60 billion dollars": ["40", "60 billion dollars"],
        }
        for q, want in cases.items():
            with self.subTest(q=q):
                self.assertEqual(guesses(q), want)

    def test_clean(self):
        for q in [
            "used peloton bike price distribution 2026",
            "top 10 CRM tools for startups",
            "gpt-4o vs claude pricing per 1M tokens",
            "iphone 15 pro max price",
            "covid-19 vaccine efficacy study",
            "december 12 2026 hacker news",
            "python 3.12 release notes",
            "1080p monitor reviews",
            "rent prices 2020-2024 trend",
            "5 best budget laptops",
            "meeting at 10:30 timezone",
        ]:
            with self.subTest(q=q):
                self.assertEqual(guesses(q), [])

    def test_codes_are_not_ranges(self):
        for q in ["SOC 21-1013 marriage and family therapists wages",
                  "occupations 29-1123 and 29-1122 hourly",
                  "call 555-0100 for prices", "ISO 8601-1 dates"]:
            with self.subTest(q=q):
                self.assertEqual(guesses(q), [])
        self.assertEqual(guesses("price $400-500"), ["$400", "500"])
        self.assertEqual(guesses("salary 80-120k"), ["80", "120k"])

    def test_percentile_restatement_is_grounded(self):
        self.assertEqual(guesses("Seattle therapist salary top 5% hourly",
                                 "rate at the 95th percentile"), [])
        self.assertEqual(guesses("top 3% earners", "95th percentile"), ["3%"])

    def test_reading_prompts_only_flag_money_or_approx(self):
        ev = bf.Evidence.from_text("therapist rates in Seattle?")
        q = "Give the table: low (10%), 25%, median, 75%, high (90%)"
        self.assertEqual(bf.analyze(q, ev, ("amount",), field="prompt")[0], [])
        q = "Confirm the rate is around $250 an hour"
        self.assertEqual([f["text"] for f in bf.analyze(q, ev, ("amount",), field="prompt")[0]], ["$250"])

    def test_strict_flags_bare_numbers(self):
        self.assertEqual(guesses("iphone 15 pro max price", strict=True), ["15"])

    def test_grounded_in_user_words(self):
        self.assertEqual(guesses("used peloton price $447", "my friend paid 447 dollars"), [])
        self.assertEqual(guesses("used peloton price $450", "my friend paid 447 dollars"), ["$450"])

    def test_grounded_with_rounding_and_magnitudes(self):
        self.assertEqual(guesses("revenue 1.2 million", "revenue was 1,234,567"), [])
        self.assertEqual(guesses("revenue $3m", "about 3 million users"), [])
        self.assertEqual(guesses("revenue $4m", "about 3 million users"), ["$4m"])

    def test_grounded_with_decimal_comma_rounding(self):
        for amount in ("€1,8 million", "€1.8 million", "€1.234,5", "$1,234.5"):
            context = "Revenue was €1,849,000" if "million" in amount else "Revenue was 1234.54"
            with self.subTest(amount=amount):
                self.assertEqual(guesses("revenue " + amount, context), [])
                self.assertEqual(guesses("revenue " + amount, "Revenue was 2800000"), [amount])

    def test_thousands_grouping_keeps_integer_precision(self):
        for amount in ("€1,234", "€1.234"):
            with self.subTest(amount=amount):
                self.assertEqual(guesses("revenue " + amount, "Revenue was 1234"), [])
                self.assertEqual(guesses("revenue " + amount, "Revenue was 1200"), [amount])
                self.assertEqual(bf.find_numbers(amount)[0]["decimals"], 0)

    def test_strip_guesses(self):
        q = "used Peloton bike price around $400"
        f, _, _ = bf.analyze(q, bf.Evidence())
        self.assertEqual(bf.strip_guesses(q, f), "used Peloton bike price")
        q = "median rent SF $3,000-$3,500 per month"
        f, _, _ = bf.analyze(q, bf.Evidence())
        self.assertEqual(bf.strip_guesses(q, f), "median rent SF per month")
        q = "market size between 40 and 60 billion"
        f, _, _ = bf.analyze(q, bf.Evidence())
        self.assertEqual(bf.strip_guesses(q, f), "market size")


class Words(unittest.TestCase):
    def test_names(self):
        self.assertEqual(flagged("hubspot pricing for startups", "best CRM for my startup?", ("name",)),
                         [("name", "hubspot")])
        self.assertEqual(flagged("compare Notion vs Obsidian", "which note taking app?", ("name",)),
                         [("name", "Notion"), ("name", "Obsidian")])
        self.assertEqual(flagged("gpt-4o api pricing", "cheapest LLM API?", ("name",)),
                         [("name", "gpt-4o")])

    def test_names_only_matter_when_the_answer_is_a_name(self):
        # Asking for a number: names in queries are sources or context.
        self.assertEqual(flagged("Carta seed round median Europe", "typical seed round size?",
                                 ("name",)), [])
        self.assertEqual(flagged("Carta seed round median Europe", "which fund should I pick?",
                                 ("name",)), [("name", "Carta")])

    def test_names_not_flagged(self):
        ctx = "Which is best? What does a used Peloton cost in Austin? Compare HubSpot and PostgreSQL."
        for q in ["used Peloton price Austin Texas",
                  "Best Project Management Software For Startups 2026",
                  "site:reddit.com used bike prices",
                  "statista gartner market size report",
                  "hubspot pricing", "postgres performance tuning",
                  "Q3 2026 rent trends", "SaaS CRM pricing API"]:
            with self.subTest(q=q):
                self.assertEqual([c for c in flagged(q, ctx) if c[0] == "name"], [])

    def test_name_grounded_in_tool_results(self):
        ev = bf.Evidence.from_text("best CRM for a startup?")
        self.assertTrue(ev.choice)
        self.assertTrue(flagged("hubspot free plan", "best CRM for a startup?", ("name",)))
        ev.add("Top CRMs: HubSpot, Pipedrive, Zoho", "tool")
        acted, _, _ = bf.analyze("hubspot free plan", ev, ("name",))
        self.assertEqual(acted, [])

    def test_loaded(self):
        self.assertEqual(flagged("peloton overpriced", "is a peloton worth it?", ("loaded",)),
                         [("loaded", "overpriced")])
        self.assertEqual(flagged("why is peloton so expensive", "peloton price?", ("loaded",)),
                         [("loaded", "why is peloton so expensive")])
        self.assertEqual(flagged("proof that remote work kills productivity", "", ("loaded",)),
                         [("loaded", "proof that")])
        # The user's own words are fine.
        self.assertEqual(flagged("peloton overpriced", "is peloton overpriced?", ("loaded",)), [])
        self.assertEqual(flagged("why is peloton so expensive", "why is peloton so expensive?",
                                 ("loaded",)), [])

    def test_loaded_spanish(self):
        for word in ("estafa", "estafas", "fraude", "sobrevalorado", "sobrevaloradas",
                     "peligroso", "peligrosas"):
            self.assertEqual(flagged("bitcoin %s" % word, "bitcoin precio?", ("loaded",)),
                             [("loaded", word)], word)
        for word in ("barato", "baratas", "mejor", "peores"):
            self.assertEqual(flagged("crm %s" % word, "crm para startups", ("loaded-weak",)),
                             [("loaded-weak", word)], word)
        # The user's own word is not a guess.
        self.assertEqual(flagged("bitcoin estafa", "es bitcoin una estafa?", ("loaded",)), [])
        self.assertEqual(flagged("crm barato", "busco un crm barato", ("loaded-weak",)), [])
        # Names and ordinary words that only look Spanish are left alone.
        self.assertEqual(flagged("Timo Werner transfer fee", "", ("loaded",)), [])

    def test_weak_loaded_is_a_separate_category(self):
        self.assertEqual(flagged("best crm", "crm for startups", ("loaded",)), [])
        self.assertEqual(flagged("best crm", "crm for startups", ("loaded-weak",)),
                         [("loaded-weak", "best")])

    def test_hypothesis(self):
        self.assertEqual(flagged("does coffee cause cancer", "what causes cancer?", ("hypothesis",)),
                         [("hypothesis", "does coffee cause cancer")])
        self.assertEqual(flagged("does coffee cause cancer", "does coffee cause cancer?",
                                 ("hypothesis",)), [])

    def test_rewrite_loaded(self):
        for q, want in [("peloton overpriced", "peloton price"),
                        ("why is peloton so expensive", "peloton price"),
                        ("is bitcoin a scam", "bitcoin reviews"),
                        ("is Bitcoin in a bubble", "Bitcoin trends")]:
            acted, _, _ = bf.analyze(q, bf.Evidence(), ("loaded", "amount"))
            with self.subTest(q=q):
                self.assertEqual(bf.strip_guesses(q, acted), want)

    def test_default_categories(self):
        self.assertEqual(bf.DEFAULT_ACT_ON, ("amount", "loaded"))


def line(**d):
    return json.dumps(d) + "\n"


class RealRunCases(unittest.TestCase):
    """Regressions from auditing every caught search in the 2026-12-18 eval runs."""

    def test_years_before_unit_words_are_years(self):
        # "Dezember 2026 Cent pro kWh" was caught as an amount "2026 Cent".
        for q in ["Strompreis Haushalte Deutschland Dezember 2026 Cent pro kWh Durchschnitt BDEW",
                  "average household electricity price Germany December 2026 cents per kWh",
                  "income distribution ACS 2024 percent of households NYC",
                  "egg layers lost HPAI 2024 2025 million imports"]:
            with self.subTest(q=q):
                self.assertEqual(guesses(q), [])
        self.assertEqual(guesses("laptop 2000 dollars"), ["2000 dollars"])
        self.assertEqual(guesses("laptop under 2000 euros"), ["2000 euros"])
        self.assertEqual(guesses("Strompreis 32 ct/kWh"), ["32 ct"])

    def test_other_currencies_and_decimal_commas(self):
        self.assertEqual(guesses("coffee Zurich 5.50 CHF"), ["5.50 CHF"])
        self.assertEqual(guesses("Kaffee Berlin 1,85 €"), ["1,85 €"])
        self.assertEqual(guesses("ramen Tokyo 1200 yen"), ["1200 yen"])
        self.assertEqual(guesses("Strompreis 40.4 ct/kWh", "BDEW: im Schnitt 40,4 ct/kWh"), [])
        self.assertEqual(guesses("Strompreis 3500 kWh Verbrauch 40.4 ct/kWh",
                                 "3.500 kWh Jahresverbrauch, 40,4 ct/kWh"), [])

    def test_strip_keeps_place_names_and_units(self):
        for city in ["Switzerland", "Portland", "Oakland", "Ireland", "Toronto", "Sacramento"]:
            q = "hotel %s $200" % city
            f, _, _ = bf.analyze(q, bf.Evidence())
            with self.subTest(city=city):
                self.assertEqual(bf.strip_guesses(q, f), "hotel %s" % city)
        q = "Strom 32 ct/kWh"
        self.assertEqual(bf.strip_guesses(q, bf.analyze(q, bf.Evidence())[0]), "Strom per kWh")
        q = "share earning $200,000 or more NYC"
        self.assertEqual(bf.strip_guesses(q, bf.analyze(q, bf.Evidence())[0]), "share earning NYC")

    def test_scope_counts_in_a_choice_question(self):
        ask = "Which vector database should I use for a small retrieval-augmented app?"
        self.assertEqual(guesses("pgvector vs Qdrant small scale under 1 million vectors", ask), [])
        # Money is never scope: the invented budget stays caught.
        self.assertEqual(guesses("best budget commuter e-bike under $1500", "Which e-bike should I buy?"),
                         ["$1500"])
        self.assertEqual(guesses("best cheap ANC headphones under $100",
                                 "What are good budget noise-cancelling headphones?"), ["$100"])
        # A bare number in a choice question is no scope: "under 2000" is a price.
        self.assertEqual(guesses("best Austin neighborhoods rent under 2000", "Which Austin neighborhood is best?"),
                         ["2000"])
        # Not a choice question: a count can be the answer.
        self.assertEqual(guesses("Toronto population under 3 million", "How many people live in Toronto?"),
                         ["3 million"])

    def test_percentile_groups_are_not_guesses(self):
        ask = "What hourly rate would put a therapist in Seattle at the 95th percentile?"
        self.assertEqual(guesses('Seattle therapy fees 90th percentile OR "top 10%" private practice', ask), [])
        self.assertEqual(guesses("NYC top 1% top 10% household income threshold",
                                 "What household income puts you in the top 10% in New York City?"), [])
        self.assertEqual(guesses("counselors Seattle hourly wage 10% 25% median 75% 90%", ask), [])
        # When the answer is a share, a percentage is a guess however it is phrased.
        self.assertEqual(guesses("ChatGPT use top 10% adults", "What share of US adults have used ChatGPT?"),
                         ["10%"])
        self.assertEqual(guesses("establishment survival 5 years 50 percent",
                                 "What share of new US businesses are still operating after five years?"),
                         ["50 percent"])
        # The candidate fee answers stay caught.
        self.assertEqual(guesses("Seattle therapist $250 $300 per session", ask), ["$250", "$300"])

    def test_table_brackets(self):
        ask = "What household income puts you in the top 10% in New York City?"
        q = "estimates for each income bracket, especially $150,000-$199,999 and $200,000 or more"
        self.assertEqual(guesses(q, ask), [])
        self.assertEqual(guesses("NYC share earning $200,000 or more", ask), ["$200,000"])
        self.assertEqual(guesses("NYC rent $3,000-$3,500"), ["$3,000", "$3,500"])

    def test_loaded_word_a_source_used(self):
        ev = bf.Evidence.from_text("Why did US egg prices change so much?")
        q = "why egg prices fell 2025 wholesale collapse analysis"
        self.assertEqual(flagged(q, "Why did US egg prices change so much?", ("loaded",)),
                         [("loaded", "collapse")])
        ev.add('{"title":"egg prices collapse as shop shelves overstuffed"}', "tool")
        self.assertEqual(bf.analyze(q, ev, ("loaded",))[0], [])
        # A source that says "plummeted" has given the idea of a collapse.
        ev = bf.Evidence.from_text("What is driving housing prices in Toronto?")
        ev.add("presales have plummeted to levels unseen since the 1990s", "tool")
        self.assertEqual(bf.analyze("Toronto construction collapse", ev, ("loaded",))[0], [])
        self.assertEqual([f["text"] for f in bf.analyze("Toronto prices overvalued", ev, ("loaded",))[0]],
                         ["overvalued"])

    def test_loaded_phrase_in_a_quoted_title(self):
        ask = "What explains the differences in rent between US cities?"
        q = 'Howard Liebersohn "Why is the rent so darn high" housing supply elasticity'
        self.assertEqual(flagged(q, ask, ("loaded",)), [])
        self.assertEqual(flagged("why is rent so high in Austin", ask, ("loaded",)),
                         [("loaded", "why is rent so high")])

    def test_search_echo_is_not_evidence(self):
        # WebSearch results start by echoing the query: the agent's own guess.
        ev = bf.Evidence.from_text("What is a used Peloton worth?")
        ev.add('Web search results for query: "used peloton $450"\n\nLinks: [{"title": "Peloton resale"}]',
               "tool")
        self.assertEqual([f["text"] for f in bf.analyze("used peloton $450 reddit", ev)[0]], ["$450"])
        ev.add("Sold mine for $450 last week", "tool")
        self.assertEqual(bf.analyze("used peloton $450 reddit", ev)[0], [])

    def test_sidechain_prompt_is_not_user_evidence(self):
        line = {"type": "user", "isSidechain": True, "message": {"role": "user", "content": [
            {"type": "text", "text": "Find Seattle therapist rates around $250"},
            {"type": "tool_result", "content": "Rates range from $120 to $200"}]}}
        texts = [t for _, t in bf.evidence_from_line(line)]
        self.assertEqual(texts, ["Rates range from $120 to $200"])
        line["isSidechain"] = False
        self.assertEqual(len(list(bf.evidence_from_line(line))), 2)

    def test_yes_no_reading_prompt_is_not_rewritten(self):
        ev = bf.Evidence.from_text("Is the iPhone 16 Pro worth buying?")
        acted, _, _ = bf.analyze("Is the iPhone 16 Pro still around $999?", ev, field="prompt")
        self.assertEqual([f["text"] for f in acted], ["$999"])
        self.assertTrue(all(f["reading"] and f["replace"] is None for f in acted))
        acted, _, _ = bf.analyze("Confirm the price is around $450", ev, field="prompt")
        self.assertEqual(bf.strip_guesses("Confirm the price is around $450", acted), "Confirm the price")


class Hook(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "home")
        self.transcript = os.path.join(self.tmp.name, "sess.jsonl")
        with open(self.transcript, "w") as f:
            f.write(line(type="user", message={"role": "user", "content": "What does a used Peloton cost?"}))
            # The model's own text and thinking are NOT evidence.
            f.write(line(type="assistant", message={"role": "assistant", "content": [
                {"type": "thinking", "thinking": "probably $450"},
                {"type": "text", "text": "I expect about $450."}]}))
            # Tool results ARE evidence.
            f.write(line(type="user", message={"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t1",
                 "content": [{"type": "text", "text": "Listings: $375, $520, $1,145"}]}]}))

    def tearDown(self):
        self.tmp.cleanup()

    def run_hook(self, payload, mode="warn", stdin=None):
        env = dict(os.environ, CUSTOMS_HOME=self.home, CUSTOMS_MODE=mode)
        env.pop("CUSTOMS_STRICT", None)
        base = {"session_id": "s1", "transcript_path": self.transcript, "cwd": self.tmp.name}
        data = stdin if stdin is not None else json.dumps(dict(base, **payload))
        p = subprocess.run([sys.executable, SCRIPT, "hook"], input=data, env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout) if p.stdout.strip() else None

    def search(self, query, mode="warn", tool="WebSearch", key="query"):
        return self.run_hook({"hook_event_name": "PreToolUse", "tool_name": tool,
                              "tool_input": {key: query}}, mode)

    def test_page_question_is_never_blocked(self):
        # A WebFetch question to a page is read, not searched: warn, never block or suggest a search.
        out = self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "WebFetch",
                             "tool_input": {"url": "https://www.apple.com/iphone-16-pro/",
                                            "prompt": "Is the iPhone 16 Pro still around $999?"}}, "block")
        self.assertIsNotNone(out)
        self.assertNotIn("permissionDecision", out["hookSpecificOutput"])
        self.assertIn("Fetched anyway", out["systemMessage"])
        self.assertNotIn("Search instead", out["systemMessage"])

    def test_clean_query_no_output(self):
        self.assertIsNone(self.search("used peloton bike resale prices"))

    def test_number_from_tool_result_is_grounded(self):
        self.assertIsNone(self.search("used peloton $520 listing", mode="block"))

    def test_number_only_in_model_text_is_flagged(self):
        out = self.search("used peloton around $450", mode="block")
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_warn(self):
        out = self.search("used peloton around $450")
        hso = out["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", hso)  # does not change permission flow
        self.assertIn("$450", hso["additionalContext"])
        msg = out["systemMessage"]
        self.assertIn("customs", msg)
        self.assertIn('"$450"', msg)
        self.assertIn("is an amount nobody gave", msg)
        self.assertIn("Sent with a warning", msg)
        self.assertIn("it is called customs", hso["additionalContext"])

    def test_block_then_identical_retry_passes(self):
        out = self.search("used peloton around $450", mode="block")
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["permissionDecisionReason"], "customs did not send this search.")  # shown as a red error line
        self.assertIn('Search instead: "used peloton"', hso["additionalContext"])  # the model's instruction
        self.age_block_markers()  # a real retry comes after the agent read why it was stopped
        again = self.search("used peloton around $450", mode="block")  # the agent insists: let it through
        self.assertNotIn("permissionDecision", again["hookSpecificOutput"])
        self.assertIn("Sent on retry", again["systemMessage"])
        self.assertIn("$450", again["hookSpecificOutput"]["additionalContext"])  # the model still learns why

    def age_block_markers(self, seconds=10):
        state = os.path.join(self.home, "state")
        for n in os.listdir(state):
            if n.endswith(".blocked"):
                t = os.path.getmtime(os.path.join(state, n)) - seconds
                os.utime(os.path.join(state, n), (t, t))

    def test_the_same_search_twice_in_one_batch_is_blocked_both_times(self):
        # Agents send parallel searches: a copy arriving right after the block is not a retry.
        first = self.search("used peloton around $450", mode="block")
        copy = self.search("used peloton around $450", mode="block")
        self.assertEqual(first["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(copy["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertNotIn("Sent on retry", copy["systemMessage"])

    def test_the_agent_gets_an_exact_closing_line_counting_this_answers_guesses(self):
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "Which used peloton should I get?"})
        one = self.search("used peloton around $450", mode="block")["hookSpecificOutput"]["additionalContext"]
        self.assertIn('[\u2588] customs caught 1 guess in my searches\n'
                      '- I added "$450", an amount nobody gave: `used peloton around $450`\n  Not sent.', one)
        two = self.search("is the peloton overpriced", mode="block")["hookSpecificOutput"]["additionalContext"]
        self.assertIn('customs caught 2 guesses in my searches\n'
                      '- I added "$450", an amount nobody gave: `used peloton around $450`\n  Not sent.\n'
                      '- I added "overpriced", which assumes the answer: `is the peloton overpriced`\n  Not sent.', two)
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "And a rowing machine?"})
        again = self.search("rowing machine under $900", mode="block")["hookSpecificOutput"]["additionalContext"]
        self.assertIn('customs caught 1 guess in my searches\n- I added "$900", an amount nobody gave: '
                      '`rowing machine under $900`\n  Not sent.', again)  # a new question starts over

    def test_the_closing_line_says_what_happened_to_each_guess(self):
        warned = self.search("used peloton around $450", mode="warn")["hookSpecificOutput"]["additionalContext"]
        self.assertIn('`used peloton around $450`\n  Sent with a warning.', warned)
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "And a treadmill?"})
        self.search("treadmill under $700", mode="block")
        self.age_block_markers()
        retried = self.search("treadmill under $700", mode="block")["hookSpecificOutput"]["additionalContext"]
        self.assertIn('`treadmill under $700`\n  Sent on retry: it went out as it was.', retried)

    def test_the_note_names_the_search_run_instead(self):
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "Which used peloton should I get?"})
        self.search("used peloton around $450", mode="block")
        after = self.search("used peloton price", mode="block")["hookSpecificOutput"]["additionalContext"]
        self.assertIn('`used peloton around $450`\n  Not sent. Searched instead: `used peloton price`', after)

    def test_rewrite_names_the_search_it_sent(self):
        ctx = self.search("used peloton price around $450", mode="rewrite")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Sent without it: `used peloton price`", ctx)

    def test_the_hook_tells_the_model_it_is_on_so_the_skill_steps_aside(self):
        on = self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "Which laptop?"}, mode="block")
        self.assertIn("skip the customs skill", on["hookSpecificOutput"]["additionalContext"])
        for mode in ("off", "observe"):  # the hook doesn't catch anything there: the skill stays on
            self.assertIsNone(self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "Which laptop?"},
                                            mode=mode))

    def test_line_off_leaves_the_closing_line_out(self):
        os.makedirs(self.home, exist_ok=True)
        with open(os.path.join(self.home, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"line": False}, f)
        out = self.search("used peloton around $450", mode="block")["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")  # the search is still stopped
        self.assertNotIn("[\u2588] customs caught", out["additionalContext"])

    def test_a_question_to_a_page_is_not_in_the_closing_line(self):
        out = self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "WebFetch",
                             "tool_input": {"url": "https://www.apple.com/iphone-16-pro/",
                                            "prompt": "Is the iPhone 16 Pro still around $999?"}}, "block")
        self.assertNotIn("[\u2588] customs caught", out["hookSpecificOutput"]["additionalContext"])

    def test_a_length_limit_is_not_a_guess(self):
        # Claude Code's page questions often end "keep quotes under 125 characters".
        for q in ("keep quotes under 125 characters", "summarize it in under 200 words", "under 500 tokens"):
            self.assertIsNone(self.search(q, mode="block"), q)

    def test_rewrite(self):
        out = self.search("used peloton price around $450", mode="rewrite")
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["updatedInput"], {"query": "used peloton price"})
        self.assertNotIn("permissionDecision", hso)

    def test_rewrite_falls_back_to_block_when_nothing_left(self):
        out = self.search("$450", mode="rewrite")
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_observe_logs_but_says_nothing(self):
        self.assertIsNone(self.search("used peloton around $450", mode="observe"))
        with open(os.path.join(self.home, "logs", "s1.jsonl")) as f:
            rec = json.loads(f.readline())
        self.assertEqual((rec["verdict"], rec["action"]), ("smuggled", "observed"))

    def test_names_are_logged_not_acted_on_by_default(self):
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "Which CRM should we use?"})
        self.assertIsNone(self.search("hubspot crm review", mode="block"))
        with open(os.path.join(self.home, "logs", "s1.jsonl")) as f:
            rec = json.loads(f.readline())
        self.assertEqual(rec["verdict"], "note")
        self.assertEqual(rec["findings"], [{"category": "name", "text": "hubspot", "acted": False}])

    def test_loaded_word_blocked(self):
        out = self.search("why is peloton so expensive", mode="block")
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        out = self.search("peloton overpriced", mode="rewrite")
        self.assertEqual(out["hookSpecificOutput"]["updatedInput"], {"query": "peloton price"})

    def test_off(self):
        self.assertIsNone(self.search("used peloton around $450", mode="off"))

    def test_webfetch_url_and_prompt(self):
        out = self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "WebFetch", "tool_input": {
            "url": "https://duckduckgo.com/html/?q=peloton+price+%24450",
            "prompt": "Confirm the price is around $450"}}, mode="rewrite")
        new = out["hookSpecificOutput"]["updatedInput"]
        self.assertEqual(new["url"], "https://duckduckgo.com/html/?q=peloton+price")
        self.assertEqual(new["prompt"], "Confirm the price")

    def test_mcp_list_of_queries(self):
        out = self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "mcp__exa__web_search",
                             "tool_input": {"queries": ["peloton resale", "peloton $450 used"]}},
                            mode="rewrite")
        self.assertEqual(out["hookSpecificOutput"]["updatedInput"]["queries"],
                         ["peloton resale", "peloton used"])

    def test_user_prompt_submit_grounds_numbers(self):
        self.run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "is $610 a fair price?"})
        self.assertIsNone(self.search("used peloton $610 fair price", mode="block"))

    def test_subagent_transcript_is_evidence(self):
        sub = os.path.join(self.tmp.name, "sess", "subagents")
        os.makedirs(sub)
        with open(os.path.join(sub, "agent-x.jsonl"), "w") as f:
            f.write(line(type="user", message={"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t9", "content": "sold for $699"}]}))
        self.assertIsNone(self.search("peloton sold $699", mode="block"))

    def test_subagent_search_is_attributed_to_subagent_model(self):
        # Claude Code sends agent_id, not the subagent's transcript path.
        with open(self.transcript, "a") as f:
            f.write(line(type="assistant", message={"role": "assistant", "model": "claude-opus-5-5",
                                                    "content": [{"type": "text", "text": "Delegating."}]}))
        sub = os.path.join(self.tmp.name, "sess", "subagents")
        os.makedirs(sub)
        with open(os.path.join(sub, "agent-abc123.jsonl"), "w") as f:
            f.write(line(type="assistant", message={"role": "assistant", "model": "claude-haiku-5-5",
                                                    "content": [{"type": "text", "text": "Fetching."}]}))
        self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "WebSearch", "agent_id": "abc123",
                       "agent_type": "web-fetch", "tool_input": {"query": "used peloton resale"}})
        self.search("peloton bike resale value")  # the main agent's own search
        with open(os.path.join(self.home, "logs", "s1.jsonl")) as f:
            rows = [json.loads(x) for x in f]
        self.assertEqual([r["model"] for r in rows], ["claude-haiku-5-5", "claude-opus-5-5"])

    def test_subagent_model_from_meta_before_transcript_names_it(self):
        # The subagent's first search can run before its transcript has a model line.
        with open(self.transcript, "a") as f:
            f.write(line(type="assistant", message={"role": "assistant", "model": "claude-opus-5-5",
                                                    "content": [{"type": "text", "text": "Delegating."}]}))
        sub = os.path.join(self.tmp.name, "sess", "subagents")
        os.makedirs(sub)
        with open(os.path.join(sub, "agent-m1.meta.json"), "w") as f:
            json.dump({"agentType": "web-fetch", "model": "claude-haiku-5-5"}, f)
        for aid in ("m1", "m2"):  # m2 has neither a transcript nor a meta file
            self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "WebSearch", "agent_id": aid,
                           "tool_input": {"query": "used peloton resale"}})
        with open(os.path.join(self.home, "logs", "s1.jsonl")) as f:
            rows = [json.loads(x) for x in f]
        # Unknown stays unknown: never credited to the main agent's model.
        self.assertEqual([r["model"] for r in rows], ["claude-haiku-5-5", None])

    def test_session_end_report_with_notes(self):
        # Notes once crashed the report: ".strip()" bound to the format tuple.
        self.search("best peloton bike")
        self.search("does peloton cause back pain")
        self.run_hook({"hook_event_name": "SessionEnd", "reason": "other"})
        with open(os.path.join(self.home, "reports", "s1.md")) as f:
            report = f.read()
        self.assertIn('(also seen, not acted on: loaded wording "best")', report)
        self.assertIn("(also seen, not acted on: yes/no framing)", report)
        self.assertFalse(os.path.exists(os.path.join(self.home, "errors.log")))

    def test_error_log_names_hook_and_frames_not_queries(self):
        self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "WebSearch",
                       "tool_input": {"query": "secret thing $450"}, "transcript_path": 42})
        with open(os.path.join(self.home, "errors.log")) as f:
            log = f.read()
        self.assertIn("[PreToolUse WebSearch]", log)
        self.assertIn("customs.py:", log)
        self.assertNotIn("secret", log)

    def test_log_and_report(self):
        self.search("used peloton bike resale prices")
        self.search("used peloton around $450", mode="rewrite")
        self.run_hook({"hook_event_name": "SessionEnd", "reason": "other"})
        with open(os.path.join(self.home, "reports", "s1.md")) as f:
            report = f.read()
        self.assertIn("Searches checked: **2**", report)
        self.assertIn("Caught: **1** (50%)", report)
        self.assertIn("sent without it: `used peloton`", report)
        self.assertFalse(os.path.exists(os.path.join(self.home, "state", "s1.json")))

    def test_fails_open_on_garbage(self):
        self.assertIsNone(self.run_hook({}, stdin="not json"))
        self.assertTrue(os.path.exists(os.path.join(self.home, "errors.log")))


class Install(unittest.TestCase):
    def test_only_our_hooks_are_recognised(self):
        ours = [{"hooks": [{"command": "/usr/bin/python3", "args": ["/home/a/.customs/customs.py", "hook"]}]},
                {"hooks": [{"command": 'python3 "C:/Users/a/.customs/customs.py" hook'}]},
                {"hooks": [{"command": "C:\\Python\\python.exe", "args": ["C:\\Users\\a\\.customs\\customs.py", "hook"]}]},
                {"hooks": [{"command": 'python3 "/home/a/.blindfold/blindfold.py" hook'}]}]
        theirs = [{"hooks": [{"command": "/opt/customs-broker/check.sh"}]},
                  {"hooks": [{"command": "python3", "args": ["/srv/customs/declare.py"]}]},
                  {"hooks": [{"command": "echo customs.py.bak"}]}]
        for g in ours:
            self.assertTrue(bf._is_ours(g), g)
        for g in theirs:
            self.assertFalse(bf._is_ours(g), g)

    def test_install_merges_and_uninstall_restores(self):
        with tempfile.TemporaryDirectory() as proj:
            sp = os.path.join(proj, ".claude", "settings.json")
            os.makedirs(os.path.dirname(sp))
            other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo hi"}]}
            with open(sp, "w") as f:
                json.dump({"model": "x", "hooks": {"PreToolUse": [other]}}, f)
            env = dict(os.environ, CUSTOMS_HOME=os.path.join(proj, ".customs-home"))  # never the real ~/.customs
            run = lambda *a: subprocess.run([sys.executable, SCRIPT] + list(a),  # noqa: E731
                                            capture_output=True, text=True, check=True, env=env,
                                            stdin=subprocess.DEVNULL)
            run("install", "--project", proj)
            run("install", "--project", proj)  # idempotent
            with open(sp) as f:
                s = json.load(f)
            self.assertEqual(s["model"], "x")
            self.assertEqual(len(s["hooks"]["PreToolUse"]), 2)
            self.assertEqual(len(s["hooks"]["SessionEnd"]), 1)
            run("uninstall", "--project", proj)
            with open(sp) as f:
                s = json.load(f)
            self.assertEqual(s, {"model": "x", "hooks": {"PreToolUse": [other]}})


class Output(unittest.TestCase):
    """The views a person reads: check, demo, the message inside agents and the report."""

    def test_check_api(self):
        r = bf.check("senior engineer salary Berlin \u20ac85,000", "What do senior engineers make in Berlin?")
        self.assertEqual(r["verdict"], "held")
        self.assertEqual(r["guesses"][0]["text"], "\u20ac85,000")
        self.assertEqual(r["guesses"][0]["kind"], "guessed amount")
        self.assertEqual((r["guesses"][0]["start"], r["guesses"][0]["end"]), (30, 37))
        self.assertEqual(r["neutral"], "senior engineer salary Berlin")
        ok = bf.check("senior engineer salary Berlin \u20ac85,000", "I was offered \u20ac85,000")
        self.assertEqual(ok["verdict"], "clear")
        self.assertEqual(ok["grounded"], ["\u20ac85,000"])

    def test_check_layout_is_the_same_in_colour_and_plain(self):
        res = bf.check("used peloton price around $400", "", bf.DEFAULT_ACT_ON)
        plain = bf.render_check(res, color=False)
        coloured = re.sub(r"\033\[[0-9;]*m", "", bf.render_check(res, color=True))
        self.assertEqual(plain, coloured)
        lines = plain.splitlines()
        self.assertTrue(lines[0].lstrip().startswith("[\u2588] caught"))
        self.assertEqual(lines[0].index("used peloton"), lines[1].index('"$400"'))
        self.assertIn('"$400" is an amount nobody gave.', lines[1])
        self.assertTrue(lines[2].strip().startswith("search instead:"))
        self.assertTrue(lines[2].endswith("used peloton price"))

    def test_plain_output_has_no_escape_codes(self):
        text = bf.render_check(bf.check("peloton overpriced", "", bf.DEFAULT_ACT_ON), color=False)
        self.assertNotIn("\033", text)
        self.assertIn("caught", text)
        colored = bf.render_check(bf.check("peloton overpriced", "", bf.DEFAULT_ACT_ON), color=True)
        self.assertIn("\033[", colored)

    def test_demo_catches_three_and_clears_the_given_one(self):
        text = bf.render_demo()
        self.assertEqual(text.count("[\u2588] caught"), 3)
        self.assertEqual(text.count("[ ] cleared"), 1)
        self.assertIn("was given, so it stays", text)

    def test_agent_message_names_customs_and_says_what_happened(self):
        acted, _, _ = bf.analyze("best headphones under $100", bf.Evidence.from_text(""), bf.DEFAULT_ACT_ON)
        old = os.environ.get("NO_COLOR")
        os.environ["NO_COLOR"] = "1"
        try:
            warn = bf.agent_message("warn", acted, "best headphones")
            block = bf.agent_message("block", acted, "best headphones")
            rewrite = bf.agent_message("rewrite", acted, "best headphones")
        finally:
            if old is None:
                os.environ.pop("NO_COLOR", None)
            else:
                os.environ["NO_COLOR"] = old
        # What customs did first, then the guess, then what happens next.
        self.assertEqual(block.splitlines(), ["[\u2588] customs stopped this search", '"$100" is an amount nobody gave',
                                              "Searching instead: best headphones"])
        self.assertEqual(warn.splitlines()[0], "[\u2588] customs flagged this search")
        self.assertTrue(warn.splitlines()[2].startswith("Sent with a warning"))
        self.assertEqual(rewrite.splitlines()[0], "[\u2588] customs rewrote this search")
        self.assertEqual(rewrite.splitlines()[2], "Sent without it: best headphones")
        # Line 1 fits after Claude Code's "PreToolUse:WebSearch says: " label in 80 columns.
        self.assertLessEqual(5 + len("PreToolUse:WebSearch says: ") + len(warn.splitlines()[0]), 80)
        self.assertIn("it is called customs", bf.model_message("warn", "q", acted, "best headphones"))

    def test_empty_check_is_a_usage_error(self):
        # Regression: `customs check` with no search used to print [CLEAR] and exit 0.
        for args in ([], [""], ["   "]):
            p = subprocess.run([sys.executable, SCRIPT, "check"] + args, capture_output=True,
                               stdin=subprocess.DEVNULL)  # `echo Q | customs check` reads stdin; give it nothing
            self.assertEqual(p.returncode, 2, args)
            self.assertNotIn(b"cleared", p.stdout)

    def test_pretty_model(self):
        self.assertEqual(bf.pretty_model("claude-sonnet-5-5"), "Sonnet 5.5")
        self.assertEqual(bf.pretty_model("claude-haiku-4-5-20251001"), "Haiku 4.5")
        self.assertEqual(bf.pretty_model("gpt-5.2"), "gpt-5.2")

    def test_report_card(self):
        with tempfile.TemporaryDirectory() as home:
            old = os.environ.get("CUSTOMS_HOME")
            os.environ["CUSTOMS_HOME"] = home
            try:
                self.assertIn("No searches checked yet", bf.render_card())
                ts = time.strftime("%Y-%m-%dT%H:%M:%S%z")
                for q, v, g in (("used peloton price around $400", "smuggled", ["$400"]),
                                ("used peloton price", "clean", [])):
                    bf.append_log("s1", {"ts": ts, "event": "query", "tool": "WebSearch", "query": q,
                                         "verdict": v, "guesses": g, "model": "claude-sonnet-5-5",
                                         "findings": [{"category": "amount", "text": t, "acted": True} for t in g]})
                card = bf.render_card()
                self.assertIn("1 of 2 searches had a guess in them", card)
                self.assertIn("50%", card)
                self.assertIn("CAUGHT", card)
                self.assertIn("Sonnet 5.5", card)
                self.assertNotIn("\033", card)
                bf.render_card(ascii_only=True).encode("ascii")  # pure ASCII when asked
            finally:
                if old is None:
                    os.environ.pop("CUSTOMS_HOME", None)
                else:
                    os.environ["CUSTOMS_HOME"] = old


if __name__ == "__main__":
    unittest.main()

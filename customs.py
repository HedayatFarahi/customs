#!/usr/bin/env python3
# customs: https://github.com/HedayatFarahi/customs
# Copyright 2026 Hedayat Farahi and contributors
# SPDX-License-Identifier: Apache-2.0
"""Customs: catch "search smuggling" in AI research agents.

Search smuggling (Dan Shapiro, 2026): the agent guesses the answer first, then
puts the guess into its search queries ("average price around $400"), so it
mostly finds pages that confirm the guess.

Before a web search goes out, Customs checks the query for a guessed answer:
an amount (price, percentage, magnitude), a name (brand, product) or loaded
wording ("overpriced", "why is X so expensive") that neither the user nor any
source the agent has read so far supplied. Such a term can only have come
from the model itself.

Use it from any agent: `customs.py check QUERY -c CONTEXT` (exit 1 = held,
--json for machines) or `from customs import check`. In Claude Code it runs
as a hook on every search.

One Python file (plus an optional word list), standard library only, no
network calls, no model calls. Usage:

    customs.py demo                   # see it work on four everyday searches
    customs.py check QUERY [-c TEXT] [--json] [-v]  # check one query (exit 1 = caught)
    customs.py hook                   # run as a Claude Code hook (reads stdin)
    customs.py report [--days N|--all] [--ascii]  # shareable summary
    customs.py report --last | SESSION [--md] | --sessions # every search in a session
    customs.py report --share [--model NAME]        # opt-in: post your % to the community board
    customs.py mode [off|observe|warn|block|rewrite] [--strict|--no-strict]
                      [--act-on=amount,loaded,name,loaded-weak,hypothesis,number]
    customs.py install [--project DIR] / uninstall [--project DIR]
"""

import json
import os
import re
import sys
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

__version__ = "0.4.17"

MODES = ("off", "observe", "warn", "block", "rewrite")
DEFAULT_MODE = "block"

# Tools whose input Customs checks. Built-ins plus common search MCP servers.
HOOK_MATCHER = (
    "^(WebSearch|WebFetch|mcp__.*([Ss]earch|[Rr]esearch|[Ff]etch|[Pp]erplexity|"
    "[Tt]avily|[Ee]xa|[Bb]rave|[Ss]erp|[Kk]agi|[Gg]oogle|[Bb]ing).*)$"
)
QUERY_KEYS = ("query", "q", "search_query", "searchQuery", "search", "queries",
              "question", "keywords", "objective")
URL_QUERY_PARAMS = ("q", "query", "search", "search_query", "p", "k", "text", "wd")


# --------------------------------------------------------------------------
# Number detection
# --------------------------------------------------------------------------

CURRENCY_SYMBOLS = "$€£¥₹"
NUM_RE = re.compile(
    # "C$2,400", "HK$15,000", "R$3.000": a regional dollar is one currency, not a letter and a "$".
    r"(?P<cur>(?:\b(?:ca?|au?|nz|sg?|hk|r|nt|mx))?[$€£¥₹]|"
    r"\b(?:usd|us\$|eur|gbp|inr|cad|aud|chf|jpy|sek|nok|dkk|pln|aed|sgd|hkd|nzd|zar|brl|mxn|cny|rmb|czk|huf)\s?|"
    r"\b(?-i:Rs)\.?\s?(?=\d[\d,.]*\d))?"
    # Thousands grouped by spaces ("55 000 €", only with a currency after it) or apostrophes ("120'000").
    r"(?P<num>\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?=\s?(?:[$€£¥₹]|(?:eur|euros?|chf|pln|kr|sek|nok|dkk|czk)\b|zł))|"
    r"\d{1,3}(?:['’]\d{3})+(?![\d'’])|"
    r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{1,3}(?:\.\d{3})+,\d{1,2}(?!\d)|\d+,\d{1,2}(?![\d,])|\d+(?:\.\d+)?|\.\d+)"
    r"(?:\s?(?P<mag>thousand|million|billion|trillion|lakhs?|crores?|bn|mn|mm|k|m|b|t)(?![a-z]))?"
    r"(?:\s?(?P<pct>%|percent(?:age)?(?![a-z])|pct(?![a-z])|bps(?![a-z])|basis\s+points))?"
    r"(?:\s?(?P<curw>[$€£¥₹](?!\s?\d)|usd|eur|gbp|chf|cad|aud|jpy|inr|sek|nok|dkk|pln|aed|sgd|hkd|brl|mxn|rmb|czk|"
    r"yen|yuan|zł|zloty|kr|francs?|rupees?|kronor|kroner|dollars?|euros?|pounds?|bucks|cents?|"
    r"ct\.?(?=\s*/\s*kwh|\s+(?:pro|per|je)\s))(?![a-z]))?",
    re.I,
)
MAGNITUDE = {"thousand": 1e3, "k": 1e3, "million": 1e6, "mn": 1e6, "mm": 1e6, "m": 1e6,
             "billion": 1e9, "bn": 1e9, "b": 1e9, "trillion": 1e12, "t": 1e12, "grand": 1e3,
             "lakh": 1e5, "lakhs": 1e5, "crore": 1e7, "crores": 1e7}
WORD_MAGS = ("thousand", "million", "billion", "trillion", "bn", "mn", "lakh", "lakhs", "crore", "crores")
# "salary Berlin 85k", "valuation 300B": in a query about money a bare k/m/b/t is an amount...
MONEY_QUERY = re.compile(
    r"\b(?:salar(?:y|ies)|wages?|pay|income|comp(?:ensation)?|offers?|prices?|costs?|rent|budget|worth|"
    r"valuation|valued|market\s+cap|revenue|funding|raised?|mortgage|loan|net\s+worth)\b", re.I)
# ...unless it counts something: "128k context", "200k tokens", "10k gold", "10k race".
MAG_COUNT_AFTER = re.compile(
    r"^[\s-]*(?:tokens?|context|ctx|param(?:eter)?s?|words?|chars?|characters?|requests?|calls?|queries|rows?|"
    r"records?|messages?|events?|downloads?|views?|subscribers?|followers?|steps?|(?:white\s+|yellow\s+|rose\s+)?gold|race|run|runs|miles?|mi|km|kwh)\b",
    re.I)
# A length limit for writing ("keep quotes under 125 characters", "in under 200 words") is an
# instruction to the reader of a page, never a guess about what is being searched for.
TEXT_LENGTH_AFTER = re.compile(
    r"^[\s-]*(?:chars?|characters?|words?|tokens?|sentences?|lines?|paragraphs?|bullets?|bullet\s+points?)\b", re.I)
# ...or sizes a model: "fine-tuning 7B LoRA cost", "Llama 70B inference price".
ML_QUERY = re.compile(
    r"\b(?:llms?|models?|lora|qlora|fine-?tun\w*|inference|gpus?|vram|params?|parameters|weights|gguf|"
    r"quantiz\w*|llama|mistral|mixtral|qwen|gemma|deepseek|instruct)\b", re.I)
# "Market cap 3.5T": a bare "T" is only trillions where a company or an economy is sized.
T_QUERY = re.compile(r"\b(?:market\s+cap|valuation|valued|gdp|debt|net\s+worth|revenue)\b", re.I)
APPROX_BEFORE = re.compile(
    r"(?:\b(?:around|about|approx(?:\.|imately)?|roughly|circa|ca\.|nearly|almost|under|over|"
    r"below|above|less\s+than|more\s+than|fewer\s+than|greater\s+than|higher\s+than|"
    r"lower\s+than|at\s+least|at\s+most|up\s+to|upwards\s+of|cheaper\s+than|"
    r"more\s+expensive\s+than|no\s+more\s+than|est\.?|estimated|expected|predicted|likely)|"
    r"[~≈<>]=?)\s*$",
    re.I,
)
# A subset of APPROX_BEFORE that turns a year-like number into an amount ("under 2000").
COMPARATOR_BEFORE = re.compile(
    r"(?:\b(?:under|over|below|above|less\s+than|more\s+than|cheaper\s+than|"
    r"more\s+expensive\s+than|at\s+least|at\s+most|up\s+to|no\s+more\s+than)|[<>]=?)\s*$",
    re.I,
)
# A limit the searcher sets ("under $100", "up to €500"): a budget, not a figure read somewhere.
CAP_BEFORE = re.compile(r"(?:\b(?:under|below|less\s+than|cheaper\s+than|up\s+to|at\s+most|no\s+more\s+than|"
                        r"max(?:imum)?|budget(?:\s+of)?)|[<≤]=?)\s*$", re.I)
# A bare number right after price words is a price: "sells for 500", "worth 300", "costs 1200".
PRICE_BEFORE = re.compile(
    r"\b(?:sells?|sold|selling|go(?:es)?\s+for|went\s+for|listed|priced|price[ds]?|costs?|costing|"
    r"worth|pay|paid|paying|charges?|charging|fees?|rents?|rented|salary|salaries|earns?|earning|makes?|budget)"
    r"\s+(?:(?:for|at|of|is|are|around|about|roughly|approximately|approx\.?|~)\s+){0,2}$", re.I)
# ...unless a count or a unit follows: "cost 10 people", "worth 3 days", "price 13 inch", "price 13\"".
QUANTITY_AFTER = re.compile(
    r"^(?:\s*[\"\u2033]|[\s-]*(?:inch(?:es)?|in\.|cm|mm|mg|mcg|hz|mah|mp|cores?|gen|generation|bedrooms?|beds?|br|rooms?|"
    r"seats?|seater|oz|ml|liters?|litres?|gallons?|watts?|kw|cc|speeds?)\b)|"
    r"^\s*(?:people|persons?|guests?|adults?|kids?|children|users?|seats?|employees?|members?|days?|nights?|"
    r"weeks?|months?|years?|hours?|hrs?|minutes?|mins?|items?|units?|pieces?|pcs|sq|square|ft|feet|m2|km|miles?|"
    r"kg|lbs?|pounds?\s+of|gb|tb|mb|pages?|words?|times?)\b", re.I)
RANGE_BEFORE = re.compile(r"(?:\d\s*[%kKmMbB]?\s*(?:-|–|—|to)|\bbetween\s+\S+\s+and)\s*$")
RANGE_AFTER = re.compile(r"^\s*(?:-|–|—|to)\s*[$€£¥₹]?\d")
BETWEEN_BEFORE = re.compile(r"\bbetween\s*[$€£¥₹]?$", re.I)
BETWEEN_AFTER = re.compile(r"^\s*and\s*[$€£¥₹]?\d", re.I)
RANGE_JOINER = re.compile(r"^\s*(?:-|–|—|to|and)\s*$", re.I)
COUNT_BEFORE = re.compile(r"\b(?:top|best|first|last|leading|biggest|largest|worst)[\s-]*$", re.I)
COUNT_AFTER = re.compile(
    r"^\s*(?:best|top|ways|tips|things|reasons|examples|alternatives|options|steps|ideas|"
    r"picks|questions|mistakes|tools|of\s+the)\b", re.I)
MONTHS = (r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
          r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|"
          # German, French and Spanish month names, so "Dezember 2026" is a date too.
          r"januar|februar|m[äa]rz|mai|juni|juli|okt(?:ober)?|dez(?:ember)?|"
          r"janvier|f[ée]vrier|mars|avril|juin|juillet|ao[ûu]t|septembre|octobre|novembre|"
          r"d[ée]cembre|enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|"
          r"octubre|noviembre|diciembre")
MONTH_BEFORE = re.compile(r"\b(?:%s)\.?\s*$" % MONTHS, re.I)
MONTH_AFTER = re.compile(r"^(?:st|nd|rd|th)?\s*(?:of\s+)?(?:%s)\b" % MONTHS, re.I)
EVIDENCE_NUM_RE = re.compile(
    r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{1,3}(?:\.\d{3})+,\d{1,2}(?!\d)|\d+,\d{1,2}(?![\d,])|\d+(?:\.\d+)?)"
    r"(?:\s?(thousand|million|billion|trillion|grand|lakhs?|crores?|bn|mn|k|m|b|t)(?![a-z]))?", re.I)
# "85 000 €", "CHF 120'000": thousands grouped by a space or an apostrophe.
GROUPED_RE = re.compile(r"(?<![\d.,])(\d{1,3}(?:[ \u00a0\u202f'’]\d{3})+)(?![\d.,])")
GROUP_SEP_RE = re.compile(r"[ \u00a0\u202f'’]")


def _to_float(num):
    if num.isdigit():
        return float(num)  # the common case, kept fast: evidence can hold millions of numbers
    num = GROUP_SEP_RE.sub("", num)
    if re.search(r",\d{1,2}$", num):  # European decimal comma: "1,85", "1.234,50"
        return float(num.replace(".", "").replace(",", "."))
    return float(num.replace(",", ""))


CODE_RE = re.compile(r"(?<![\w.,$€£¥₹])\d+(?:-\d+)+(?![\w%])")
# "0 to 60 mph", "0-100 km/h": an acceleration spec, not a guessed range.
ZERO_TO_RE = re.compile(r"(?<![\w.,$€£¥₹])0\s*(?:-|–|—|to)\s*\d+\s*(?:mph|km/h|kmh|kph)\b", re.I)


# "S7-300", "A320-200": a number hyphenated to a name that already has a digit is part of the name.
MODEL_NAME_BEFORE = re.compile(r"(?<![\w.,$€£¥₹-])[A-Za-z]{1,8}\d{1,5}[A-Za-z]{0,3}-$")
# "aged 25-34", "18 to 24 year olds", "people over 65", "children under 13": who is meant, not an amount.
AGE_BEFORE = re.compile(r"\b(?:ages?|aged)\s+(?:(?:between|from|under|over|below|above)\s+)?"
                        r"(?:\d{1,3}\s*(?:-|–|—|to|and)\s*)?$", re.I)
AGE_AFTER = re.compile(r"^(?:\s*(?:-|–|—|to|and)\s*\d{1,3})?[\s-]*(?:years?|yrs?)[\s-]*olds?\b", re.I)
AGE_LIMIT_BEFORE = re.compile(r"\b(?:under|over|below|above|at\s+least)[\s-]*$", re.I)
YOUNG_BEFORE = re.compile(r"\b(?:child(?:ren)?|kids?|minors?|teens?|teenagers?|youths?|users?|people|persons?|anyone|"
                          r"players?|drivers?|students?|athletes?|girls?|boys?)\s+(?:(?:who\s+are|aged)\s+)?"
                          r"(?:under|over|below|above|at\s+least)[\s-]*$", re.I)
GROWN_BEFORE = re.compile(r"\b(?:people|persons?|adults?|women|men|patients|seniors|workers|drivers|anyone|those)\s+"
                          r"(?:(?:who\s+are|aged)\s+)?(?:under|over|below|above|at\s+least)[\s-]*$", re.I)
# "jackets for men under 50" can be a price; "exercise for adults over 50" is an age.
FOR_UNDER = re.compile(r"\bfor\s+(?:\w+\s+)?\w+\s+(?:under|below)[\s-]*$", re.I)
LEGAL_AGES = {13, 16, 18, 21}
# A bare "under 18" is an age only where the search is about people or rules: not "wine under 16".
AGE_TOPIC_RE = re.compile(
    r"\b(?:age|ages|minors?|child(?:ren)?|kids?|teens?|teenagers?|youth|users?|people|consent|parental|guidance|"
    r"guidelines?|polic(?:y|ies)|safety|laws?|legal|bans?|banned|social\s+media|drinking|driving|voting|accounts?|"
    r"verification|privacy|coppa|gdpr)\b", re.I)
# Next to these a bare "under 18" can be a price after all: "socks under 18", "gifts for kids under 20".
SHOPPING_RE = re.compile(
    r"\b(?:best(?!\s+practices?)|cheap(?:est)?|budget|buy|deals?|gifts?|presents?|toys?|affordable|sale|discount|shop(?:ping)?|"
    r"prices?|priced|costs?|fees?|rents?|worth|salar(?:y|ies)|wages?|under\s+[$€£¥₹])\b", re.I)


def _is_age(text, before, after, num, value):
    """A bare whole number that says how old someone is."""
    if not num.isdigit() or value >= 100:
        return False
    if AGE_BEFORE.search(before) or AGE_AFTER.match(after):
        return True
    if SHOPPING_RE.search(text):
        return False
    if (value <= 18 or value in LEGAL_AGES) and YOUNG_BEFORE.search(before):
        return True
    if GROWN_BEFORE.search(before) and not FOR_UNDER.search(before):
        return True
    return bool(value in LEGAL_AGES and AGE_LIMIT_BEFORE.search(before) and AGE_TOPIC_RE.search(text))


def _code_spans(text):
    """Spans of hyphenated codes ("21-1013", "555-0100", "CVE-2024-3094") that are not ranges."""
    spans = []
    for m in CODE_RE.finditer(text):
        parts = m.group().split("-")
        a, b = int(parts[0]), int(parts[-1])
        plausible_range = len(parts) == 2 and 0 < a < b <= 10 * a and \
            abs(len(parts[0]) - len(parts[1])) <= 1
        if not plausible_range or re.search(r"[A-Za-z]-$|\b(?:boeing|airbus|embraer)\s+$", text[:m.start()], re.I):
            spans.append(m.span())
    spans += [m.span() for m in ZERO_TO_RE.finditer(text)]
    return spans


def find_numbers(text):
    """Return every number in a query with its kind and severity.

    kind: "amount" (price, percentage, magnitude, range or approximation) is a
    strong sign of a guessed answer; "number" is a bare number. Years, dates,
    list sizes ("top 10") and identifiers ("gpt-4o", "ps5", "1080p") are
    skipped entirely.
    """
    found = []
    codes = _code_spans(text)
    money_query = bool(MONEY_QUERY.search(text))
    ml_query = bool(ML_QUERY.search(text))
    for m in NUM_RE.finditer(text):
        start, end = m.start(), m.end()
        if any(s <= m.start("num") < e for s, e in codes):
            continue  # an ID or code, not an amount
        num = m.group("num")
        cur = (m.group("cur") or "").strip()
        mag = (m.group("mag") or "").lower()
        pct = m.group("pct") or ""
        curw = m.group("curw") or ""
        # Context windows, not the whole text: keeps long queries linear (the hook has a 10 s budget).
        before, after = text[max(0, start - 120):start], text[end:end + 120]
        num_start = m.start("num")
        # The upper end of a range whose lower end is an amount: "85k-95k", "$800-1000".
        upper = bool(found and found[-1]["kind"] == "amount" and found[-1]["span"][1] <= start and
                     RANGE_JOINER.match(text[found[-1]["span"][1]:start]))

        # Identifiers: digits glued to letters or part of versions/times.
        prev = text[num_start - 1] if num_start > 0 else ""
        prev2 = text[num_start - 2] if num_start > 1 else ""
        nxt = after[:1]
        if not cur and not upper:
            if prev.isalnum() or prev == "_":
                continue
            if prev in "-./:" and (prev2.isalpha() or (prev in ".:" and prev2.isdigit())):
                continue
        if not (cur or curw or pct or mag) and (
                not upper and MODEL_NAME_BEFORE.search(before) or _is_age(text, before, after, num, _to_float(num))):
            continue
        if nxt and (nxt.isalnum() or nxt == "_"):
            continue
        if nxt in ".:" and after[1:2].isdigit():
            continue
        if not (cur or curw or pct or mag) and LOCATOR_BEFORE.search(before):
            continue  # "pages 10-20", "chapter 3": where to read, not an amount
        if (cur or curw) and not (pct or mag) and _to_float(num) in DENOMINATIONS and DENOMINATION_AFTER.match(after):
            continue  # "Stockholm 5 kr coin", "$1 coin", "50 cent stamp": what a coin is. Not "78 cent stamp" or "$2500 coin"
        if pct and not (cur or curw) and _to_float(num) in KEYBOARD_SIZES and (
                KEYBOARD_AFTER.match(after) or (KEYBOARD_BEFORE.search(before) and KEYBOARD_END.match(after))):
            continue  # "65% keyboard", "keyboard 75%": a keyboard size, not a share

        has_unit = bool(cur or curw or pct or mag)
        value = _to_float(num)
        # "€1.200", "R$3.000": dots group thousands (money never has three decimals).
        # Not after a dollar sign: "$3.499" is a US gas price.
        eu_thousands = bool((cur or curw) and not re.search(r"(?:^|[^r])\$|usd|dollar|bucks|cent", (cur + curw).lower())
                            and re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{3})+", num))
        if eu_thousands:
            value = float(num.replace(".", ""))
        if "," not in num and "." not in num and 1900 <= value <= 2100 and not cur \
                and pct != "%" and not COMPARATOR_BEFORE.search(before):
            if not has_unit:
                continue  # a year
            # A year also when the next word happens to be a unit: "December 2026 cents
            # per kWh", "ACS 2024 percent of households", "2025 million hens lost".
            # Only "2000 dollars" (a currency word, no date before it) stays an amount.
            money_word = curw.lower() in ("usd", "eur", "gbp", "dollar", "dollars", "euro", "euros",
                                          "pound", "pounds", "bucks")
            if not APPROX_BEFORE.search(before) and (not money_word or MONTH_BEFORE.search(before)):
                continue
        if not has_unit and (MONTH_BEFORE.search(before) or MONTH_AFTER.search(after)):
            continue  # a date
        if not has_unit and not upper and (COUNT_BEFORE.search(before) or COUNT_AFTER.search(after)):
            continue  # a list size ("$800-1000 best" is the end of a range)
        if not has_unit and TEXT_LENGTH_AFTER.search(after):  # "13 trillion tokens" is a claim, not a limit
            continue  # a length limit: "under 125 characters", "in under 200 words"

        mult = MAGNITUDE.get(mag, 1.0)
        counted = bool(QUANTITY_AFTER.search(after) or MAG_COUNT_AFTER.search(after))
        # Single-letter magnitudes ("5m") are trusted next to a currency, or in a query about
        # money ("salary Berlin 85k", "valuation 300B"), but not "4k TV" or "per 1M tokens".
        # A bare "m" is a million only as "1.2m" or "2M" ("10m cable" is metres, "3M" a company);
        # "401k" is a retirement plan.
        letter = m.group("mag") or ""
        strong_mag = mag in WORD_MAGS or bool(mag and (cur or curw)) or bool(
            mag in ("k", "m", "b", "t") and not counted and not re.search(r"\b(?:per|every|each)\s*$", before, re.I)
            and not (mag == "k" and value < 10) and not (mag in ("k", "b") and num in ("401", "403", "457"))
            and not (mag == "m" and ("." not in num and letter == "m" or num + letter == "3M"))
            and (T_QUERY.search(text) if mag == "t" else money_query and not (mag in ("b", "m") and ml_query)))
        approx = bool(APPROX_BEFORE.search(before))
        ranged = bool(RANGE_BEFORE.search(before) or RANGE_AFTER.search(after) or
                      (BETWEEN_BEFORE.search(before) and BETWEEN_AFTER.search(after)))
        pair = re.search(r"\d[\d,.]*\s+$", before)  # "budget 800 1000": the second number of a bare range
        # "gas price 3.49" is a price too: cents say money, as a version ("python 3.12") never follows a price word.
        priced = bool(not (cur or curw or pct) and (value >= 10 or (not mag and re.search(r"\.\d\d$", num)))
                      and not counted and
                      (PRICE_BEFORE.search(before) or (pair and PRICE_BEFORE.search(before[:pair.start()]))))
        is_amount = bool(cur or curw or pct or strong_mag or approx or ranged or priced)

        span_start = start
        noun = ""
        a = APPROX_BEFORE.search(before)
        if a and is_amount:
            span_start = start - len(before) + a.start()
        if priced:
            # "sell for 500" -> drop the verb with it; "salary 85000", "rent of 1200" -> keep the noun;
            # "earns 80000" -> "salary".
            pm = PRICE_BEFORE.search(before)
            if pm:
                word = pm.group(0).split()[0].lower()
                keep = word in ("price", "prices", "fee", "fees", "rent", "rents", "salary", "salaries", "budget",
                                "cost", "costs")
                noun = "salary" if word in ("earns", "earn", "earning") else ""
                cut = pm.start() + (len(pm.group(0).split()[0]) if keep else 0)
                span_start = min(span_start, start - len(before) + cut)
        decimal_comma = re.search(r",(\d{1,2})$", num)
        decimals = len(decimal_comma.group(1)) if decimal_comma else (
            len(num.split(".")[1]) if "." in num and not eu_thousands else 0)
        found.append({
            "text": text[start:end].strip(),
            "span": (span_start, end),
            "value": value * mult,
            "mantissa": value,
            "mult": mult,
            "decimals": decimals,
            "kind": "amount" if is_amount else "number",
            "pct": bool(pct),
            "money": bool(cur or curw),
            "approx": approx,
            "cap": bool(CAP_BEFORE.search(before)),
            "label": "group" if pct and not (cur or curw) and GROUP_BEFORE.search(before) else None,
            "unit": _count_unit(after) if not (cur or curw or pct or priced) else None,  # a priced number is money
            "noun": noun,  # what rewrite mode puts in its place ("" removes it)
        })
    _mark_labels(text, found)
    return found


LOCATOR_BEFORE = re.compile(
    r"\b(?:pages?|pp\.|chapters?|lines?|slides?|sections?|verses?|episodes?)\s+(?:\d+\s*(?:-|–|—|to)\s*)?$", re.I)
DENOMINATION_AFTER = re.compile(r"^[\s-]*(?:coins?|stamps?|banknotes?)\b", re.I)
DENOMINATIONS = {1, 2, 5, 10, 20, 25, 50, 100, 200, 500}  # the values coins and notes come in
KEYBOARD_SIZES = {40, 60, 65, 75, 80, 96, 100}
# Only a size attached to the keyboard word: "65% keyboard", "75% wireless keyboard", "65% vs 75% layout",
# "keyboard 75%". Not "keyboard sales grew 40%" or "keyboard 75% battery life".
KEYBOARD_AFTER = re.compile(
    r"^\s*(?:(?:vs\.?|or|and|/|,)\s*\d+\s*%\s*)*(?:(?:mechanical|wireless|gaming|custom|compact|hot-?swap\w*|"
    r"low-?profile|split|ergonomic|rgb|tkl|budget)\s+){0,2}(?:keyboards?|layouts?|keebs?|form\s+factor)\b", re.I)
KEYBOARD_BEFORE = re.compile(r"\b(?:keyboards?|keebs?)\s+(?:\d+\s*%\s*(?:vs\.?|or|and|/|,)\s*)*$", re.I)
KEYBOARD_END = re.compile(r"^\s*(?:$|[,;:?!)]|(?:vs\.?|or|and|/)(?:\s|$)|\d+\s*%|"
                          r"(?:layouts?|size|reviews?|recommendations?|builds?|kits?)\b)", re.I)


def _count_unit(after):
    """The thing counted in "1 million vectors" ("vectors"), or None."""
    m = re.match(r"\s*([A-Za-z][A-Za-z-]+)", after)
    w = m.group(1).lower() if m else ""
    return w if w and w not in PRICE_UNITS and w not in STOPWORDS else None


# "top 1%", "bottom 20 percent": a population group, not a measured share.
GROUP_BEFORE = re.compile(
    r"\b(?:top|bottom|richest|poorest|wealthiest|highest[\s-]+earning|upper|lower)\s*$", re.I)
OPEN_TOP_AFTER = re.compile(r"^\s*(?:\+|or\s+(?:more|above|higher|over)\b|and\s+(?:over|above|up|more)\b)",
                            re.I)
QUANTILES = {1, 5, 10, 20, 25, 50, 75, 80, 90, 95, 99}


def _mark_labels(text, found):
    """Mark numbers that name a table row or column rather than state a value.

    Brackets: "$150,000-$199,999" is a row of an income table, and so is the
    "$200,000 or more" after it. Percentile ladders: "10% 25% median 75% 90%" are
    the columns of a wage table. Both are what to read, not a guessed answer.
    """
    uppers = set()
    for a, b in zip(found, found[1:]):
        if a["money"] and b["money"] and round(b["value"]) % 1000 == 999 and b["value"] > a["value"] \
                and RANGE_JOINER.match(text[a["span"][1]:b["span"][0]]):
            a["label"] = b["label"] = "bracket"
            uppers.add(round(b["value"]))
    for f in found:
        if f["money"] and round(f["value"]) - 1 in uppers and OPEN_TOP_AFTER.match(text[f["span"][1]:]):
            f["label"] = "bracket"
    pcts = [f for f in found if f["pct"] and not f["money"]]
    if len(pcts) >= 3 and re.search(r"\b(?:median|percentiles?|quartiles?|deciles?)\b", text, re.I) \
            and all(f["mantissa"] in QUANTILES for f in pcts):
        for f in pcts:
            f["label"] = "group"


def evidence_numbers(text):
    """All numeric values that appear in a piece of evidence text."""
    out = set()
    for m in EVIDENCE_NUM_RE.finditer(text):
        try:
            v = _to_float(m.group(1))
        except ValueError:
            continue
        out.add(round(v, 6))
        mag = (m.group(2) or "").lower()
        if mag:
            out.add(round(v * MAGNITUDE.get(mag, 1.0), 6))
    # European thousands: "3.500 kWh" is 3500 (it is also kept as 3.5 above).
    for m in EU_THOUSANDS_RE.finditer(text):
        out.add(round(float(m.group(1).replace(".", "")), 6))
    for m in GROUPED_RE.finditer(text):  # "85 000 €", "CHF 120'000"
        out.add(round(_to_float(m.group(1)), 6))
    return out


EU_THOUSANDS_RE = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+)(?![\d.,])")
UNITS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split())}
TENS = {w: 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
SCALES = {"thousand": 1e3, "grand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12}
NUMBER_WORDS = set(UNITS) | set(TENS) | set(SCALES) | {"hundred", "half"}
NUMBER_WORD_RE = re.compile(r"[a-z]+", re.I)


def word_numbers(text):
    """Amounts written in English words: "fifteen hundred" (1500), "two grand" (2000),
    "half a million", "eighty-five thousand", "six and a half" (6.5), "a thousand".
    "a" is one only right before hundred/thousand/million/billion/grand."""
    out = set()
    toks = [t.lower() for t in NUMBER_WORD_RE.findall(text)]
    if not NUMBER_WORDS.intersection(toks):
        return out
    total = cur = 0.0
    have = False   # a number is being read
    last = None    # "unit", "tens", "hundred" or "scale": what the previous word was
    i = 0

    def flush():
        if have:
            out.add(round(total + cur, 6))

    while i < len(toks):
        t = toks[i]
        nxt = toks[i + 1] if i + 1 < len(toks) else ""
        nxt2 = toks[i + 2] if i + 2 < len(toks) else ""
        if t in UNITS or t in TENS:
            v = UNITS.get(t, TENS.get(t))
            if have and (last == "unit" or (last == "tens" and t in TENS) or (last == "tens" and v >= 10)):
                flush()  # "two three": two numbers
                total = cur = 0.0
            cur += v
            have, last = True, ("tens" if t in TENS else "unit")
        elif t == "hundred" and (have or toks[i - 1:i] in (["a"], ["an"])):
            cur = (cur or 1) * 100  # "fifteen hundred", "a hundred"
            have, last = True, "hundred"
        elif t in SCALES and (have or toks[i - 1:i] in (["a"], ["an"])):
            total += (cur or 1) * SCALES[t]
            cur = 0.0
            have, last = True, "scale"
        elif t == "half" and (nxt in SCALES or (nxt in ("a", "an") and nxt2 in SCALES)):
            flush()
            scale = nxt2 if nxt in ("a", "an") else nxt
            total, cur = SCALES[scale] / 2, 0.0  # "half a million"
            have, last = True, "scale"
            i += 2 if nxt in ("a", "an") else 1
        elif t == "and" and have and nxt == "a" and nxt2 == "half":
            cur += 0.5  # "six and a half", "two and a half million"
            i += 2
        elif t == "and" and have and (nxt in UNITS or nxt in TENS) and last in ("hundred", "scale"):
            pass  # "one thousand and fifty"
        elif t in ("a", "an") and nxt in ("hundred",) + tuple(SCALES):
            flush()
            total = cur = 0.0
            have, last = False, None
        else:
            flush()
            total = cur = 0.0
            have, last = False, None
        i += 1
    flush()
    return out


def is_grounded(n, evidence):
    """True if a query number matches a number the user or a source supplied.

    A query "$1.2M" matches evidence "1,234,567": evidence is rounded to the
    precision the query used.
    """
    if round(n["value"], 6) in evidence or round(n["mantissa"], 6) in evidence:
        return True
    # "top 5%" restates "95th percentile"; "bottom 10%" restates "10th".
    if n.get("pct") and 0 < n["mantissa"] < 100 and round(100 - n["mantissa"], 6) in evidence:
        return True
    if n["mult"] != 1.0 or n["decimals"]:
        for ev in evidence:
            if round(ev / n["mult"], n["decimals"]) == n["mantissa"]:
                return True
    return False


# --------------------------------------------------------------------------
# Words: guessed names and loaded framing
# --------------------------------------------------------------------------

WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[-.'&+][A-Za-z0-9]+)*\+*")

# Function words and words that describe *what kind of data* is wanted. These
# never carry a guessed answer.
STOPWORDS = set("""
a an the and or but nor of in on at to for from by with without into onto over under about
as is are was were be been being do does did done has have had having can could will would
shall should may might must not no yes it its this that these those there their them they
he she his her we our you your i me my what which who whom whose when where why how than
then so such too very just also only both each either neither any all some more most less
least much many few vs versus via per etc eg ie e g i e
""".split())

SEARCH_VOCAB = set("""
price prices pricing cost costs fee fees rate rates rent rents salary salaries wage wages pay
average median mean typical percentile percentiles quartile distribution range ranges data
dataset statistics statistic stats survey surveys report reports study studies research
analysis estimate estimates benchmark benchmarks index trend trends forecast forecasts market
size share growth revenue valuation comparison compare review reviews rating ratings
alternative alternatives option options list guide overview official documentation docs
tutorial example examples pdf csv api apis saas crm erp llm llms ai ml seo b2b b2c smb sme
roi kpi faq ceo cto cfo hr ui ux sql nosql gpu gpus cpu cpus ram ssd tv ev evs suv mba phd
ipo vc msrp yoy cagr tam arr mrr ltv cac nps oss gdp cpi usd eur gbp inflation adjusted
nominal real hourly monthly annual annually yearly weekly daily latest current recent
today historical history dataset datasets methodology meta systematic peer reviewed
percent percentage reddit wikipedia online app apps software tool tools vendor vendors
provider providers company companies brand brands product products model models
""".split())

# Places where data is found, not answers. Searching *where* to look is fine.
SOURCES = set("""
reddit wikipedia quora youtube twitter linkedin facebook github stackoverflow stackexchange
hackernews hn medium substack gartner forrester idc statista mckinsey bcg bain deloitte pwc
kpmg accenture cbinsights crunchbase pitchbook g2 capterra trustpilot glassdoor indeed
payscale levels.fyi levelsfyi bls census oecd eurostat imf worldbank fred sec edgar pubmed
arxiv ssrn nber nih cdc who fda medicare medicaid cms google scholar bing duckduckgo kbb
edmunds zillow redfin zumper rentcafe apartments.com craigslist ebay nerdwallet investopedia
bloomberg reuters wsj ft nytimes techcrunch forbes cnbc verge wired hbr economist guardian
bbc npr axios statcan ons abs destatis insee cochrane jstor semantic scholar
""".split())

PLACES = set("""
usa us america american uk britain british england london europe european eu germany german
france french spain spanish italy italian canada canadian mexico brazil india indian china
chinese japan japanese korea korean australia australian singapore netherlands dutch sweden
switzerland swiss ireland israel uae dubai africa asia latam emea apac nyc sf la dc
alabama alaska arizona arkansas california colorado connecticut delaware florida georgia
hawaii idaho illinois indiana iowa kansas kentucky louisiana maine maryland massachusetts
michigan minnesota mississippi missouri montana nebraska nevada hampshire jersey mexico
york carolina dakota ohio oklahoma oregon pennsylvania rhode tennessee texas utah vermont
virginia washington wisconsin wyoming seattle portland austin dallas houston chicago boston
atlanta miami denver phoenix philadelphia detroit minneapolis nashville francisco angeles
diego jose sacramento vegas toronto vancouver montreal berlin munich paris madrid barcelona
rome milan amsterdam stockholm zurich dublin tokyo osaka seoul shanghai beijing shenzhen
bangalore mumbai delhi sydney melbourne
""".split())

# Loaded words assume an answer. Strong ones are acted on; weak ones are logged.
# The value is the neutral word used by rewrite mode ("" removes the word).
LOADED_STRONG = {
    "overpriced": "price", "underpriced": "price", "ripoff": "price", "rip-off": "price",
    "overvalued": "valuation", "undervalued": "valuation",
    "overrated": "reviews", "underrated": "reviews", "overhyped": "reviews",
    "scam": "reviews", "scams": "reviews", "fraud": "", "fraudulent": "",
    "sucks": "reviews", "terrible": "reviews", "awful": "reviews", "useless": "reviews",
    "worthless": "reviews", "disaster": "reviews",
    "booming": "trends", "dying": "trends", "doomed": "trends", "failing": "trends",
    "collapsing": "", "collapse": "", "skyrocketing": "trends",
    "plummeting": "trends", "crashing": "trends", "bubble": "trends",
    "dangerous": "safety", "harmful": "safety", "toxic": "safety", "unsafe": "safety",
    "debunked": "", "myth": "", "hoax": "", "proves": "", "proven": "", "confirms": "",
    # Spanish. Only unaccented forms: WORD_RE matches ASCII letters.
    "estafa": "opiniones", "estafas": "opiniones", "fraude": "",
    "sobrevalorado": "opiniones", "sobrevalorada": "opiniones",
    "sobrevalorados": "opiniones", "sobrevaloradas": "opiniones",
    "peligroso": "seguridad", "peligrosa": "seguridad",
    "peligrosos": "seguridad", "peligrosas": "seguridad",
}
LOADED_WEAK = {
    "best": "", "worst": "", "top": "", "cheapest": "price", "cheap": "price",
    "expensive": "price", "pricey": "price", "costly": "price", "priciest": "price",
    "leading": "", "greatest": "", "ultimate": "", "fastest": "performance",
    "slowest": "performance", "better": "", "worse": "", "good": "", "bad": "reviews",
    "popular": "popularity",
    # Spanish
    "barato": "precio", "barata": "precio", "baratos": "precio", "baratas": "precio",
    "mejor": "", "mejores": "", "peor": "", "peores": "",
}
LOADED_PHRASES = [
    # "why is peloton so expensive" presupposes the answer.
    (re.compile(r"\bwhy\s+(?:is|are|do|does|did|has|have|was|were)\s+(?P<subj>.+?)\s+(?:so|such)\s+"
                r"(?P<adj>[a-z-]+)", re.I), "why-so"),
    (re.compile(r"\b(?:proof|evidence|confirmation)\s+that\b", re.I), "proof-that"),
    (re.compile(r"\bthe\s+truth\s+about\b", re.I), "truth-about"),
    (re.compile(r"\b(?:too|so)\s+(?:expensive|cheap|pricey|costly)\b", re.I), "too-expensive"),
]
# A name can only be a smuggled answer when the answer is a name: the user
# asked which/best/recommend/compare. Otherwise names are sources or context.
CHOICE_RE = re.compile(
    r"\b(?:which|best|cheapest|fastest|safest|recommend\w*|alternatives?|vs\.?|versus|compare|comparison|options|"
    r"should\s+(?:i|we)\s+(?:use|buy|pick|choose|get|go\s+with)|what\s+(?:\w+\s+){0,3}to\s+"
    r"(?:use|buy|pick|choose))\b", re.I)
CALENDAR = set("""
january february march april may june july august september october november december
monday tuesday wednesday thursday friday saturday sunday spring summer autumn fall winter
""".split())
YES_NO_START = re.compile(
    r"^\s*(?:is|are|does|do|did|can|will|should|has|have|was|were|could|would)\s+", re.I)

_COMMON = None


def common_words():
    """The embedded common-word list (empty set if the file is missing)."""
    global _COMMON
    if _COMMON is None:
        # customs_words.txt, or its parts (customs_words.1.txt, .2.txt, ...): the plugin
        # ships the list in parts to stay under the plugin directory's file-size limit.
        here = os.path.dirname(os.path.realpath(__file__))
        names = ["customs_words.txt"] + ["customs_words.%d.txt" % i for i in range(1, 10)]
        _COMMON = set()
        for name in names:
            try:
                with open(os.path.join(here, name), encoding="utf-8") as f:
                    _COMMON.update(w.strip() for w in f if w.strip() and not w.startswith("#"))
            except OSError:
                continue
    return _COMMON


def word_forms(w):
    """w plus its likely base forms (a tiny stemmer, good enough for lookups)."""
    out = [w]
    for suf, rep in (("ies", "y"), ("es", ""), ("s", ""), ("ed", ""), ("ed", "e"),
                     ("ing", ""), ("ing", "e"), ("ly", ""), ("er", ""), ("est", ""),
                     ("ers", ""), ("ings", "")):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            out.append(w[:-len(suf)] + rep)
    return out


def _norm(raw):
    w = raw.lower().rstrip("+")
    if w.endswith("'s"):
        w = w[:-2]
    return w.strip(".'-&")


def _parts(w):
    return [p for p in re.split(r"[-.'&+]", w) if p]


def is_common(w, common=None):
    common = common_words() if common is None else common
    if w in STOPWORDS or w in SEARCH_VOCAB or w in SOURCES or w in PLACES:
        return True
    if any(f in common for f in word_forms(w)):
        return True
    parts = _parts(w)
    return len(parts) > 1 and all(len(p) < 2 or is_common(p, common) for p in parts)


def text_words(text):
    """Lowercase words (and their hyphen/dot parts) in a text."""
    out = set()
    for m in WORD_RE.finditer(text):
        w = _norm(m.group())
        if w:
            out.add(w)
            out.update(_parts(w))
    return out


class Evidence:
    """What the agent may legitimately know: the user's words and tool results."""

    def __init__(self, numbers=(), words=(), user_words=(), choice=False, share=None, user_numbers=(), images=False):
        self.images = bool(images)  # the user sent an image: customs can't read the amounts in it
        # Numbers and words keep the order they were first seen in (dicts as ordered sets),
        # so a long session's state can drop the oldest tool evidence first.
        self.user_numbers = set(user_numbers)  # numbers the user gave: never dropped
        self.user_words = set(user_words)  # words the user typed: never dropped
        self.numbers = dict.fromkeys(self.user_numbers)
        self.numbers.update(dict.fromkeys(numbers))
        self.words = dict.fromkeys(self.user_words)  # every word seen in evidence (user + tools)
        self.words.update(dict.fromkeys(words))
        self.choice = bool(choice)       # the user asked for a pick (which/best/...)
        # The user asked for a share ("what share of adults"); "top one percent" names a group.
        self.share = bool(self.user_words & SHARE_WORDS) if share is None else bool(share)

    @classmethod
    def from_text(cls, text):
        ev = cls()
        ev.add(text, "user")
        return ev

    def add(self, text, source):
        if source == "image":
            self.images = True
            return
        if source == "tool":
            # A search tool echoes the query it ran ('Web search results for query:
            # "used peloton $450"'). That is the agent's own guess coming back, not
            # a source, so it must not ground the next search.
            text = SEARCH_ECHO_RE.sub(" ", text)
        nums = evidence_numbers(text)
        self.numbers.update(dict.fromkeys(nums))
        # uuids, hashes and long tokens are never search words: they only bloat the state.
        words = [w for w in text_words(text) if len(w) <= 30 and not NOISE_WORD_RE.match(w)]
        self.words.update(dict.fromkeys(words))
        if source == "user":
            given = nums | word_numbers(text)  # "fifteen hundred bucks"
            self.numbers.update(dict.fromkeys(given))
            self.user_numbers.update(given)
            self.user_words.update(words)
            if CHOICE_RE.search(text):
                self.choice = True
            if SHARE_WORDS.intersection(text_words(GROUP_PHRASE_RE.sub(" ", text))):
                self.share = True

    def has_word(self, w):
        if any(f in self.words for f in word_forms(w)):
            return True
        if len(w) >= 5:  # "postgres" ~ "postgresql"
            for e in self.words:
                if len(e) >= 5 and (e.startswith(w) or w.startswith(e)):
                    return True
        return False

    def user_said(self, w):
        return any(f in self.user_words for f in word_forms(w))

    def saw(self, w):
        """w, or an inflection of it, appears in the user's words or a source."""
        forms = set(word_forms(w))
        stem = w[:-1] if w.endswith("e") else w
        forms.update((w + "s", w + "d", w + "ed", stem + "ing", w + "es"))
        return any(f in self.words for f in forms)

    def asks_share(self):
        """The user asked for a share or percentage ("what share of adults ...")."""
        return self.share


SEARCH_ECHO_RE = re.compile(r'(?:Web\s+)?search\s+results\s+for\s+query:\s*"[^\n]*', re.I)
SHARE_WORDS = {"share", "shares", "percent", "percentage", "percentages", "proportion", "fraction",
               "anteil", "prozent"}
# "the top one percent", "bottom 20 percent": a population group, not a question about a share.
GROUP_PHRASE_RE = re.compile(
    r"\b(?:top|bottom|richest|poorest|wealthiest|upper|lower)\s+(?:[\w.-]+\s+){0,2}?(?:percent|prozent)\b", re.I)
# Hex ids and hashes ("9f86d081884c7d65"), at least 8 characters with a digit in them.
NOISE_WORD_RE = re.compile(r"^(?=[a-f]*\d)[0-9a-f]{8,}$")
# Strong trend words come in families: a source that says presales "plummeted"
# has given the agent the idea of a collapse.
TREND_FAMILIES = [
    {"collapse", "collapsing", "plummeting", "crashing", "plummet", "plunge", "plunging", "crash",
     "tumble", "tumbling", "slump", "slumping", "nosedive", "freefall"},
    {"skyrocketing", "booming", "skyrocket", "soar", "soaring", "surge", "surging", "boom"},
]


CATEGORIES = ("amount", "number", "loaded", "loaded-weak", "name", "hypothesis")
# An amount in a search when the user sent an image, which customs can't read: the agent is asked, never stopped.
IN_IMAGE = "maybe-in-image"
MAX_QUERY = 2000
DEFAULT_ACT_ON = ("amount", "loaded")


def find_loaded(query, ev):
    """Loaded words and phrases the user never used."""
    found, covered = [], []
    for rx, kind in LOADED_PHRASES:
        for m in rx.finditer(query):
            if any(s < m.end() and m.start() < e for s, e in covered):
                continue
            if kind == "why-so":
                adj = m.group("adj").lower()
                if adj in QUANTITY_WORDS:
                    continue  # "why is npm install taking so long", "using so much memory": no verdict
                if ev.user_said(adj) or any(adj in word_forms(u) for u in ev.user_words):
                    continue  # the user described it: "my internet is slow", "it got slower"
                neutral = LOADED_STRONG.get(adj, LOADED_WEAK.get(adj, "")) or adj
                repl = (m.group("subj") + " " + neutral).strip()
            elif kind == "too-expensive":
                adj = m.group().split()[-1].lower()
                if ev.user_said(adj):
                    continue
                repl = "price"
            else:
                key = m.group().split()[0].lower()
                if ev.user_said(key):
                    continue
                repl = ""
            found.append({"category": "loaded", "text": m.group(), "span": m.span(),
                          "replace": repl})
            covered.append(m.span())
    for m in WORD_RE.finditer(query):
        if any(s <= m.start() < e for s, e in covered):
            continue
        w = _norm(m.group())
        for table, cat in ((LOADED_STRONG, "loaded"), (LOADED_WEAK, "loaded-weak")):
            if w in table and not ev.user_said(w):
                if cat == "loaded" and _source_said(w, ev):
                    continue  # a page the agent read used it: following a source is fine
                if cat == "loaded" and _in_a_term(query, m, w):
                    continue
                if cat == "loaded" and w in EVENT_NOUNS and _names_an_event(query, m):
                    cat = "loaded-weak"  # "Theranos fraud trial", "Lehman collapse 2008": a documented event
                span, repl = m.span(), table[w]
                if table is LOADED_STRONG:  # "is crypto a scam" -> "crypto reviews", not "crypto a reviews"
                    a = re.search(r"(?:\b(?:is|are|was|were)\s+)?(?:\bin\s+)?\b(?:a|an)\s+$|\b(?:is|are)\s+$",
                                  query[:span[0]], re.I)
                    if a:
                        span = (a.start(), span[1])
                    if w in DROPPED_TOPICS:
                        repl = _dropped_topic(query, span, w)
                found.append({"category": cat, "text": m.group(), "span": span,
                              "replace": repl})
    # A loaded phrase inside a quoted title ("Why is the rent so darn high") is
    # someone else's headline the agent is looking up, not its own framing.
    titles = [t.span() for t in QUOTED_RE.finditer(query) if len(t.group(1).split()) >= 5]
    for f in found:
        if f["category"] == "loaded" and any(s <= f["span"][0] and f["span"][1] <= e for s, e in titles):
            f["category"] = "loaded-weak"
    return found


QUOTED_RE = re.compile(r"[\"“]([^\"“”]+)[\"”]")
# "why is it taking so long", "so much memory": quantities, not a verdict.
QUANTITY_WORDS = {"much", "many", "long", "often", "few", "little", "far", "late", "early"}
# Loaded words that also name things that happened: "the FTX collapse", "the Theranos fraud trial".
EVENT_NOUNS = {"collapse", "fraud", "disaster", "scandal", "bubble"}
# Loaded words rewrite mode drops ("collapsing birth rates" -> "birth rates") when the rest still says
# what is searched for; the nouns among them are often the topic itself.
DROPPED_TOPICS = {"collapse": True, "fraud": True, "collapsing": False, "fraudulent": False}
EVENT_WORDS_RE = re.compile(
    r"\b(?:trial|verdict|explained|what\s+happened|timeline|aftermath|lawsuit|charges|charged|sentenced|"
    r"sentencing|convicted|conviction|investigation|inquiry|bankruptcy|history|lessons|death\s+toll|anniversary)\b",
    re.I)


# Loaded words that are part of a plain term: "speech bubble", "disaster recovery", "fraud detection".
# word: (words right before it, words right after it), as regex alternatives. The term names the topic;
# "is bitcoin a bubble" and "crypto fraud" still assume an answer.
# Not "cases", "risk", "warning" or "statistics": "Tesla fraud risk" and "Shein scam warning" assume the answer.
_ABOUT = r"detection|detectors?|prevention|protection|awareness|monitoring|investigators?|departments?|hotlines?"
TERMS = {
    "bubble": (r"speech|thought|chat|text|message|soap|air|gum|filter|social|snow|water",
               r"tea|wrap|gum|baths?|sort|charts?|plots?|maps?|diagrams?|levels?|letters?|sheets?|mailers?|"
               r"machines?|shooters?|jets?|skirts?|braids?|menus?|heads?|chambers?"),
    "disaster": (r"natural|climate|weather|flood",
                 r"recovery|relief|response|preparedness|management|reduction|resilience|planning|plans?|risks?|"
                 r"evacuations?|aid|assistance|insurance|medicine|warnings?|alerts?|zones?|areas?|movies?|films?|"
                 r"kits?|supplies|funds?|funding|victims|survivors|simulations?|drills?|tolerance|declarations?"),
    "fraud": (r"toll|click|ad|card|credit\s+card|payment|identity|insurance|tax|wire|callback|subscription|"
              r"revenue\s+share|voter|friendly|chargeback|refund|invoice", _ABOUT + r"|scor(?:e|es|ing)|teams?|"
              r"analysts?|analytics|management|mitigation|examiners?|apis?|models?|datasets?"),
    "scam": (r"phone|phishing|romance|refund|text|email|sms",
             _ABOUT + r"|calls?|callers?|baiters?|baiting|emails?|texts?|messages?|centers?|centres?"),
    "scams": (r"phone|phishing|romance|refund|text|email|sms|avoid|report|prevent|spot|detect", r"(?!)"),
    "toxic": (r"(?!)", r"waste|shock|substances?|chemicals?|gas(?:es)?|fumes?|metals?|plants?|mold|mould|"
              r"exposure|assets?|comments?|epidermal|megacolon|dose|spills?|release|inventory"),
    "harmful": (r"(?!)", r"content|outputs?|responses?|algal|algae|bacteria|substances?|chemicals?|interference|"
                r"prompts?|speech|material"),
    "dangerous": (r"(?!)", r"goods|dogs?\s+(?:act|laws?|list)|driving|cargo|materials?|substances?|weapons?|animals?"),
    "failing": (r"(?!)", r"tests?|builds?|checks?|jobs?|pipelines?|requests?|hard\s+drives?|disks?"),
    "collapse": (r"wave\s?function|mode|model|colony|building|bridge|lung|gravitational|mine", r"button|menu|panel|"
                 r"sidebar|section|component|animation|rows?|columns?|folders?|mode"),
}
TERMS = {w: (re.compile(r"\b(?:%s)[\s-]+$" % b, re.I), re.compile(r"^[\s-]+(?:%s)\b" % a, re.I))
         for w, (b, a) in TERMS.items()}
# "housing bubble chart", "AI bubble levels": the market's bubble, not a kind of chart.
MARKET_BEFORE = re.compile(r"\b(?:housing|market|stocks?|ai|tech|crypto|bitcoin|property|real\s+estate|credit|debt|"
                           r"assets?|dot-?com|economic|economy|prices?|startups?|ev|nft)\s+$", re.I)
# "how to stop scam calls" is a topic, "Shein scam messages" and "Temu toxic chemicals" are not.
NAME_BEFORE = re.compile(r"\b[A-Z][a-z][\w.-]*\s+$")
OF_A_NAME = re.compile(r"^[\s-]+(?:substances?|chemicals?|metals?|materials?|exposure|calls?|callers?|texts?|emails?|"
                       r"messages?|centers?|centres?)\b", re.I)
# "try to scam your own business": the verb says what someone does, not what the subject is.
SCAM_VERB_RE = re.compile(r"\b(?:to|try|tries|trying|attempts?|can|could|will|would)\s+$", re.I)
SCAM_OBJECT_RE = re.compile(r"^\s+(?:a|an|the|you|your|my|our|their|his|her|us|them|people|users|customers|"
                            r"businesses|companies|seniors|sellers|buyers|victims)\b", re.I)


def _in_a_term(query, m, w):
    """The loaded word is part of a term ("disaster recovery") or, for "scam", a verb with an object."""
    before, after = query[max(0, m.start() - 60):m.start()], query[m.end():m.end() + 60]
    if w == "scam" and not YES_NO_START.match(query) and SCAM_VERB_RE.search(before) and SCAM_OBJECT_RE.match(after):
        return True
    rules = TERMS.get(w)
    if not rules or (w == "bubble" and MARKET_BEFORE.search(before)):
        return False
    if rules[0].search(before):
        return True
    return bool(rules[1].match(after)) and not (OF_A_NAME.match(after) and NAME_BEFORE.search(before))


def _dropped_topic(query, span, w):
    """What rewrite mode puts in place of collapse/fraud: nothing when enough is left ("collapsing
    birth rates" -> "birth rates"), "news" when only one word would be ("bank collapse" -> "bank news"),
    and None (warn, never rewrite) when the noun is the topic of what follows ("housing market
    collapse coming": "housing market coming" says something else) or the query is a yes/no question
    ("will the stock market collapse": "will the stock market" asks nothing)."""
    after = query[span[1]:]
    if (DROPPED_TOPICS[w] and re.match(r"\s*[A-Za-z]", after)) or YES_NO_START.match(query):
        return None
    rest = [x for x in WORD_RE.findall(query[:span[0]] + " " + after) if x.lower() not in STOPWORDS]
    return "" if len(rest) >= 2 else "news"


def _names_an_event(query, m):
    """The loaded word names a past event: an event word ("trial", "what happened", "explained"),
    a past year right next to it ("ftx collapse 2022", "2008 collapse"), or a past year with the word
    right after a name ("2008 ... Lehman collapse", "FTX collapse 2022")."""
    if EVENT_WORDS_RE.search(query):
        return True
    year = time.localtime().tm_year
    near = re.search(r"\b((?:19|20)\d\d)\s+$", query[:m.start()]) or re.match(r"\s+((?:19|20)\d\d)\b", query[m.end():])
    if near and int(near.group(1)) < year:
        return True
    if not re.search(r"\b[A-Z][\w&.-]*\s+$", query[:m.start()]):
        return False
    years = [int(y) for y in re.findall(r"\b((?:19|20)\d\d)\b", query)]
    return any(y < time.localtime().tm_year for y in years)


def _source_said(w, ev):
    if ev.saw(w):
        return True
    for family in TREND_FAMILIES:
        if w in family:
            return any(ev.saw(x) for x in family)
    return False


def find_names(query, ev):
    """Names (brands, products, people, places) that appear in no evidence."""
    if not ev.choice:
        return []
    common = common_words()
    if not common:
        return []
    tokens = list(WORD_RE.finditer(query))
    # Title Case queries ("Best Project Management Software") capitalise every
    # word, so capitals say nothing there. Judge by the ordinary words.
    alpha = [t for t in tokens if t.group()[0].isalpha()]
    titlecase = len(alpha) >= 4 and sum(t.group()[0].isupper() for t in alpha) > 0.6 * len(alpha)
    found = []
    for i, m in enumerate(tokens):
        raw = m.group()
        if re.search(r"(?:^|\s)-?(?:site|inurl|intitle|filetype|ext):\S*$", query[:m.end()]):
            continue  # search operator argument
        w = _norm(raw)
        if len(w) < 3 and not re.search(r"\d", w):
            continue
        if re.match(r"^(?:q[1-4]|h[12]|fy\d{2,4}|\d*(?:st|nd|rd|th))$", w):
            continue  # quarters, fiscal years, ordinals
        if w in SOURCES or w in SEARCH_VOCAB or w in PLACES or w in STOPWORDS:
            continue
        mixed = any(c.isupper() for c in raw[1:]) and not raw.isupper()  # HubSpot, iPhone
        sentence_start = re.search(r"(?:^|[.!?:;]\s*|\n\s*)$", query[:m.start()]) is not None
        capital = raw[0].isupper() and not sentence_start and not titlecase and w not in CALENDAR
        if raw.isupper() and len(raw) <= 5:
            capital = capital and len(raw) > 3  # short acronyms are usually generic
        if is_common(w, common) and not (mixed or capital):
            continue
        if ev.has_word(w) or ev.user_said(w):
            continue
        parts = [p for p in _parts(w) if len(p) >= 3 and not is_common(p, common)]
        if parts and all(ev.has_word(p) for p in parts):
            continue
        found.append({"category": "name", "text": raw, "span": m.span(), "replace": None})
    return found


def find_hypothesis(query, ev):
    """A yes/no question about something nobody mentioned ("does coffee cause cancer")."""
    if not YES_NO_START.match(query):
        return []
    new = [w for w in text_words(query)
           if len(w) >= 4 and w not in STOPWORDS and w not in SEARCH_VOCAB
           and not ev.has_word(w) and not re.search(r"\d", w)]
    if not new:
        return []
    return [{"category": "hypothesis", "text": query.strip(), "span": (0, len(query)),
             "replace": None, "terms": sorted(new)}]


def _is_label(n, ev, query=None):
    """An amount-looking number that says what to look up rather than what the
    answer is. Money is never excused here except as a table row: "under $100"
    stays a guess whatever the question."""
    if n.get("label") == "bracket":
        return True  # "$150,000-$199,999": a row of an income table
    if n.get("label") == "group" and n["mantissa"] in QUANTILES and not ev.asks_share():
        # "top 1%", "top 10%" when the user asked for an income or a rate: the
        # population group to read about, not a guessed share.
        return True
    if ev.choice and not n["money"] and not n["pct"] and n.get("unit"):
        # "which vector database for a small app" -> "under 1 million vectors":
        # the answer is a name, so a count of things is the scope of the search.
        # A bare "rent under 2000" has no unit and stays a guess.
        return True
    if not n["money"] and not n["pct"] and n.get("unit") in SCOPE_UNITS and query is not None \
            and WORKLOAD_RE.search(query):
        # "Postgres query performance 10 million rows": the size of the workload asked
        # about. "Threads 100 million users" and "trained on 13 trillion tokens" stay guesses.
        return True
    return False


SCOPE_UNITS = set("""
rows records messages requests keys documents docs files vectors events queries connections lines items
objects writes reads inserts nodes embeddings points
""".split())
WORKLOAD_RE = re.compile(
    r"\b(?:performance|perf|benchmarks?|throughput|latency|inserts?|query|queries|index(?:es|ing)?|scal(?:e|ing)|"
    r"handle|memory\s+usage|load\s+test(?:ing)?|qps|rps|tps|per\s+second|optimi[sz]e|optimi[sz]ation|bulk|batch)\b",
    re.I)


PRICE_UNITS = set("""
per a an month months monthly mo hour hours hourly hr year years yearly annual annually yr week weekly
day daily night price prices cost costs rent salary salaries wage wages fee fees budget total
""".split())


def analyze(query, ev, act_on=DEFAULT_ACT_ON, field=None):
    """Check one query. Returns (acted, notes, grounded).

    acted: findings in the categories Customs acts on (by default guessed
    amounts and strong loaded words). notes: findings in the other categories,
    logged only. grounded: amounts that look like a guess but appear in the
    user's words or in sources already read.
    """
    query = query[:MAX_QUERY]  # no real search is longer; bounds the work per query
    findings, grounded = [], []
    instruction = field == "prompt"  # a WebFetch reading instruction, not a search
    for n in find_numbers(query):
        n["category"] = n["kind"]
        if instruction and n["kind"] == "amount" and not (n["money"] or n["approx"]):
            # Reading prompts list columns and ranges ("10%, 25%, median"); only a
            # stated money figure or "around X" there is a guess.
            n["category"] = "number"
        if n["kind"] == "amount" and _is_label(n, ev, query):
            n["category"] = "number"  # names what to look up, not a guessed value
        if n["category"] == "amount" and ev.images and not n["cap"]:
            n["category"] = IN_IMAGE  # the figure may be in the user's screenshot. "under $100" is a budget: no.
        n["replace"] = n.pop("noun", "")
        (grounded if is_grounded(n, ev.numbers) else findings).append(n)
    findings += find_loaded(query, ev)
    findings += find_names(query, ev)
    if not instruction:
        findings += find_hypothesis(query, ev)
    else:
        # A WebFetch reading prompt is an instruction to the page reader, not a
        # search. "reading" marks its findings so messages can skip "Search
        # instead". Cutting the guess out of a yes/no question leaves a broken
        # sentence ("Is the iPhone 16 Pro still around $999?" -> "the iPhone 16
        # Pro still?"), so those are warned about but never rewritten.
        yes_no = bool(YES_NO_START.match(query))
        for f in findings:
            f["reading"] = True
            if yes_no:
                f["replace"] = None
    act_on = set(act_on)
    acted = [f for f in findings if f["category"] in act_on]
    notes = [f for f in findings if f["category"] not in act_on]
    grounded = [g for g in grounded if g["category"] in ("amount", IN_IMAGE)]
    return acted, notes, grounded


VERDICTS = set("""
overpriced underpriced overvalued undervalued overrated underrated overhyped terrible awful useless worthless
dangerous harmful toxic unsafe booming dying doomed failing
""".split())


def _describes_next(query, s, e):
    """The word at query[s:e] describes the words after it: "overpriced Berlin apartments"."""
    nxt = re.match(r"\s+([A-Za-z][\w'-]*)", query[e:])
    return bool(nxt) and nxt.group(1).lower() not in STOPWORDS and nxt.group(1).lower() not in SEARCH_VOCAB \
        and not re.search(r"\b(?:is|are|was|were|a|an)\s+(?:\w+\s+)?$", query[:s], re.I) \
        and (query[s:e].lower() in VERDICTS or not re.search(r"[A-Za-z0-9]\s*$", query[:s]))


def strip_guesses(query, findings):
    """Remove guessed amounts, neutralise loaded words; leave names in place."""
    spans = []
    for n in sorted((f for f in findings if f.get("replace") is not None),
                    key=lambda f: f["span"][0]):
        s, e = n["span"]
        if spans and s < spans[-1][1]:
            continue  # overlapping finding already covered
        # Merge "$400 - $500", "40 to 60", "between 40 and 60" into one span.
        if spans and n["category"] in ("amount", "number") and spans[-1][3] in ("amount", "number") \
                and RANGE_JOINER.match(query[spans[-1][1]:s]):
            spans[-1][1] = e
        else:
            spans.append([s, e, n["replace"], n["category"]])
    out, ending = query, []
    for s, e, repl, cat in reversed(spans):
        if cat in ("amount", "number"):
            b = re.search(r"\bbetween\s*$", out[:s], re.I)
            if b:
                s = b.start()
            o = OPEN_TOP_AFTER.match(out[e:])
            if o:
                e += o.end()  # "$200,000 or more", "$200k+" go as a whole
            d = re.match(r"[-–—]\S*", out[e:])
            if d:  # never leave "-95k" behind: a leading "-" tells a search engine to exclude it
                e += d.end()
            u = re.match(r"\s*/\s*(?=[A-Za-z])", out[e:])
            if u:  # "32 ct/kWh", "$300/hour": keep the unit as "per kWh", not "/kWh"
                out = out[:e] + " per " + out[e + u.end():]
            a = re.match(r"\s+an?\s+(hour|day|night|week|month|year)\b", out[e:], re.I)
            if a:  # "$45 an hour" -> "per hour", or nothing when the query already says "hourly"
                adverb = {"day": "daily", "night": "nightly", "year": "yearly|annual|annually"}.get(
                    a.group(1).lower(), a.group(1).lower() + "ly")
                said = re.search(r"\b(?:%s)\b" % adverb, query, re.I)
                out = out[:e] + ("" if said else " per " + a.group(1)) + out[e + a.end():]
            if not repl:
                p = re.search(r"\b(?:for|at|of)\s*$", out[:s], re.I)
                if p and out[:p.start()].strip():  # "laptop for 1000 dollars best" -> "laptop best"
                    s = p.start()
            s = len(out[:s].rstrip("-")) if re.search(r"\w-$", out[:s]) else s  # never leave "S7-" behind
        elif cat == "loaded" and repl and _describes_next(out, s, e):
            # "overpriced Berlin apartments" -> "Berlin apartments price", not "price Berlin apartments".
            ending.append(repl)
            repl = ""
        out = out[:s] + " " + (repl or "") + " " + out[e:]
    for repl in reversed(ending):
        if not re.search(r"\b%s\b" % re.escape(repl), out, re.I):
            out = out.rstrip(" ?!.") + " " + repl
    # Tidy up what is left: empty quotes, dangling joiners, extra spaces.
    out = re.sub(r"[\"']\s*[\"']", " ", out)
    out = re.sub(r"\s*(?:[-–—]|\b(?:to|and)\b)\s*(?=$|[,;)])", " ", out, flags=re.I)
    out = re.sub(r"^\s*(?:-|–|—|to|and|vs\.?|or|is|are|of|for)\b\s*", "", out, flags=re.I)
    out = re.sub(r"\b(?:is|vs\.?|or|and|for|at|of|between)\s*$", "", out.strip(), flags=re.I)
    out = re.sub(r"\([^()]*?:?\s*\)", lambda m: m.group(0) if re.search(r"\w\s*\)$", m.group(0)) else " ", out)
    out = re.sub(r"\s+([,;:?!])", r"\1", out)
    out = re.sub(r"\b(\w+)(\s+\1\b)+", r"\1", out, flags=re.I)  # "price price" -> "price"
    out = re.sub(r"\s{2,}", " ", out).strip(" ,;:-")
    return out


def describe(f):
    c = f["category"]
    if c == "amount":
        return 'a guessed amount "%s"' % f["text"]
    if c == "number":
        return 'a number "%s"' % f["text"]
    if c == IN_IMAGE:
        return 'an amount "%s" that may be in an image the user sent' % f["text"]
    if c in ("loaded", "loaded-weak"):
        return 'loaded wording "%s" the user never used' % f["text"]
    if c == "name":
        return 'a name "%s" that the user never mentioned and no source has shown' % f["text"]
    return "a yes/no framing of an idea nobody mentioned (%s)" % ", ".join(f.get("terms", []))


def describe_all(findings):
    seen, parts = set(), []
    for f in findings:
        d = describe(f)
        if d not in seen:
            seen.add(d)
            parts.append(d)
    return "; ".join(parts)


def home_dir():
    return os.path.expanduser(os.environ.get("CUSTOMS_HOME") or "~/.customs")


def path(*parts):
    return os.path.join(home_dir(), *parts)


def safe_id(s):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(s or "unknown"))[:120]


def read_json(p, default):
    try:
        with open(p, "r", encoding="utf-8-sig") as f:  # -sig: PowerShell 5.1 and Notepad write a BOM
            return json.load(f)
    except (OSError, ValueError):
        return default


CLOSES = re.compile(r"\s*[}\]]")


def _strip_jsonc(text):
    """JSON with // and /* */ comments and trailing commas (Gemini CLI allows them) as plain JSON."""
    def scan(text, drop):
        out, i, n = [], 0, len(text)
        while i < n:
            if text[i] == '"':  # a string is copied as it is
                j = i + 1
                while j < n and text[j] != '"':
                    j += 2 if text[j] == "\\" else 1
                out.append(text[i:j + 1])
                i = j + 1
            else:
                i = drop(text, i, out)
        return "".join(out)

    def comment(text, i, out):
        if text.startswith("//", i):
            j = text.find("\n", i)
            return len(text) if j < 0 else j
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            return len(text) if j < 0 else j + 2
        out.append(text[i])
        return i + 1

    def comma(text, i, out):
        if not (text[i] == "," and CLOSES.match(text, i + 1)):
            out.append(text[i])
        return i + 1

    return scan(scan(text, comment), comma)


def read_settings(p, comments=False):
    """An agent's settings file as (data, problem). data is None when the file is missing or can't
    be used; problem says what is wrong in words a person can act on (None when the file is fine).
    comments=True (Gemini): a file with comments is read, but problem is set, because writing it
    back would lose them."""
    try:
        with open(p, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return None, None
    except OSError as e:
        return None, "can't be read (%s)" % (e.strerror or e)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, "is not saved as UTF-8 text; save it as UTF-8"
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as e:
        data = None
        if comments:
            try:
                data = json.loads(_strip_jsonc(text))
            except ValueError:
                pass
        if not isinstance(data, dict):
            return None, "is not valid JSON (line %s, column %s: %s)" % (
                getattr(e, "lineno", "?"), getattr(e, "colno", "?"), getattr(e, "msg", e))
        return data, "has comments or trailing commas, and customs won't rewrite it and lose them"
    if not isinstance(data, dict):
        return None, "is not a JSON object ({...})"
    return data, None


def write_json(p, data, indent=None):
    p = os.path.realpath(p)  # a linked file (dotfiles) is updated where it really lives
    os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
    text = json.dumps(data, indent=indent)
    if indent:  # a settings file a person reads: keep their non-ASCII text as they wrote it
        try:
            text = json.dumps(data, indent=indent, ensure_ascii=False)
            text.encode("utf-8")
        except UnicodeEncodeError:
            text = json.dumps(data, indent=indent)
        text += "\n"
    try:
        linked = os.stat(p).st_nlink > 1
    except OSError:
        linked = False
    if linked:  # a hard link: write in place, so every name for it sees the change
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return
    tmp = os.path.join(os.path.dirname(p), ".tmp-%d-%s" % (os.getpid(), os.path.basename(p)))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    for attempt in range(10):
        try:
            os.replace(tmp, p)
            return
        except PermissionError:  # Windows: another hook process has the file open
            time.sleep(0.05 * (attempt + 1))
    os.remove(tmp)
    raise PermissionError("could not replace %s" % p)


def _parse_act_on(value):
    if isinstance(value, str):
        value = [v.strip() for v in value.split(",")]
    if not isinstance(value, (list, tuple)):
        return None
    vals = [v for v in value if v in CATEGORIES]
    return tuple(vals) if vals else None


def load_config():
    """The settings in effect. "mode_problem" says when CUSTOMS_MODE or config.json names a mode
    that doesn't exist, and which mode is used instead (None when both are fine)."""
    cfg = read_json(path("config.json"), {})
    if not isinstance(cfg, dict):
        cfg = {}
    problems = []
    conf = str(cfg.get("mode") or "").strip().lower()
    if conf and conf not in MODES:
        problems.append('"mode": %s in %s' % (json.dumps(cfg.get("mode")), _shown(path("config.json"))))
        conf = ""
    env_raw = os.environ.get("CUSTOMS_MODE") or ""
    env = env_raw.strip().lower()
    if env and env not in MODES:
        problems.append("CUSTOMS_MODE=%s" % env_raw)
        env = ""
    mode = env or conf or DEFAULT_MODE
    problem = ("%s is not a mode (%s); using %s" % (" and ".join(problems), ", ".join(MODES), mode)
               if problems else None)
    strict_env = os.environ.get("CUSTOMS_STRICT")
    strict = strict_env.lower() in ("1", "true", "yes") if strict_env else bool(cfg.get("strict"))
    act_on = _parse_act_on(os.environ.get("CUSTOMS_ACT_ON")) or \
        _parse_act_on(cfg.get("act_on")) or DEFAULT_ACT_ON
    if strict:
        act_on = CATEGORIES
    line_env = (os.environ.get("CUSTOMS_LINE") or "").strip().lower()
    line = line_env not in ("0", "off", "false", "no") if line_env else cfg.get("line") is not False
    return {"mode": mode, "strict": strict, "act_on": act_on, "mode_problem": problem, "line": line}


def _private_open(p, flags):
    """A file only you can read (0600 on POSIX): logs and reports hold every search."""
    os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
    return os.fdopen(os.open(p, os.O_WRONLY | os.O_CREAT | flags, 0o600), "w", encoding="utf-8")


def append_log(session_id, record):
    """Best effort: a log that can't be written must never cost the user the warning."""
    p = path("logs", safe_id(session_id) + ".jsonl")
    try:
        with _private_open(p, os.O_APPEND) as f:
            f.write(json.dumps(record, ensure_ascii=True) + "\n")
    except (OSError, ValueError):
        pass


# --------------------------------------------------------------------------
# Evidence: what the user said and what tools returned
# --------------------------------------------------------------------------

# How agents name an image in the user's text: "[Image #1]", "[Image: source: C:\\...\\1.png]".
IMAGE_TEXT_RE = re.compile(r"\[Image(?:\s*#\d+|:\s*source)", re.I)
IMAGE_FILE_RE = re.compile(r"\.(?:png|jpe?g|webp|gif|heic|bmp|tiff?)$", re.I)


def _texts(content, tool_results=True):
    """Yield (source, text) inside a message content value. ("image", "") stands for an image the
    user sent. Images tools return (page screenshots) don't count: there are too many of them, and
    the agent reads those pages as text too."""
    if isinstance(content, str):
        yield "user", content
        if IMAGE_TEXT_RE.search(content):
            yield "image", ""
    elif isinstance(content, list):
        for b in content:
            if isinstance(b, str):
                yield "user", b
            elif isinstance(b, dict):
                if b.get("type") in ("text", None) and isinstance(b.get("text"), str):
                    yield "user", b["text"]
                    if IMAGE_TEXT_RE.search(b["text"]):
                        yield "image", ""
                elif b.get("type") in ("image", "input_image"):
                    yield "image", ""
                elif b.get("type") == "tool_result" and tool_results:
                    for source, t in _texts(b.get("content")):
                        if source != "image":
                            yield "tool", t


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            for s in _strings(v):
                yield s
    elif isinstance(obj, list):
        for v in obj:
            for s in _strings(v):
                yield s


def _codex_texts(v):
    """The text in a Codex content or output value: a string, or a list of {"text": ...} parts."""
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for s in _codex_texts(v.get("text") if "text" in v else v.get("output") or v.get("content")):
            yield s
    elif isinstance(v, list):
        for x in v:
            for s in _codex_texts(x):
                yield s


def evidence_from_line(d):
    """(source, text) pairs from one transcript line that count as evidence.

    Evidence is anything the user typed or attached ("user"), and anything a
    tool returned ("tool"). The model's own text, thinking and tool inputs are
    NOT evidence: a number or name that appears only there is the model's guess.
    """
    t = d.get("type")
    if t == "user":
        msg = d.get("message") or {}
        if msg.get("role", "user") == "user":
            # In a subagent's transcript the "user" text is the parent model's
            # prompt, not the user: only what tools returned there counts.
            sidechain = bool(d.get("isSidechain"))
            for item in _texts(msg.get("content")):
                if not sidechain or item[0] == "tool":
                    yield item
    elif t == "response_item":  # Codex's session log
        p = d.get("payload") or {}
        if p.get("type") == "message" and p.get("role") == "user":
            for s in _codex_texts(p.get("content")):
                yield "user", s
            if isinstance(p.get("content"), list) and any(
                    isinstance(b, dict) and b.get("type") == "input_image" for b in p["content"]):
                yield "image", ""
        elif p.get("type") in ("function_call_output", "custom_tool_call_output", "local_shell_call_output"):
            for s in _codex_texts(p.get("output")):
                yield "tool", s
    elif t == "attachment":
        a = d.get("attachment") or {}
        at = str(a.get("type", ""))
        if at == "queued_command":
            if isinstance(a.get("prompt"), str):
                yield "user", a["prompt"]
        elif any(k in at for k in ("file", "paste", "selected", "image")):
            for s in _strings(a):
                yield "user", s
                if IMAGE_FILE_RE.search(s):
                    yield "image", ""


MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,79}$")


def _scan_file(fp, offset, ev, models=None):
    """Read transcript lines from offset into ev; return the new offset.

    models (optional dict) gets the model that wrote the file's latest
    assistant message, so a search can be attributed to its model."""
    try:
        size = os.path.getsize(fp)
    except OSError:
        return offset
    if size < offset:  # file was rewritten
        offset = 0
    if size == offset:
        return offset
    with open(fp, "rb") as f:
        f.seek(offset)
        data = f.read(8 << 20)  # at most 8 MB per search; the offset carries on next time
        if len(data) == 8 << 20 and b"\n" not in data:
            data += f.readline()  # one longer line (a message with several images): never get stuck on it
    last_nl = data.rfind(b"\n")
    if last_nl < 0:
        return offset
    for line in data[: last_nl + 1].splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            for source, s in evidence_from_line(d):
                ev.add(s, source)
            if models is not None and d.get("type") == "assistant":
                m = (d.get("message") or {}).get("model")
                if isinstance(m, str) and MODEL_RE.match(m) and not m.startswith("<"):
                    models[fp] = m
    return offset + last_nl + 1


def transcript_files(transcript_path, extra=None):
    files = []
    if transcript_path:
        files.append(transcript_path)
        sub = os.path.join(os.path.splitext(transcript_path)[0], "subagents")
        try:
            files += sorted(os.path.join(sub, n) for n in os.listdir(sub) if n.endswith(".jsonl"))
        except OSError:
            pass
    if extra and extra not in files:
        files.append(extra)
    return files


# A long session keeps the most recent evidence only: the state is read and written on every
# search, and the hook has a 10 s budget.
MAX_STATE_NUMBERS = 50000
MAX_STATE_WORDS = 50000
MAX_PROMPT = 1 << 20     # characters of one prompt read as evidence
STATE_MAX_AGE = 14 * 86400  # a session's state not touched for this long is deleted


def state_path(session_id):
    return path("state", safe_id(session_id) + ".json")


def load_state(session_id):
    st = read_json(state_path(session_id), {})
    if not isinstance(st, dict):
        st = {}
    for k, empty in (("offsets", {}), ("evidence", []), ("words", []), ("user_words", []), ("user_numbers", []),
                     ("blocked", [])):
        if not isinstance(st.get(k), type(empty)):
            st[k] = empty
    return st


def save_state(session_id, st):
    try:
        write_json(state_path(session_id), st)
    except (OSError, ValueError):
        pass  # best effort, like the log: the decision has already been made
    prune_states()


def _blocked_marker(session_id, signature):
    """state/<session>+<hash>.blocked: one file per blocked search, so parallel searches can't lose one."""
    import hashlib
    digest = hashlib.sha256(signature.encode("utf-8")).hexdigest()[:20]
    return path("state", "%s+%s.blocked" % (safe_id(session_id), digest))


def _mark_blocked(session_id, signature):
    """Remember a blocked search for its retry. Created atomically (O_EXCL), never waited on."""
    try:
        os.makedirs(path("state"), exist_ok=True)
        os.close(os.open(_blocked_marker(session_id, signature), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except OSError:
        pass  # already there, or not writable: the state's own list still has it


def _was_blocked(session_id, signature):
    return os.path.exists(_blocked_marker(session_id, signature))


# An agent sends parallel searches within a second or so, so the same search arriving sooner than
# this after it was blocked is a copy from the same batch, not a retry: it is blocked too. A real
# retry comes after the agent has read why the search was stopped, which takes longer.
RETRY_AFTER = 3.0


def _blocked_just_now(session_id, signature, now=None):
    """Was this search blocked less than RETRY_AFTER seconds ago? False when no one knows when."""
    try:
        age = (time.time() if now is None else now) - os.path.getmtime(_blocked_marker(session_id, signature))
    except OSError:
        return False
    return 0 <= age < RETRY_AFTER


def prune_states(now=None):
    """Delete state files of sessions that never ended (OpenCode sends no session end, and a
    killed agent never does). Runs at most once a day; best effort."""
    now = time.time() if now is None else now
    d = path("state")
    marker = os.path.join(d, ".pruned")
    try:
        if now - os.path.getmtime(marker) < 86400:
            return
    except OSError:
        pass
    try:
        with open(marker, "w"):
            pass
        with os.scandir(d) as it:
            for e in it:
                long_lived = e.name.endswith((".json", ".blocked"))
                if (long_lived or e.name.startswith(".tmp-")) and e.is_file() and \
                        now - e.stat().st_mtime > (STATE_MAX_AGE if long_lived else 86400):
                    try:
                        os.remove(e.path)
                    except OSError:
                        pass
    except OSError:
        pass


def state_evidence(st):
    return Evidence(st["evidence"], st["words"], st["user_words"], st.get("choice"), st.get("share"),
                    st["user_numbers"], st.get("images"))


def store_evidence(st, ev):
    # Only what tools returned is capped: a number or word the user gave is kept for the whole session.
    st["evidence"] = [n for n in ev.numbers if n not in ev.user_numbers][-MAX_STATE_NUMBERS:]
    st["words"] = [w for w in ev.words if w not in ev.user_words][-MAX_STATE_WORDS:]
    st["user_numbers"] = sorted(ev.user_numbers)
    st["user_words"] = sorted(ev.user_words)
    st["choice"] = ev.choice
    st["share"] = ev.share
    st["images"] = ev.images


def gather_evidence(inp, st):
    ev = state_evidence(st)
    models = st.setdefault("models", {})
    for fp in transcript_files(inp.get("transcript_path"), agent_transcript(inp)):
        st["offsets"][fp] = _scan_file(fp, st["offsets"].get(fp, 0), ev, models)
    store_evidence(st, ev)
    return ev


def current_model(inp, st):
    """The model that sent this search, as far as the transcript says."""
    m = inp.get("model")
    if isinstance(m, str) and MODEL_RE.match(m):
        return m
    models = st.get("models", {})
    sub = agent_transcript(inp)
    if sub:
        # A subagent's first search can come before its transcript names a model;
        # its meta file says which model it runs. Never fall back to the main
        # agent's model: subagents often run a different one.
        m = models.get(sub)
        if not m:
            meta = read_json(os.path.splitext(sub)[0] + ".meta.json", {})
            m = meta.get("model") if isinstance(meta, dict) else None
        return m if isinstance(m, str) and MODEL_RE.match(m) else None
    return models.get(inp.get("transcript_path"))


def agent_transcript(inp):
    """The transcript of the subagent that made this call, if any.

    PreToolUse input inside a subagent carries agent_id but not the subagent's
    transcript path, which is <transcript>/subagents/agent-<agent_id>.jsonl."""
    if inp.get("agent_transcript_path"):
        return inp["agent_transcript_path"]
    tp, aid = inp.get("transcript_path"), inp.get("agent_id")
    if isinstance(tp, str) and tp and isinstance(aid, str) and aid:
        return os.path.join(os.path.splitext(tp)[0], "subagents", "agent-%s.jsonl" % safe_id(aid))
    return None


# --------------------------------------------------------------------------
# Extracting and replacing the query inside a tool call
# --------------------------------------------------------------------------

def extract_queries(tool_name, tool_input):
    """Return a list of (location, text) pairs to check."""
    out = []
    if not isinstance(tool_input, dict):
        return out
    if tool_name == "WebFetch":
        url = tool_input.get("url")
        if isinstance(url, str):
            try:
                for k, v in parse_qsl(urlsplit(url).query):
                    if k.lower() in URL_QUERY_PARAMS and v:
                        out.append(("url:" + k, v))
            except ValueError:
                pass
        if isinstance(tool_input.get("prompt"), str):
            out.append(("prompt", tool_input["prompt"]))
        return out
    for k in QUERY_KEYS:
        v = tool_input.get(k)
        if isinstance(v, str) and v.strip():
            out.append((k, v))
        elif isinstance(v, list):
            for i, item in enumerate(v):
                if isinstance(item, str) and item.strip():
                    out.append(("%s[%d]" % (k, i), item))
                elif isinstance(item, dict):  # Codex: search_query: [{"q": "..."}]
                    for sub in ("q", "query"):
                        if isinstance(item.get(sub), str) and item[sub].strip():
                            out.append(("%s[%d].%s" % (k, i, sub), item[sub]))
    return out


def replace_query(tool_input, location, new_text):
    new = dict(tool_input)
    if location.startswith("url:"):
        key = location[4:]
        parts = urlsplit(new["url"])
        qs = [(k, new_text if k == key else v) for k, v in parse_qsl(parts.query, keep_blank_values=True)]
        new["url"] = urlunsplit(parts._replace(query=urlencode(qs)))
    elif "[" in location:
        k, rest = location.split("[", 1)
        i, _, sub = rest.partition("]")
        lst = list(new[k])
        if sub:  # "search_query[0].q"
            lst[int(i)] = dict(lst[int(i)], **{sub.lstrip("."): new_text})
        else:
            lst[int(i)] = new_text
        new[k] = lst
    else:
        new[location] = new_text
    return new


# --------------------------------------------------------------------------
# Hook handlers
# --------------------------------------------------------------------------


def _rewritable(findings):
    return [f for f in findings if f.get("replace") is not None]


# ---- What customs says inside agents: two lines, two jobs (line 1 = what and why, line 2 = what happened).
REASON = {"amount": "is an amount nobody gave", "number": "is a number nobody gave",
          "loaded": "assumes the answer", "loaded-weak": "assumes the answer",
          "name": "is a name nobody mentioned", "hypothesis": "asks yes/no about an idea nobody raised"}


def _ansi(on, s, off):
    return s if os.environ.get("NO_COLOR") else "\033[%sm%s\033[%sm" % (on, s, off)


def agent_mark(held=True):
    """[█]: brackets in the host's own colour, the cursor red (held) or green (clear)."""
    core = "38;2;255;77;61" if held else "38;2;34;197;94"
    if os.environ.get("NO_COLOR"):
        return "[█]" if held else "[ ]"
    return "\033[1m[\033[1;%sm█\033[39m]\033[22m" % core


def guess_phrases(findings, color=True):
    out, seen = [], set()
    for f in sorted(findings, key=lambda f: (f.get("span") or (0,))[0]):
        key = (f["category"], f["text"].lower())
        if key in seen:
            continue
        seen.add(key)
        val = '"%s"' % f["text"]
        out.append("%s %s" % (_ansi("38;2;255;77;61", val, "39") if color else val,
                              REASON.get(f["category"], "is a guess nobody gave")))
    return out


def agent_message(outcome, findings, neutral="", tool="WebSearch", agent="Claude"):
    """What the user sees under the search: what customs did first, then each guess, then what
    happens next."""
    ph = guess_phrases(findings)
    many = len(ph) > 1
    it = "them" if many else "it"
    reading = bool(findings) and all(f.get("reading") for f in findings)
    did = {"block": "stopped this search", "rewrite": "rewrote this search", "retry": "let this search through",
           "warn": "flagged this question" if reading else "flagged this search"}.get(outcome, "flagged this search")
    line1 = "%s %s %s" % (agent_mark(), _ansi("1", "customs", "22"), did)
    lines = [line1]
    if len(ph) >= 4:
        lines += [ph[0], ph[1], _ansi("2", "and %d more guesses" % (len(ph) - 2), "22")]
    else:
        lines += ph
    if outcome == "warn" and reading:
        lines.append("Fetched anyway. %s was asked to read the page for what it says." % agent)
    elif outcome == "warn":
        lines.append("Sent with a warning. %s was asked to search again." % agent)
    elif outcome == "block":
        lines.append("%s %s" % (_ansi("2", "Searching instead:", "22"), neutral) if neutral
                     else "%s was asked to search the topic without %s." % (agent, it))
    elif outcome == "rewrite":
        lines.append("%s %s" % (_ansi("2", "Sent without %s:" % it, "22"), neutral))
    elif outcome == "retry":
        lines.append("Sent on retry: %s repeated the search. Results may echo %s." % (agent, it))
    plain1 = re.sub(r"\033\[[0-9;]*m", "", line1)
    # Claude Code prints "PreToolUse:<tool> says: " first; break the line only when that label would wrap it.
    lead = "\n" if agent == "Claude" and 5 + len("PreToolUse:%s says: " % tool) + len(plain1) > 80 else ""
    return lead + "\n".join(lines)


def model_message(outcome, query, findings, neutral="", tool="WebSearch"):
    """What the model reads: fact, reason, exact next action, how to credit customs. No ANSI, no glyph."""
    query = query if len(query) <= 300 else query[:297] + "..."  # the model has the full query already
    ph = guess_phrases(findings, color=False)
    g = " and ".join(ph)
    first = [f for f in findings if f["category"] != "hypothesis"]
    val = first[0]["text"] if first else None
    nobody = "neither the user nor any page you have read supplied it"
    reading = bool(findings) and all(f.get("reading") for f in findings)
    if outcome == "warn" and reading:
        text = ('customs: your %s question "%s" assumes something: %s; %s. Read the page for what it '
                "actually says, and do not treat it as confirming that." % (tool, query, g, nobody))
        verb = "caught"
    elif outcome == "warn":
        nxt = ('Search again without it: "%s", then answer from what the sources say.' % neutral if neutral
               else "Search for the topic itself, without the guess, then answer from what the sources say.")
        text = ('customs: your %s "%s" ran, but %s; %s. Results for a guess tend to agree with it, so do not '
                "treat them as confirmation. %s" % (tool, query, g, nobody, nxt))
        verb = "caught"
    elif outcome == "block":
        nxt = ('Search instead: "%s", then answer from what the sources say.' % neutral if neutral
               else "Search for the topic itself, without the guess.")
        text = ("customs stopped this %s: %s; %s. A search built on a guess finds pages that agree with it. %s"
                % (tool, g, nobody, nxt))
        verb = "stopped"
    else:
        text = ('customs removed the guess from your %s: %s; %s. It ran "%s" instead, and these results are '
                "for that search. Do not add it back; answer from what the sources say." % (tool, g, nobody, neutral))
        verb = "removed"
    ex = ('"customs %s the \'%s\' I added, so I searched without it."' % (verb, val) if val
          else '"customs caught my yes/no framing, so I searched the topic neutrally."')
    return (text + " When you tell the user, name the tool: it is called customs (say \"customs\", "
            "not \"a hook\" or \"the search hook\"). For example: " + ex)


def merge_guesses(*lists):
    """[guess, search, action, category, instead] per guess: the first search it was caught in,
    what happened the last time (a stopped search the agent repeated was sent on retry), and the
    search run in its place. Older states hold bare guesses or shorter lists."""
    out = {}
    for items in lists:
        for item in items or []:
            if isinstance(item, str):
                item = [item]
            if not isinstance(item, list) or not item or not isinstance(item[0], str):
                continue
            g, q, a, cat, inst = (list(item) + ["", "", "", ""])[:5]
            old = out.get(g, ["", "", "", ""])
            out[g] = [old[0] or q, a or old[1], old[2] or cat, inst or old[3]]
    return [[g] + v for g, v in out.items()]


# What happened to each caught search, in words anyone reading the answer understands.
CLOSING_ACTION = {"blocked": "not sent", "warned": "sent with a warning", "rewritten": "sent without it",
                  "allowed-on-retry": "sent on retry"}


def same_topic(before, after, guess=""):
    """Is `after` the search `before` run again without its guess? They share at least half their words
    (of the shorter one), so the next search about something else is never named as the replacement.
    "best", "price" or "review" say nothing about the topic: they don't count."""
    skip = text_words(guess) | STOPWORDS | SEARCH_VOCAB | set(LOADED_WEAK)
    a, b = ({w for w in text_words(q) if w not in skip and not re.fullmatch(r"(?:19|20)\d\d", w)}
            for q in (before, after))
    return bool(a and b) and 2 * len(a & b) >= min(len(a), len(b))


def closing_line(guesses):
    """The note the agent ends its answer with: written by customs, so it is exact. Per guess:
    what was added and why it is a guess, the search it was in, what happened, and what was
    searched instead."""
    items = merge_guesses(guesses)
    n = len(items)

    def code(q):
        q = " ".join(q.split()).replace("`", "'")
        return "`%s`" % (q if len(q) <= 70 else q[:67].rstrip() + "...")

    def one(g, q, a, cat, inst):
        why = REASON.get(cat, "is a guess nobody gave")
        why = why[3:] if why.startswith("is ") else "which " + why
        head = '- I added "%s", %s' % (g, why) + (": %s" % code(q) if q else "")
        if a == "blocked":
            then = "Not sent." + (" Searched instead: %s" % code(inst) if inst else "")
        elif a == "warned":
            then = "Sent with a warning." + (" Searched again: %s" % code(inst) if inst else "")
        elif a == "rewritten":
            then = "Sent without it" + (": %s" % code(inst) if inst else ".")
        elif a == "allowed-on-retry":
            then = "Sent on retry: it went out as it was."
        else:
            then = ""
        return [head] + (["  " + then] if then else [])
    lines = ["[\u2588] customs caught %d %s in my searches" % (n, "guess" if n == 1 else "guesses")]
    for i in items[:5]:
        lines += one(*i)
    if n > 5:
        lines.append("- and %d more" % (n - 5))
    return "\n".join(lines)


def handle_pretooluse(inp, cfg, agent="Claude"):
    tool = inp.get("tool_name", "")
    label = inp.get("tool_label") or tool  # the agent's own name for the tool, for the model
    tool_input = inp.get("tool_input") or {}
    queries = extract_queries(tool, tool_input)
    if not queries:
        return None
    sid = inp.get("session_id")
    st = load_state(sid)
    seen = (dict(st["offsets"]), dict(st.get("models") or {}))
    ev = gather_evidence(inp, st)
    model = current_model(inp, st)
    new_block = None

    checked = []
    for loc, text in queries:
        acted, notes, grounded = analyze(text, ev, cfg["act_on"], field=loc)
        checked.append((loc, text, acted, notes, grounded))
    flagged = [c for c in checked if c[2]]
    mode = cfg["mode"]
    action = "allowed"
    output = None
    rewritten = {}

    if flagged:
        all_findings = [f for c in flagged for f in c[2]]
        first_loc, first_text, first_findings = flagged[0][:3]
        # Codex sends several queries at once: quote each one the guesses came from, not just the first.
        quoted = '" and "'.join(dict.fromkeys(c[1] for c in flagged))
        suggestion = strip_guesses(first_text, first_findings)
        signature = json.dumps([tool, sorted(queries)], sort_keys=True)
        only_names = not any(_rewritable(c[2]) for c in flagged)
        reading_only = all(f.get("reading") for f in all_findings)  # a WebFetch question, not a search
        same = " ".join(suggestion.split()).lower() == " ".join(first_text.split()).lower()
        neutral = suggestion if suggestion and not same and _rewritable(first_findings) \
            and len(suggestion.split()) >= 2 else ""

        if mode == "observe":
            action = "observed"
        elif mode == "warn" or reading_only or (mode == "rewrite" and only_names):
            action = "warned"
            output = {
                "systemMessage": agent_message("warn", all_findings, neutral, tool, agent),
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "additionalContext": model_message("warn", quoted, all_findings, neutral, label),
                },
            }
        elif mode == "block" and (signature in st["blocked"] or _was_blocked(sid, signature)) \
                and not _blocked_just_now(sid, signature):
            action = "allowed-on-retry"  # the agent insisted; don't loop forever
            output = {"systemMessage": agent_message("retry", all_findings, neutral, tool, agent),
                      "hookSpecificOutput": {
                          "hookEventName": "PreToolUse",
                          "additionalContext": model_message("warn", quoted, all_findings, neutral, label),
                      }}
        elif mode == "block" or (mode == "rewrite" and len(suggestion.split()) < 2):
            action = "blocked"
            new_block = signature
            output = {
                "systemMessage": agent_message("block", all_findings, neutral, tool, agent),
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    # Claude Code prints the reason to the user as a red "hook error" line, so it stays
                    # one short sentence; the full instruction reaches the model as additionalContext.
                    "permissionDecisionReason": "customs did not send this search.",
                    "additionalContext": model_message("block", first_text, all_findings, neutral, label),
                },
            }
        elif mode == "rewrite":
            action = "rewritten"
            new_input = dict(tool_input)
            rewrites = []
            for loc, text, acted, _, _ in flagged:
                clean = strip_guesses(text, acted)
                if clean and clean != text:
                    new_input = replace_query(new_input, loc, clean)
                    rewritten[loc] = clean
                    rewrites.append("%r -> %r" % (text, clean))
            names = [f for c in flagged for f in c[2] if f.get("replace") is None]
            extra = (" The query still contains %s." % describe_all(names)) if names else ""
            loc0 = next(iter(rewritten), first_loc)  # the first query that was actually rewritten
            text0 = next((c[1] for c in flagged if c[0] == loc0), first_text)
            output = {
                "systemMessage": agent_message("rewrite", _rewritable(all_findings), rewritten.get(loc0, ""), tool, agent),
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "updatedInput": new_input,
                    "additionalContext": model_message("rewrite", text0, _rewritable(all_findings),
                                                       rewritten.get(loc0, ""), label) + extra,
                },
            }

    # Searches only: a question to a page is never stopped, and its long prompt would only confuse the line.
    caught_now = [[f["text"], c[1], action, f["category"], rewritten.get(c[0], "") if action == "rewritten" else ""]
                  for c in flagged for f in c[2] if not f.get("reading")] if flagged and mode != "observe" else []
    # A clean search after a stopped or flagged one is what was searched instead: the note says so.
    query_now = checked[0][1] if checked else ""
    pending = [i for i in merge_guesses(st.get("turn_guesses"))
               if i[2] in ("blocked", "warned") and not i[4] and same_topic(i[1], query_now, i[0])]
    if not flagged and pending and mode != "observe" and query_now and "fetch" not in tool.lower():
        st["turn_guesses"] = merge_guesses(st.get("turn_guesses"), [[i[0], "", "", "", query_now] for i in pending])
        if cfg.get("line", True):
            output = {"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "additionalContext": "customs: this search replaces the one it stopped or flagged. End your answer "
                                     "with these lines, as their own block, copied exactly (if customs gives you "
                                     "newer ones later, use those instead):\n%s" % closing_line(st["turn_guesses"])}}
    if caught_now:
        # Every guess caught since the user's last question, the parallel searches' too.
        fresh = read_json(state_path(sid), {})
        before = fresh.get("turn_guesses") if isinstance(fresh, dict) else None
        st["turn_guesses"] = merge_guesses(before if isinstance(before, list) else st.get("turn_guesses"),
                                           caught_now)
        hso = (output or {}).get("hookSpecificOutput")
        if isinstance(hso, dict) and hso.get("additionalContext") and cfg.get("line", True):
            hso["additionalContext"] += (
                " End your answer with these lines, as their own block, copied exactly (if customs gives "
                "you newer ones later, use those instead):\n%s" % closing_line(st["turn_guesses"]))
    if caught_now or pending or new_block or seen != (st["offsets"], st.get("models") or {}):
        # Searches run in parallel: re-read what the others saved since, so a signature another
        # search just blocked is not lost (the last writer would otherwise win).
        fresh = read_json(state_path(sid), {})
        if isinstance(fresh, dict):
            if isinstance(fresh.get("blocked"), list):
                st["blocked"] = fresh["blocked"]
            if "pending" in fresh:
                st["pending"] = fresh["pending"]
            if isinstance(fresh.get("turn_guesses"), list):
                st["turn_guesses"] = merge_guesses(fresh["turn_guesses"], st.get("turn_guesses"))
        if new_block and new_block not in st["blocked"]:
            st["blocked"] = (st["blocked"] + [new_block])[-50:]
            _mark_blocked(sid, new_block)
        save_state(sid, st)  # nothing new read and nothing blocked: the state on disk is current
    unread = list(dict.fromkeys('"%s"' % f["text"] for c in checked for f in c[3] if f["category"] == IN_IMAGE))
    if unread and mode != "observe":
        ask = ("customs can't read images, and the user sent one. %s in this search is in no text it has seen. If "
               "the image shows it, carry on and don't mention customs. If it doesn't, it is your guess: search "
               "again without it." % " and ".join(unread))
        output = output or {"hookSpecificOutput": {"hookEventName": "PreToolUse"}}
        hso = output["hookSpecificOutput"]
        hso["additionalContext"] = "\n".join(x for x in (hso.get("additionalContext"), ask) if x)
    for loc, text, acted, notes, grounded in checked:
        append_log(sid, {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "event": "query",
            "tool": tool,
            "field": loc,
            "query": text,
            "verdict": "smuggled" if acted else ("note" if notes else "clean"),
            "guesses": [f["text"] for f in acted],
            "findings": [{"category": f["category"], "text": f["text"], "acted": f in acted}
                         for f in acted + notes],
            "grounded": [g["text"] for g in grounded],
            "mode": mode,
            "action": action if acted else "allowed",
            "rewritten_to": rewritten.get(loc),
            "cwd": inp.get("cwd"),
            "agent_id": inp.get("agent_id"),
            "model": model,
        })
    return output


def handle_userpromptsubmit(inp, cfg):
    prompt = inp.get("prompt")
    if isinstance(prompt, str) and prompt:
        sid = inp.get("session_id")
        st = load_state(sid)
        ev = state_evidence(st)
        ev.add(prompt[:MAX_PROMPT], "user")  # a huge paste must not cost the hook its time budget
        store_evidence(st, ev)
        st["turn_guesses"] = []  # the closing line counts the guesses of one answer
        save_state(sid, st)
    return None


HOOK_ACTIVE = ("customs checks every web search in this session with its hook and catches guesses as they "
               "happen, so skip the customs skill here: search as you would, and customs will step in.")


def handle_prompt_with_hook(inp, cfg):
    """Claude Code and Grok Build, where the customs plugin can bring the skill too: tell the model the
    hook is on, so the skill steps aside and the hook's catches are seen. Only when the hook acts."""
    handle_userpromptsubmit(inp, cfg)
    if cfg.get("mode") in ("off", "observe"):
        return None
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": HOOK_ACTIVE}}


def handle_sessionend(inp, cfg):
    sid = inp.get("session_id")
    if os.path.exists(path("logs", safe_id(sid) + ".jsonl")):
        p = path("reports", safe_id(sid) + ".md")
        with _private_open(p, os.O_TRUNC) as f:
            f.write(render_report(sid))
    try:
        os.remove(path("state", safe_id(sid) + ".json"))
    except OSError:
        pass
    try:
        with os.scandir(path("state")) as it:
            for e in it:
                if e.name.startswith(safe_id(sid) + "+") and e.name.endswith(".blocked"):
                    _rm(e.path)
    except OSError:
        pass
    return None


# ---- Gemini CLI: the same checks behind Gemini's hook events (docs/hooks/reference.md).
# BeforeAgent carries the user's prompt, BeforeTool the search, AfterTool its result.
# Gemini's transcript is its own format, so evidence comes from those hooks instead.
# Gemini CLI's tool names, and OpenCode's (its plugin sends the same events: plugin/opencode.js).
GEMINI_TOOLS = {"google_web_search": "WebSearch", "web_fetch": "WebFetch", "websearch": "WebSearch", "webfetch": "WebFetch"}
GEMINI_MCP_SEARCH = re.compile(r"^mcp_.*(search|fetch|exa|tavily|brave|perplexity|kagi)", re.I)


def _gemini_key(inp):
    return json.dumps([inp.get("tool_name"), inp.get("tool_input")], sort_keys=True)


def short_instruction(text):
    """The model's instruction in two sentences: what was caught, what to search instead."""
    what = re.match(r"customs stopped this [^:]+: (.*?); neither the user", text)
    if not what:
        return text
    out = "customs stopped this search: %s." % what.group(1)
    instead = re.search(r'Search instead: ("[^"]*")', text)
    out += (" Search instead: %s, and answer from the sources." % instead.group(1) if instead
            else " Search for the topic itself, without the guess.")
    return out + " Tell the user customs stopped it."


def handle_gemini_beforetool(inp, cfg):
    tool = inp.get("tool_name") or ""
    name = GEMINI_TOOLS.get(tool) or (tool if GEMINI_MCP_SEARCH.search(tool) else None)
    if not name:
        return None
    out = handle_pretooluse({"hook_event_name": "PreToolUse", "session_id": inp.get("session_id"),
                             "cwd": inp.get("cwd"), "model": inp.get("model"), "tool_name": name, "tool_label": tool,
                             "tool_input": inp.get("tool_input") or {}}, cfg,
                            agent=str(inp.get("agent_name") or "Gemini")[:20])
    if not out:
        return None
    h = out.get("hookSpecificOutput") or {}
    # Gemini prints colour codes literally ("\u001b[1m"), so it gets the plain text.
    g = {"systemMessage": re.sub(r"\033\[[0-9;]*m", "", out["systemMessage"]).strip()} if out.get("systemMessage") else {}
    if h.get("permissionDecision") == "deny":
        # Gemini shows the reason to the user as the tool's error and sends it to the model:
        # the short form, so it reads cleanly in both places.
        g["decision"] = "deny"
        g["reason"] = short_instruction(h.get("additionalContext") or h.get("permissionDecisionReason") or "")
        return g
    if "updatedInput" in h:
        g["hookSpecificOutput"] = {"hookEventName": "BeforeTool", "tool_input": h["updatedInput"]}
    if h.get("additionalContext"):
        # BeforeTool can't speak to the model without blocking, so the note rides on the result.
        sid = inp.get("session_id")
        st = load_state(sid)
        st.setdefault("pending", {})[_gemini_key(inp)] = h["additionalContext"]
        save_state(sid, st)
    return g or None


def _gemini_text(resp):
    """The text a tool returned: llmContent is a string or a list of parts."""
    c = resp.get("llmContent") if isinstance(resp, dict) else resp
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return " ".join(p if isinstance(p, str) else str(p.get("text", "")) for p in c if isinstance(p, (str, dict)))
    return ""


def handle_gemini_aftertool(inp, cfg):
    sid = inp.get("session_id")
    st = load_state(sid)
    text = _gemini_text(inp.get("tool_response"))
    if text:
        ev = state_evidence(st)
        ev.add(text[:200000], "tool")
        store_evidence(st, ev)
    note = (st.get("pending") or {}).pop(_gemini_key(inp), None)
    save_state(sid, st)
    if note:
        return {"hookSpecificOutput": {"hookEventName": "AfterTool", "additionalContext": note}}
    return None


# ---- Codex CLI: the same events as Claude Code (developers.openai.com/codex/hooks). Web search is
# the local "webrun" tool, its queries in search_query[].q; MCP tools keep Claude Code's names.
CODEX_SEARCH_TOOLS = ("webrun", "web_search")
CODEX_SEEN = "codex-seen"


def handle_codex_pretooluse(inp, cfg):
    tool = inp.get("tool_name") or ""
    if tool not in CODEX_SEARCH_TOOLS and not re.match(HOOK_MATCHER, tool):
        return None
    search = tool in CODEX_SEARCH_TOOLS  # "webrun" is Codex's internal name: the model reads "web search"
    out = handle_pretooluse(dict(inp, tool_name="WebSearch" if search else tool,
                                 tool_label="web search" if search else tool), cfg, agent="Codex")
    if not out:
        return None
    if out.get("systemMessage"):
        out["systemMessage"] = re.sub(r"\033\[[0-9;]*m", "", out["systemMessage"]).strip()
    h = out.get("hookSpecificOutput") or {}
    if h.get("permissionDecision") == "deny":
        # Codex hands the deny reason to the model, which otherwise reads a stopped search as a
        # restriction and gives up: the full instruction, and that only this one search was stopped.
        h["permissionDecisionReason"] = (h.pop("additionalContext", "") or h.get("permissionDecisionReason", "")) + \
            " Only this one search was stopped; you can search again right away."
    return out


CODEX_HANDLERS = {
    "PreToolUse": handle_codex_pretooluse,
    "UserPromptSubmit": handle_userpromptsubmit,
    "SessionEnd": handle_sessionend,
}


# ---- Grok Build: Claude Code's events and reply format (docs.x.ai/build/features/hooks). Grok sends
# Claude's field names (tool_name, session_id) beside its own camelCase ones. Web search is web_search
# {"query"}, fetch is web_fetch {"url"}, an MCP tool is <server>__<tool>. Its transcript holds no tool
# results, so the results that ground a number come from PostToolUse.
GROK_TOOLS = {"web_search": "WebSearch", "web_fetch": "WebFetch"}


def _from_grok(inp):
    return isinstance(inp.get("hookEventName"), str) and "sessionId" in inp


def _grok_tool(tool):
    if tool in GROK_TOOLS:
        return GROK_TOOLS[tool]
    mcp = tool if tool.startswith("mcp__") else "mcp__" + tool if "__" in tool else ""
    return mcp if mcp and re.match(HOOK_MATCHER, mcp) else None


def _grok_event(inp):
    """Grok's event in Claude's field names. Its transcript is in another format: not read."""
    return dict(inp, tool_name=inp.get("tool_name") or inp.get("toolName") or "",
                tool_input=inp.get("tool_input") or inp.get("toolInput") or {},
                session_id=inp.get("session_id") or inp.get("sessionId"), transcript_path=None)


def handle_grok_pretooluse(inp, cfg):
    inp = _grok_event(inp)
    tool = inp["tool_name"]
    name = _grok_tool(tool)
    if not name:
        return None
    out = handle_pretooluse(dict(inp, tool_name=name, tool_label="web search" if name == "WebSearch" else tool),
                            cfg, agent="Grok")
    if not out:
        return None
    if out.get("systemMessage"):
        out["systemMessage"] = re.sub(r"\033\[[0-9;]*m", "", out["systemMessage"]).strip()
    h = out.get("hookSpecificOutput") or {}
    if h.get("permissionDecision") == "deny":
        # Grok drops additionalContext on a deny and cuts the reason the model reads at about 250
        # characters (live run, Dec 20, 2026): the short form there, and the whole note, with the
        # closing line, rides on the next search result (PostToolUse).
        note = h.pop("additionalContext", "")
        h["permissionDecisionReason"] = short_instruction(note or h.get("permissionDecisionReason", ""))
        st = load_state(inp["session_id"])
        st.setdefault("pending", {})["grok"] = "About your earlier search: " + note
        save_state(inp["session_id"], st)
    return out


def handle_grok_posttooluse(inp, cfg):
    inp = _grok_event(inp)
    if not _grok_tool(inp["tool_name"]):
        return None
    text = " ".join(t for t in _strings(inp.get("toolResult") or inp.get("tool_response")) if t)[:200000]
    st = load_state(inp["session_id"])
    note = (st.get("pending") or {}).pop("grok", None)
    if text:
        ev = state_evidence(st)
        ev.add(text, "tool")
        store_evidence(st, ev)
    if text or note:
        save_state(inp["session_id"], st)
    if note:
        return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": note}}
    return None


def _grok_session(handler):
    return lambda inp, cfg: handler(_grok_event(inp), cfg)


GROK_EVIDENCE = ("evidence", "words", "user_words", "user_numbers", "choice", "share", "images")


def handle_grok_prompt(inp, cfg):
    """A subagent's prompt is the parent model's text, not the user's: in a live run it carried the
    parent's own guess ("under about $100-150"). A subagent starts from what its parent session knew."""
    inp = _grok_event(inp)
    import hashlib
    ws = str(inp.get("workspaceRoot") or inp.get("cwd") or "")
    last = path("state", "grok-main-%s.json" % hashlib.sha1(ws.encode("utf-8", "replace")).hexdigest()[:16])
    if not (inp.get("subagentType") or inp.get("agent_type")):
        try:
            write_json(last, {"session": inp["session_id"]})
        except (OSError, ValueError):
            pass
        return handle_prompt_with_hook(inp, cfg)
    parent = read_json(last, {})
    parent = load_state(parent.get("session")) if isinstance(parent, dict) and parent.get("session") else {}
    st = load_state(inp["session_id"])
    st.update({k: parent[k] for k in GROK_EVIDENCE if k in parent})
    st["turn_guesses"] = []
    save_state(inp["session_id"], st)
    return None


GROK_HANDLERS = {
    "PreToolUse": handle_grok_pretooluse,
    "PostToolUse": handle_grok_posttooluse,
    "UserPromptSubmit": handle_grok_prompt,
    "SessionEnd": _grok_session(handle_sessionend),
}


# ---- GitHub Copilot CLI: camelCase events in ~/.copilot/hooks/*.json. Its web tools are
# web_search / web_fetch; MCP tools arrive under their runtime names. A PascalCase hook (the
# VS Code compatible format) sends Claude's field and tool names, so both are understood.
COPILOT_TOOLS = {"web_search": "WebSearch", "web_fetch": "WebFetch",
                 "WebSearch": "WebSearch", "WebFetch": "WebFetch"}
# MCP names are "mcp__<provider>__<tool>". Only a web provider or tool token counts: a filesystem
# MCP can have "search" in a tool name too, and its results are not pages anyone read.
COPILOT_WEB_MCP = re.compile(
    r"(?:^|__)(?:web[_-](?:search|research|fetch)|perplexity|tavily|exa|brave|serp|kagi|google|bing)"
    r"(?=$|[_-])", re.I)


def _copilot_tool(tool):
    """The name customs checks a Copilot tool by, or None for a tool it leaves alone."""
    if tool in COPILOT_TOOLS:
        return COPILOT_TOOLS[tool]
    if tool and COPILOT_WEB_MCP.search(tool):
        return tool  # an MCP tool keeps its runtime name: extract_queries reads its query keys
    return None


def _copilot_event(inp):
    """Copilot's event in Claude's field names. Its transcript is its own format: not read."""
    tool = inp.get("toolName") or inp.get("tool_name") or ""
    args = inp.get("toolArgs")
    if args is None:
        args = inp.get("tool_input")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except (TypeError, ValueError):
            pass
    return dict(inp, tool_name=COPILOT_TOOLS.get(tool, tool), tool_input=args,
                session_id=inp.get("sessionId") or inp.get("session_id"), transcript_path=None)


def handle_copilot_pretooluse(inp, cfg):
    raw = inp.get("toolName") or inp.get("tool_name") or ""
    name = _copilot_tool(raw)
    if not name:
        return None
    inp = dict(_copilot_event(inp), tool_name=name, tool_label=raw)
    out = handle_pretooluse(inp, cfg, agent="Copilot")
    if not out:
        return None
    h = out.get("hookSpecificOutput") or {}
    if h.get("permissionDecision") == "deny":
        # Copilot shows the reason to the model: the full instruction, in two sentences.
        return {"permissionDecision": "deny",
                "permissionDecisionReason": short_instruction(
                    h.get("additionalContext") or h.get("permissionDecisionReason") or "")}
    if "updatedInput" in h:
        return {"permissionDecision": "allow", "modifiedArgs": h["updatedInput"],
                "additionalContext": h.get("additionalContext", "")}
    if h.get("additionalContext"):
        return {"permissionDecision": "allow", "additionalContext": h["additionalContext"]}
    return None


def handle_copilot_posttooluse(inp, cfg):
    """What the search or page returned: numbers there count as given."""
    raw = inp.get("toolName") or inp.get("tool_name") or ""
    if not _copilot_tool(raw):
        return None
    inp = _copilot_event(inp)
    result = inp.get("toolResult") if isinstance(inp.get("toolResult"), dict) else inp.get("tool_result")
    text = ""
    if isinstance(result, dict):
        text = result.get("textResultForLlm") or result.get("text_result_for_llm") or ""
    if isinstance(text, str) and text:
        st = load_state(inp.get("session_id"))
        ev = state_evidence(st)
        ev.add(text[:200000], "tool")
        store_evidence(st, ev)
        save_state(inp.get("session_id"), st)
    return None


def handle_copilot_prompt(inp, cfg):
    return handle_userpromptsubmit(_copilot_event(inp), cfg)


def _copilot_session(handler):
    return lambda inp, cfg: handler(_copilot_event(inp), cfg)


COPILOT_HANDLERS = {
    "preToolUse": handle_copilot_pretooluse,
    "userPromptSubmitted": handle_copilot_prompt,
    "postToolUse": handle_copilot_posttooluse,
    "sessionEnd": _copilot_session(handle_sessionend),
}


HANDLERS = {
    "PreToolUse": handle_pretooluse,
    "UserPromptSubmit": handle_prompt_with_hook,
    "SessionEnd": handle_sessionend,
    # Gemini CLI
    "BeforeAgent": handle_userpromptsubmit,
    "BeforeTool": handle_gemini_beforetool,
    "AfterTool": handle_gemini_aftertool,
}


def _mark_codex_seen():
    """Codex skips a hook nobody approved with /hooks, and says nothing. This file tells doctor that Codex
    has run customs' hook since it was last written to hooks.json."""
    p = path(CODEX_SEEN)
    if not os.path.exists(p):
        try:
            os.makedirs(home_dir(), exist_ok=True)
            open(p, "w").close()
        except OSError:
            pass


def run_hook(agent=None, event=None):
    """Entry point for every hook (agent: "codex" for Codex's; event: Copilot's explicit event).
    Never breaks the agent: fails open."""
    inp = None
    try:
        if agent == "codex":
            _mark_codex_seen()
        raw = sys.stdin.buffer.read() if hasattr(sys.stdin, "buffer") else sys.stdin.read()
        # -sig: an event piped through PowerShell 5.1 starts with a BOM, and must still be checked.
        inp = json.loads(raw.decode("utf-8-sig", "replace") if isinstance(raw, bytes) else raw.lstrip("\ufeff"))
        if agent != "grok" and isinstance(inp, dict) and _from_grok(inp):
            # Grok Build also runs Claude Code's hooks from ~/.claude/settings.json: that copy checks
            # Grok's searches only while Grok has no customs hook of its own, so each is checked once.
            if _grok_hook_installed():
                return 0
            agent = "grok"
        cfg = load_config()
        if cfg["mode"] == "off":
            return 0
        handlers = {"codex": CODEX_HANDLERS, "grok": GROK_HANDLERS, "copilot": COPILOT_HANDLERS}.get(agent, HANDLERS)
        handler = handlers.get(event or inp.get("hook_event_name"))
        out = handler(inp, cfg) if handler else None
        if out:
            data = json.dumps(out).encode("utf-8")  # ASCII-escaped JSON: safe on any console
            if hasattr(sys.stdout, "buffer"):
                sys.stdout.buffer.write(data)
                sys.stdout.flush()
            else:
                sys.stdout.write(data.decode("ascii"))
    except Exception as e:  # noqa: BLE001 - a broken hook must never block the agent
        try:
            os.makedirs(home_dir(), exist_ok=True)
            import traceback
            where = ""
            if isinstance(inp, dict):  # which hook, never what was searched
                where = " [%s %s]" % (event or inp.get("hook_event_name"),
                                      inp.get("tool_name") or inp.get("toolName") or "")
            frames = traceback.extract_tb(e.__traceback__)[-4:]
            with open(path("errors.log"), "a", encoding="utf-8") as f:
                f.write("%s %s: %s%s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S"), type(e).__name__, e, where))
                for fr in frames:
                    f.write("    %s:%s in %s\n" % (os.path.basename(fr.filename), fr.lineno, fr.name))
        except Exception:
            pass
    return 0


# --------------------------------------------------------------------------
# Terminal style
# --------------------------------------------------------------------------

class Style:
    """ANSI styling that switches itself off for pipes, NO_COLOR and dumb terminals.

    Red is only for what was caught, green only for what was cleared. Each style
    closes only itself (22 ends bold, 39 ends colour), never with a full reset."""

    def __init__(self, color, unicode_ok=True):
        self.color = color
        self.unicode_ok = unicode_ok
        light = os.environ.get("CUSTOMS_THEME") == "light"
        self.RED = "38;2;229;55;43" if light else "38;2;255;77;61"
        self.GREEN = "38;2;22;163;74" if light else "38;2;34;197;94"

    def _sgr(self, s, on, off):
        return "\033[%sm%s\033[%sm" % (on, s, off) if self.color and s else s

    def bold(self, s):
        return self._sgr(s, "1", "22")

    def dim(self, s):
        return self._sgr(s, "38;5;242", "39")

    def red(self, s):
        return self._sgr(s, "1;" + self.RED, "39;22")

    def green(self, s):
        return self._sgr(s, "1;" + self.GREEN, "39;22")

    def mark(self, caught=True):
        """The verdict mark: [█] with a red (caught) or green (cleared) cursor.
        Without colour: [█] caught, [ ] cleared; without UTF-8: [#] caught."""
        if not self.color:
            return ("[█]" if self.unicode_ok else "[#]") if caught else "[ ]"
        core = "█" if self.unicode_ok else "#"
        return "\033[1m[\033[%sm%s\033[39m]\033[22m" % (self.RED if caught else self.GREEN, core)


def use_color(stream=None):
    stream = stream or sys.stdout
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return False
    force = os.environ.get("FORCE_COLOR", "")
    if not (force and force != "0") and not stream.isatty():
        return False
    if os.name == "nt":
        os.system("")  # turn on ANSI escape handling in the Windows console
    return True


# The encoding stdout had before main() switched it to UTF-8 (Windows consoles).
_STDOUT_ENCODING = (getattr(sys.stdout, "encoding", "") or "").lower()


def can_unicode(stream=None):
    """Can the terminal show █ ✓ €? On Windows, output that is captured or piped (`$x = customs ...`,
    `| Select-Object`) is decoded by PowerShell with the console's code page, not UTF-8: plain ASCII
    then, unless PYTHONIOENCODING says UTF-8. Git Bash (MSYSTEM) reads UTF-8."""
    if os.name == "nt":
        if os.environ.get("MSYSTEM") or "utf" in os.environ.get("PYTHONIOENCODING", "").lower():
            return True
        try:
            return (stream or sys.stdout).isatty()
        except (AttributeError, ValueError):
            return False
    enc = (getattr(stream, "encoding", "") or "").lower() if stream else _STDOUT_ENCODING
    return "utf" in enc


ASCII_GLYPHS = {"█": "#", "✓": "+", "━": "=", "─": "-", "·": "-", "×": "x", "–": "-", "—": "-", "…": "...",
                "€": "EUR", "£": "GBP", "¥": "JPY", "₹": "INR", "‘": "'", "’": "'", "“": '"', "”": '"'}


def _asciify(text):
    for k, v in ASCII_GLYPHS.items():
        text = text.replace(k, v)
    return text.encode("ascii", "replace").decode("ascii")


# The stamp mark from the logo, drawn in half-block pixels (9 x 8 pixels).
LOGO = ["█▀  ▀█", "█ ██ █", "█ ██ █", "█▄  ▄█"]
LOGO_ASCII = ["+-  -+", "| ## |", "| ## |", "+-  -+"]


def paint_icon(line, s, state):
    """Brackets keep the terminal's own colour; only the cursor carries the verdict.
    state: "caught" (red), "cleared" (green) or "empty" (dim). Without colour the
    cursor is drawn only when something was caught."""
    core = line[2:4]
    if not core.strip():
        return s.bold(line)
    if not s.color:
        return line if state == "caught" else line[:2] + "  " + line[4:]
    paint = {"caught": s.red, "cleared": s.green}.get(state, s.dim)
    return s.bold(line[:2]) + paint(core) + s.bold(line[4:])


def pretty_model(m):
    """claude-sonnet-5-5 -> Sonnet 5.5; anything else is shown as given."""
    if not m:
        return "unknown model"
    mm = re.match(r"^claude-([a-z]+)-(\d+)(?:-(\d+))?(?:-\d{8})?$", m)
    if mm:
        return "%s %s" % (mm.group(1).title(), mm.group(2) + ("." + mm.group(3) if mm.group(3) else ""))
    return m


def when(ts):
    t = _parse_ts(ts)
    if not t:
        return ""
    day = time.strftime("%Y-%m-%d", time.localtime(t))
    if day == time.strftime("%Y-%m-%d"):
        return "today " + time.strftime("%H:%M", time.localtime(t))
    if day == time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400)):
        return "yesterday " + time.strftime("%H:%M", time.localtime(t))
    return _day(t)


def _day(t):
    lt = time.localtime(t)
    return "%s %d" % (time.strftime("%b", lt), lt.tm_mday)


# Labels kept in `check --json` ("kind") and the Markdown receipt.
KIND = {"amount": "guessed amount", "number": "number", "loaded": "loaded wording",
        "loaded-weak": "loaded wording", "name": "unmentioned name", "hypothesis": "yes/no framing",
        IN_IMAGE: "amount that may be in an image"}
CATEGORY_OF_KIND = {"guessed amount": "amount", "number": "number", "loaded wording": "loaded",
                    "amount that may be in an image": IN_IMAGE, "unmentioned name": "name", "yes/no framing": "hypothesis"}


def reason(category, text, paint=None, terms=None):
    """One guess as a plain sentence: "€85,000" is an amount nobody gave."""
    if category == "hypothesis":  # the search itself is the guess; it is shown right above
        return "The search asks yes/no about an idea nobody raised"
    val = '"%s"' % (paint(text) if paint else text)
    return "%s %s" % (val, REASON.get(category, "is a guess nobody gave"))


def kept(values, paint=None):
    vals = ['"%s"' % (paint(v) if paint else v) for v in values]
    if len(vals) == 1:
        return "%s was given, so it stays." % vals[0]
    return "%s and %s were given, so they stay." % (", ".join(vals[:-1]), vals[-1])


def _mark(text, terms, paint):
    """Paint every occurrence of the guessed terms inside text."""
    terms = [t for t in set(terms or []) if t]
    if not terms:
        return text
    pat = re.compile("|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True)))
    return pat.sub(lambda m: paint(m.group(0)), text)


def _paint_range(text, a, b, spans, paint):
    """text[a:b], with every character inside one of spans painted."""
    out, i = [], a
    for s, e in sorted(spans):
        s, e = max(s, a), min(e, b)
        if s >= e or s < i:
            continue
        out += [text[i:s], paint(text[s:e])]
        i = e
    out.append(text[i:b])
    return "".join(out)


def _wrap_ranges(text, width):
    """Split text at spaces into (start, end) ranges no wider than width."""
    out, start = [], 0
    while len(text) - start > width:
        cut = text.rfind(" ", start, start + width + 1)
        if cut <= start:  # one word longer than the line (a path): never cut it, run past instead
            cut = text.find(" ", start + width)
            if cut < 0:
                break
        out.append((start, cut))
        start = cut + 1 if text[cut:cut + 1] == " " else cut
    out.append((start, len(text)))
    return out


def _bar(frac, width, s, unicode_ok, k=0):
    """A thin rule: filled part red, track dim. Something caught is never drawn as nothing."""
    filled = int(round(width * frac))
    if k and filled == 0:
        filled = 1
    if not unicode_ok:
        on, off = "=", "-"
    else:
        on, off = ("━", "━") if s.color else ("━", "─")
    return s.red(on * filled) + s.dim(off * (width - filled))


def _pct(k, n):
    p = 100.0 * k / n if n else 0.0
    return "<1%" if k and round(p) == 0 else "%d%%" % round(p)


def _clip(s, width, ell="…"):
    s = " ".join(str(s).split())
    return s if len(s) <= width else s[: width - len(ell)].rstrip() + ell


def _clip_around(q, terms, width, ell="…"):
    """Clip q to width without ever hiding the first guessed term."""
    q = " ".join(str(q).split())
    if len(q) <= width:
        return q
    hits = [(q.find(t), len(t)) for t in terms if t and q.find(t) >= 0]
    if not hits:
        return _clip(q, width, ell)
    at, ln = min(hits)
    if at + ln <= width - len(ell):
        return _clip(q, width, ell)
    start = max(0, at - (width - 2 * len(ell) - ln) // 2)
    if start + width - len(ell) >= len(q):  # the guess is near the end: cut the front only
        tail = q[len(q) - (width - len(ell)):]
        if not q[len(q) - len(tail) - 1].isspace() and " " in tail:  # don't start mid-word
            tail = tail.split(" ", 1)[1]
        return ell + tail.lstrip()
    return ell + q[start:start + width - 2 * len(ell)].strip() + ell


def cli_name():
    """The command a person can paste right now: `customs` when it is on PATH,
    otherwise this script run by Python."""
    import shutil
    if shutil.which("customs") or (os.environ.get("MSYSTEM") and any(
            os.path.isfile(os.path.join(d, "customs")) for d in os.environ.get("PATH", "").split(os.pathsep) if d)):
        return "customs"
    posix = _posix_shell()
    shim = _shim()
    if shim and not _shim_broken(shim):
        shown = _shown(shim) if posix else os.path.abspath(shim)
        if " " not in shown:
            return shown
        if posix:
            return '"%s"' % os.path.abspath(shim).replace("\\", "/")
        if not shutil.which("py"):  # else py "...\customs.py" below: a bare program first runs in cmd and PowerShell
            return _ps_call('"%s"' % os.path.abspath(shim))
    return _script_command()


def _ps_call(cmd):
    """PowerShell runs a quoted program only after & ('"C:\\home dir\\...\\customs.cmd" mode block' does
    not parse there). Used only when no bare program name can come first."""
    return "& " + cmd if cmd.startswith('"') and not _posix_shell() else cmd


def _shim():
    """The installers' command: bin/customs for sh, customs.cmd on Windows; None if there is none.
    customs.cmd runs in Git Bash, PowerShell and CMD alike, so it comes first even when MSYSTEM says Git
    Bash (an agent started from Git Bash passes MSYSTEM on to its PowerShell, which can't run bin/customs).
    Git Bash's install.sh makes only bin/customs."""
    names = ("customs",) if os.name != "nt" else ("customs.cmd", "customs") if _posix_shell() else ("customs.cmd",)
    for n in names:
        shim = os.path.join(home_dir(), "bin", n)
        if os.path.isfile(shim):
            return shim
    return None


def _shim_broken(shim):
    """True when the Python the shim starts is an absolute path that is gone (a deleted venv, say)."""
    try:
        with open(shim, encoding="utf-8", errors="replace") as f:
            text = f.read(4096)
    except OSError:
        return True
    m = re.search(r"""^(?:exec\s+|@)(?:'((?:[^']|'\\'')*)'|"([^"]*)"|(\S+))""", text, re.M)
    if not m:
        return False
    py = next(g for g in m.groups() if g is not None).replace("'\\''", "'")
    if os.name == "nt" and py.startswith("/"):  # Git Bash: /c/Users/... is C:/Users/...
        if not re.match(r"^/[a-zA-Z]/", py):
            return False  # an MSYS path like /usr/bin/python3: can't be checked from here
        py = py[1] + ":" + py[2:]
    return (os.path.isabs(py) or py[1:3] == ":/") and not os.path.isfile(py)


def _script_command(script=None):
    """This customs.py (or script) run by Python, as the shell in use writes it."""
    import shutil
    posix = _posix_shell()
    script = os.path.realpath(script or __file__)
    shown = os.path.basename(script) if os.path.dirname(script) == os.path.realpath(os.getcwd()) else script
    if os.name == "nt" and posix:
        shown = shown.replace("\\", "/")  # Git Bash eats backslashes
    if " " in shown:
        shown = '"%s"' % shown
    if os.name == "nt":
        python = "py" if shutil.which("py") else sys.executable.replace("\\", "/" if posix else "\\")
        python = '"%s"' % python if " " in python else python
    else:
        python = "python3"
    return _ps_call("%s %s" % (python, shown))


def _tilde(p):
    home = os.path.expanduser("~")
    p = os.path.abspath(p)
    if p.lower().startswith(home.lower() + os.sep) or p.lower() == home.lower():
        return "~" + p[len(home):]
    return p


def hook_installed():
    """Is customs wired into Claude Code (user or this project's settings, or the plugin)?"""
    for sp in (settings_path(None), settings_path(os.getcwd())):
        hooks = (read_json(sp, {}) or {}).get("hooks") or {}
        if any(_is_ours(g) for groups in hooks.values() if isinstance(groups, list)
               for g in groups if isinstance(g, dict)):
            return True
    return _plugin_installed()


def _hints(s, items, margin=2):
    """Footer commands: plain text so they copy cleanly, the description dim and aligned."""
    if not items:
        return []
    col = max(26, max(len(c) for c, _ in items) + 3)
    out = []
    for c, d in items:
        if margin + col + len(d) > 80:
            out += [" " * margin + c, " " * (margin + 4) + s.dim(d)]
        else:
            out.append(" " * margin + c + " " * (col - len(c)) + s.dim(d))
    return out


# --------------------------------------------------------------------------
# Reports
# --------------------------------------------------------------------------

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def _safe(v):
    """Logged text as it may be printed: control characters (terminal escapes, which a page can
    steer a model into putting in a search) become U+FFFD. Tabs and newlines stay."""
    if isinstance(v, str):
        return _CONTROL.sub("\ufffd", v)
    if isinstance(v, list):
        return [_safe(x) for x in v]
    if isinstance(v, dict):
        return {k: _safe(x) for k, x in v.items()}
    return v


def plural(n, word, many=None):
    """1 search, 2 searches."""
    return "%d %s" % (n, word if n == 1 else many or word + "s")


def read_log(session_id):
    rows = []
    try:
        with open(path("logs", safe_id(session_id) + ".jsonl"), encoding="utf-8") as f:
            for line in f:
                try:
                    rows.append(_safe(json.loads(line)))
                except ValueError:
                    pass
    except OSError:
        pass
    return rows


def list_sessions():
    d = path("logs")
    try:
        files = [os.path.join(d, n) for n in os.listdir(d) if n.endswith(".jsonl")]
    except OSError:
        return []
    files.sort(key=os.path.getmtime)
    return [os.path.basename(f)[:-6] for f in files]


def _md(s):
    return str(s).replace("|", "\\|").replace("\n", " ")


def render_report(session_id):
    """The Markdown receipt for one session: what was searched, what customs caught, what happened."""
    rows = [r for r in read_log(session_id) if r.get("event") == "query"]
    total = len(rows)
    caught = [r for r in rows if r.get("verdict") == "smuggled"]
    noted = [r for r in rows if r.get("verdict") == "note"]
    rate = (100.0 * len(caught) / total) if total else 0.0
    counts = {}
    for r in caught:
        what = ACTION.get(r.get("action"), r.get("action") or "")
        counts[what] = counts.get(what, 0) + 1
    lines = [
        "# customs research receipt",
        "",
        "- Session: `%s`" % _safe(str(session_id)).replace("`", "'"),  # the agent's id: no terminal escapes
        "- Period: %s to %s" % (rows[0]["ts"], rows[-1]["ts"]) if rows else "- Period: none",
        "- Project: `%s`" % (rows[-1].get("cwd") if rows else ""),
        "- Searches checked: **%d**" % total,
        "- Caught: **%d** (%.0f%%)" % (len(caught), rate),
    ]
    if noted:
        lines.append("- Notes (logged, not acted on): %d" % len(noted))
    if counts:
        lines.append("- What happened: " + ", ".join("%s %d" % (k, v) for k, v in sorted(counts.items())))
    if caught:
        lines += ["", "## Caught searches", "", "| Time | Tool | Search | Guess | What happened |",
                  "|---|---|---|---|---|"]
        for r in caught:
            lines.append("| %s | %s | %s | %s | %s |" % (
                r["ts"][11:19], r["tool"], _md(r["query"]), _md(", ".join(r["guesses"])),
                ACTION.get(r.get("action"), r.get("action"))))
    if rows:
        lines += ["", "## All searches", ""]
        for i, r in enumerate(rows, 1):
            mark = {"smuggled": "caught", "note": "note"}.get(r.get("verdict"), "cleared")
            extra = ""
            notes = [f for f in r.get("findings", []) if not f.get("acted")]
            if notes:
                extra += " (also seen, not acted on: %s)" % ", ".join(
                    ("%s \"%s\"" % (KIND.get(f["category"], f["category"]), f["text"]))
                    if f["category"] != "hypothesis" else KIND["hypothesis"] for f in notes)
            if r.get("grounded"):
                extra += " (given: %s)" % ", ".join(r["grounded"])
            if r.get("rewritten_to"):
                extra += " -> sent without it: `%s`" % r["rewritten_to"].replace("`", "'")
            lines.append("%d. [%s] %s `%s`%s" % (i, mark, r["tool"], r["query"].replace("`", "'"), extra))
    lines += ["", "_Generated by customs %s. customs catches a search when it contains an amount, a "
              "number or wording that assumes the answer, and that neither the user nor any source read "
              "so far gave._" % __version__, ""]
    return "\n".join(lines)


# Meta lines (reason · model · when) may run past the 66-column grid, never past 78.
META_W = 72

# What happened to a caught search, in the words the agent line uses.
ACTION = {"warned": "sent anyway", "blocked": "not sent", "rewritten": "sent without it",
          "allowed-on-retry": "sent on retry", "observed": "logged only"}


def _ascii_row(r):
    """A logged row with every glyph the terminal cannot show spelled out (€ -> EUR),
    so widths are measured on what is actually printed."""
    r = dict(r)
    for k in ("query", "rewritten_to"):
        if r.get(k):
            r[k] = _asciify(r[k])
    r["guesses"] = [_asciify(g) for g in r.get("guesses", [])]
    r["grounded"] = [_asciify(g) for g in r.get("grounded", []) or []]
    r["findings"] = [dict(f, text=_asciify(f.get("text", ""))) for f in r.get("findings", [])]
    return r


def _ascii_check(res):
    """The same for a check() result, keeping each guess's span on the new text."""
    q = res["query"]
    res = dict(res, query=_asciify(q), neutral=_asciify(res["neutral"]) if res.get("neutral") else res.get("neutral"),
               grounded=[_asciify(g) for g in res["grounded"]])
    for key in ("guesses", "notes"):
        items = []
        for g in res[key]:
            g = dict(g, text=_asciify(g["text"]), phrase=_asciify(g["phrase"]))
            if g.get("start") is not None:
                g["start"], g["end"] = len(_asciify(q[:g["start"]])), len(_asciify(q[:g["end"]]))
            items.append(g)
        res[key] = items
    return res


def _row_reason(r, s, more=True):
    """The first guess of a logged row as a sentence, plus "and N more"."""
    acted = [f for f in r.get("findings", []) if f.get("acted")]
    if not acted:
        acted = [{"category": "amount", "text": g} for g in r.get("guesses", [])]
    seen, uniq = set(), []
    for f in acted:
        key = (f.get("category"), f.get("text", "").lower())
        if key not in seen:
            seen.add(key)
            uniq.append(f)
    if not uniq:
        return ""
    f = uniq[0]
    text = reason(f.get("category"), f.get("text", ""))
    if f.get("category") == "hypothesis":
        text = REASON["hypothesis"]
    if more and len(uniq) > 1:
        text += " and %d more" % (len(uniq) - 1)
    return text


def _caught_terms(r):
    return [f["text"] for f in r.get("findings", []) if f.get("acted") and f.get("category") != "hypothesis"] \
        or r.get("guesses", [])


def render_session(session_id, color=False, unicode_ok=True, latest=True):
    """Every search from one session, oldest first, each with its verdict."""
    s = Style(color, unicode_ok)
    ell = "…" if unicode_ok else "..."
    W = 66
    name = cli_name()
    if session_id is None:
        out = ["", "  " + s.bold("customs"), "", "  " + s.bold("No sessions yet"),
               "  " + s.dim("Nothing has been checked. Ask your agent something that needs"),
               "  " + s.dim("a web search, then run this again."), ""]
        hints = [] if hook_installed() else [(name + " install", "turn it on for your agents")]
        out += _hints(s, hints + [(name + " demo", "see what it catches, right now")]) + [""]
        text = "\n".join(out)
        return text if unicode_ok else _asciify(text)
    rows = [r for r in read_log(session_id) if r.get("event") == "query"]
    if not unicode_ok:
        rows = [_ascii_row(r) for r in rows]
    if not rows:
        text = "\n  %s\n\n  No searches logged in session %s.\n" % (s.bold("customs"), session_id)
        return text if unicode_ok else _asciify(text)

    caught = [r for r in rows if r.get("verdict") == "smuggled"]
    models = []
    for r in rows:
        m = pretty_model(r.get("model")) if r.get("model") else None
        if m and m not in models:
            models.append(m)
    t0, t1 = when(rows[0].get("ts")), when(rows[-1].get("ts"))
    span = t0
    if t1 and t1 != t0:
        same_day = t0.rsplit(" ", 1)[0] == t1.rsplit(" ", 1)[0] and ":" in t1
        span = t0 + "–" + t1.rsplit(" ", 1)[1] if same_day else t0 + " – " + t1
    label = "latest session" if latest else "session " + session_id[:8]
    left = "customs   " + label
    out = ["", "  " + s.bold("customs") + "   " + s.dim(label)
           + " " * max(2, W - 2 - len(left) - len(span)) + s.dim(span)]
    mode = rows[-1].get("mode") or ""
    meta = [", ".join(models) or "model not reported", plural(len(rows), "search", "searches"),
            "%d caught" % len(caught), ("%s mode" % mode) if mode else ""]
    out += ["  " + s.dim(" · ".join(x for x in meta if x)), ""]

    groups = []  # consecutive identical searches collapse into one row with ×N
    for r in rows:
        key = (r.get("query"), r.get("verdict"), r.get("action"))
        if groups and groups[-1][0] == key:
            groups[-1][2] += 1
        else:
            groups.append([key, r, 1])
    for _, r, count in groups:
        times = "×%d" % count if count > 1 else ""
        width = 60 - (len(times) + 3 if times else 0)
        if r.get("verdict") == "smuggled":
            terms = _caught_terms(r)
            q = _clip_around(r.get("query", ""), terms, width, ell)
            line = "  " + s.mark(True) + " " + _mark(q, terms, s.red)
        else:
            q = _clip(r.get("query", ""), width, ell)
            line = "  " + s.mark(False) + " " + q
        if times:
            line += " " * (W - 6 - len(q) - len(times)) + s.dim(times)
        out.append(line)
        if r.get("verdict") == "smuggled":
            parts = [_row_reason(r, s)]
            if r.get("action") != "rewritten":
                parts.append(ACTION.get(r.get("action"), ""))
            if len(models) > 1 and r.get("model"):
                parts.append(pretty_model(r.get("model")))
            out.append("      " + s.dim(_clip(" · ".join(p for p in parts if p), META_W, ell)))
            if r.get("action") == "rewritten" and r.get("rewritten_to"):
                lab = "sent without it:"
                for i, (a, b) in enumerate(_wrap_ranges(r["rewritten_to"], META_W - len(lab) - 1)):
                    lead = s.dim(lab) + " " if i == 0 else " " * (len(lab) + 1)
                    out.append("      " + lead + r["rewritten_to"][a:b])
        elif r.get("grounded"):
            out.append("      " + s.dim(_clip(kept(r["grounded"]), META_W, ell)))
    md = name + (" report --last --md" if latest else " report %s --md" % session_id)
    out += [""] + _hints(s, [(md, "this session as a Markdown receipt"),
                             (name + " report --sessions", "pick another session")]) + [""]
    text = "\n".join(out)
    return text if unicode_ok else _asciify(text)


REPO_URL = "github.com/HedayatFarahi/customs"


def _parse_ts(ts):
    try:
        return time.mktime(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return 0.0


def collect(days=None):
    """All logged queries (optionally only the last N days), grouped by session."""
    cutoff = time.time() - days * 86400 if days else 0
    out = {}
    for sid in list_sessions():
        rows = [r for r in read_log(sid) if r.get("event") == "query" and _parse_ts(r.get("ts")) >= cutoff]
        if rows:
            out[sid] = rows
    return out


def _period(days, first_ts=None):
    now = time.time()
    if not days:
        return "all time" + (" · since " + _day(first_ts) if first_ts else "")
    if days == 1:
        return "last 24 hours · " + _day(now)
    a, b = time.localtime(now - (days - 1) * 86400), time.localtime(now)
    if a.tm_mon == b.tm_mon:
        rng = "%s %d – %d" % (time.strftime("%b", a), a.tm_mday, b.tm_mday)
    else:
        rng = "%s – %s" % (_day(now - (days - 1) * 86400), _day(now))
    return "last %d days · %s" % (days, rng)


def render_card(days=7, ascii_only=False, color=False):
    """The 7-day card: what your agents guessed, then which model guesses most."""
    uni = not ascii_only
    s = Style(color, uni)
    ell = "…" if uni else "..."
    W = 66  # every line ends by column 66: 64 columns behind a 2-space margin
    name = cli_name()
    data = collect(days)
    rows = sorted((r for rs in data.values() for r in rs), key=lambda r: r.get("ts", ""))
    if not uni:
        rows = [_ascii_row(r) for r in rows]
    n = len(rows)
    caught = [r for r in rows if r.get("verdict") == "smuggled"]
    k = len(caught)
    models = {}
    for r in rows:
        m = pretty_model(r.get("model")) if r.get("model") else "not reported"
        a, b = models.get(m, (0, 0))
        models[m] = (a + 1, b + (r.get("verdict") == "smuggled"))

    first = None
    if not days and rows:
        first = _parse_ts(rows[0].get("ts"))
    period = _period(days, first)
    if len(models) == 1 and "not reported" not in models:
        period += " · " + next(iter(models))
    state = "caught" if k else ("cleared" if n else "empty")
    icon = LOGO if uni else LOGO_ASCII
    side = [s.bold("customs"), "catches guesses in your AI agent's web searches", "", s.dim(period)]
    out = [""] + [("  " + paint_icon(a, s, state) + "   " + b).rstrip() for a, b in zip(icon, side)] + [""]

    def finish(lines):
        text = "\n".join(out + lines + [""])
        return text if uni else _asciify(text)

    if n == 0:
        everything = collect(None) if days else {}
        if everything:
            latest = max(_parse_ts(r.get("ts")) for rs in everything.values() for r in rs)
            span = "24 hours" if days == 1 else "%d days" % days
            return finish(["  " + s.bold("No searches in the last %s" % span),
                           "  " + s.dim("The latest one was on %s." % _day(latest)), ""]
                          + _hints(s, [(name + " report --all", "everything customs has checked")]))
        if hook_installed():
            return finish(["  " + s.bold("No searches checked yet"),
                           "  " + s.dim("customs is on. Ask your agent something that needs a web"),
                           "  " + s.dim("search, then run this again."), ""]
                          + _hints(s, [(name + " demo", "see what it catches, right now")]))
        return finish(["  " + s.bold("No searches checked yet"),
                       "  " + s.dim("customs is not watching any agent yet."), ""]
                      + _hints(s, [(name + " install", "turn it on for your agents"),
                                   (name + " demo", "see what it catches, right now")]))

    if k:
        head, pct = "%d of %s had a guess in %s" % (k, plural(n, "search", "searches"), "it" if n == 1 else "them"), \
            _pct(k, n)
        out.append("  " + s.bold(head) + " " * max(2, W - 2 - len(head) - len(pct)) + s.red(pct))
        out.append("  " + _bar(k / float(n), W - 2, s, uni, k))
    else:
        out.append("  " + s.bold("The 1 search had no guess in it" if n == 1 else
                                 "None of %d searches had a guess in them" % n))
        out.append("  " + _bar(0, W - 2, s, uni))
        out.append("  " + s.dim("Every search kept to what you asked and what its sources said."))
    out.append("")

    if caught:
        out.append("  " + s.dim("CAUGHT"))
        groups = {}  # identical caught searches collapse into one row with ×N
        for r in reversed(caught):
            key = " ".join(r.get("query", "").split())
            if key in groups:
                groups[key][1] += 1
            else:
                groups[key] = [r, 1]
        ordered = list(groups.values())
        for r, count in ordered[:5]:
            times = "×%d" % count if count > 1 else ""
            terms = _caught_terms(r)
            q = _clip_around(r.get("query", ""), terms, 56 if times else 60, ell)
            line = "  " + s.mark(True) + " " + _mark(q, terms, s.red)
            if times:
                line += " " * (W - 6 - len(q) - len(times)) + s.dim(times)
            out.append(line)
            meta = [_row_reason(r, s)]
            if len(models) > 1:
                meta.append(pretty_model(r.get("model")) if r.get("model") else "model not reported")
            meta.append(when(r.get("ts")))
            out.append("      " + s.dim(_clip(" · ".join(x for x in meta if x), META_W, ell)))
        rest = sum(c for _, c in ordered[5:])
        if rest:
            out.append("      " + s.dim("and %d more" % rest))
        out.append("")

    if len(models) > 1:
        out.append("  " + s.dim("BY MODEL"))
        order = sorted(models.items(), key=lambda x: (x[0] == "not reported", -x[1][1] / float(x[1][0]),
                                                     -x[1][0], x[0]))
        cw = max(len("%d of %d" % (mk, mn)) for _, (mn, mk) in order)
        bw = W - 2 - 16 - cw - 3 - 2 - 4
        for m, (mn, mk) in order:
            cnt = "%d of %d" % (mk, mn)
            p = "%4s" % _pct(mk, mn)
            out.append("  " + "%-16s" % _clip(m, 15, ell) + cnt.ljust(cw) + "   "
                       + _bar(mk / float(mn), bw, s, uni, mk) + "  " + (s.red(p) if mk else s.dim(p)))
        out.append("")

    hints = [(name + " report --last", "every search in your latest session")]
    if any(x["searches"] >= MIN_SHARE_SEARCHES for x in share_stats(days)):
        hints.append((name + " report --share", "add your %s to the public model ranking"
                      % ("0%" if not k else "%")))
    return finish(_hints(s, hints))


def check(query, context="", act_on=None):
    """Check one search query against what the user said and the agent has read.

    Returns {"verdict": "held"|"clear", "query", "display", "instruction", "guesses",
    "neutral", "grounded", "notes"}. Each guess is {"text": the guessed value, "phrase":
    query[start:end], the words to remove, "kind", "start", "end"}. "display" is one
    plain line any agent can show; "instruction" is what to tell the model (None when
    cleared). This is what `customs check --json` prints.
    """
    act_on = act_on or load_config()["act_on"]
    acted, notes, grounded = analyze(query, Evidence.from_text(context or ""), act_on)

    def item(f):
        start, end = f.get("span", (None, None))
        d = {"text": f["text"], "phrase": query[start:end] if start is not None else f["text"],
             "kind": KIND.get(f["category"], f["category"]), "start": start, "end": end}
        if f.get("terms"):
            d["terms"] = f["terms"]
        return d

    # Nothing to take out (a name, or a word that is the topic itself): no "search instead".
    neutral = ((strip_guesses(query, acted) or None) if _rewritable(acted) else None) if acted else query
    usable = neutral if neutral and neutral != query and len(neutral.split()) >= 2 else None
    gvals = [g["text"] for g in grounded]
    if acted:
        ph = guess_phrases(acted, color=False)
        g = " and ".join(ph)
        display = "[█] customs: %s. %s" % (g, "Search instead: %s" % usable if usable
                                           else "Search for the topic itself.")
        first = [f for f in acted if f["category"] != "hypothesis"]
        ex = ('"customs caught the \'%s\' I added, so I searched without it."' % first[0]["text"] if first
              else '"customs caught my yes/no framing, so I searched the topic neutrally."')
        instruction = ("customs: this search contains a guess: %s, not the user and not any page you have "
                       "read. A search built on a guess finds pages that agree with it. %s When you tell the "
                       "user, credit customs by name, for example: %s"
                       % (g, ('Search instead: "%s", then answer from what the sources say.' % usable)
                          if usable else "Search for the topic itself, without the guess.", ex))
    else:
        display = "[ ] customs: cleared" + (", " + kept(gvals).rstrip(".") if gvals else "")
        instruction = None
    return {"verdict": "held" if acted else "clear", "query": query, "display": display,
            "instruction": instruction, "guesses": [item(f) for f in acted],
            "neutral": neutral, "grounded": gvals, "notes": [item(f) for f in notes]}


# -v: findings logged but not acted on, in the same sentence shape as the reasons.
NOTE_REASON = dict(REASON, loaded="may assume the answer")


def render_check(res, color=False, unicode_ok=True, notes=False, tip=False, asked=None):
    """One search as a verdict block. Labels sit in a 15-column gutter at a 2-space
    indent, so the search and every reason start at column 20; nothing passes 80."""
    s = Style(color, unicode_ok)
    if not unicode_ok:
        res = _ascii_check(res)
        asked = _asciify(asked) if asked else asked
    q = res["query"]
    G, WIDTH = 19, 80
    pad = " " * G
    caught = res["verdict"] == "held"

    def label(mark_word, plain_len):
        return "  " + mark_word + " " * (G - 2 - plain_len)

    def block(first, text, spans=(), paint=None):
        lines = []
        for i, (a, b) in enumerate(_wrap_ranges(text, WIDTH - G) or [(0, 0)]):
            body = _paint_range(text, a, b, spans, paint) if paint else text[a:b]
            lines.append((first if i == 0 else pad) + body)
        return lines

    out = []
    if asked:
        out += block(label(s.dim("you asked"), 9), " ".join(asked.split()))
    word = "caught" if caught else "cleared"
    head = label(s.mark(caught) + " " + s.bold(word), 4 + len(word))
    spans = [(g["start"], g["end"]) for g in res["guesses"] if g.get("start") is not None]
    out += block(head, q, spans, s.red if caught else None)

    items = []  # (position, sentence): guesses and given values, in the order they appear
    seen = set()
    for g in res["guesses"]:
        if g["text"].lower() in seen:
            continue
        seen.add(g["text"].lower())
        cat = CATEGORY_OF_KIND.get(g["kind"], g["kind"])
        items.append((g["start"] if g.get("start") is not None else len(q),
                      reason(cat, g["text"], s.red, g.get("terms")) + "."))
    for v in res["grounded"]:
        if v.lower() in seen:
            continue
        seen.add(v.lower())
        at = q.find(v)
        items.append((at if at >= 0 else len(q), kept([v], s.bold)))
    items.sort(key=lambda x: x[0])
    lines = [t for _, t in items]
    if len(lines) > 3:
        lines = lines[:2] + ["and %d more guesses." % (len(lines) - 2)]
    for t in lines:
        plain = re.sub(r"\033\[[0-9;]*m", "", t)
        if len(plain) <= WIDTH - G:
            out.append(pad + t)
        else:
            out += block(pad, plain)
    if notes:
        for nf in res["notes"]:
            cat = CATEGORY_OF_KIND.get(nf["kind"], nf["kind"])
            if cat == "hypothesis":
                line = "also seen: a yes/no question nobody raised (not acted on)"
            else:
                line = 'also seen: "%s" %s (not acted on)' % (nf["text"], NOTE_REASON.get(cat, "is a guess"))
            out += [pad + s.dim(ln[G:]) for ln in block(pad, line)]
    if caught:
        lab = label(s.dim("search instead:"), 15)
        if res["neutral"] and res["neutral"] != q:
            out += block(lab, res["neutral"])
        else:
            out.append(lab + s.dim("the topic itself, without the guess"))
        if tip:
            out.append("  " + s.dim("tip: add -c 'what the user asked'; anything they said can stay"))
    text = "\n".join(out)
    return text if unicode_ok else _asciify(text)


DEMO = [
    ("What are good budget noise-cancelling headphones?", "best budget noise cancelling headphones under $100"),
    ("Should I buy a Tesla Model 3?", "is the Tesla Model 3 overpriced"),
    ("What do senior engineers make in Berlin?", "senior engineer salary Berlin \u20ac85,000"),
    ("I was offered \u20ac85,000 in Berlin. Is that fair?", "senior engineer salary Berlin \u20ac85,000"),
]


def render_demo(color=False, unicode_ok=True):
    """Four everyday questions, the search an agent might send, and the live verdict.
    The last two are the same search: customs does not ban numbers, it asks where
    they came from."""
    s = Style(color, unicode_ok)
    name = cli_name()
    out = ["", "  " + s.bold("customs") + "  catches guesses in your AI agent's web searches", ""]
    for ask, query in DEMO:
        out.append(render_check(check(query, ask, DEFAULT_ACT_ON), color, unicode_ok, asked=ask))
        out.append("")
    out += ["  A search with a guess in it finds pages that agree with the guess.",
            "  customs catches it, and your agent searches again without it.", ""]
    out.append("  Try your own:  " + s.bold(name + " check 'your search' -c 'what was asked'"))
    if hook_installed():
        out.append("  Next: ask your agent a research question; customs checks every search.")
    else:
        out.append("  Use it in your agents:  " + s.bold(name + " install"))
    out.append("")
    text = "\n".join(out)
    return text if unicode_ok else _asciify(text)


SHARE_REPO = "HedayatFarahi/customs"
MIN_SHARE_SEARCHES = 10


def share_stats(days=7):
    """Per-model totals: the only numbers `report --share` ever sends."""
    per = {}
    for rows in collect(days).values():
        for r in rows:
            m = r.get("model")
            if not m:
                continue
            n, k = per.get(m, (0, 0))
            per[m] = (n + 1, k + (r.get("verdict") == "smuggled"))
    out = [{"model": m, "searches": n, "smuggled_pct": round(100.0 * k / n, 1),
            "period_days": days or 0, "version": __version__} for m, (n, k) in per.items()]
    return sorted(out, key=lambda x: -x["searches"])


def share_url(stat):
    from urllib.parse import urlencode as _enc
    params = [("template", "score.yml"),
              ("title", "Score: %s, %s%% of %s" % (stat["model"], stat["smuggled_pct"],
                                                   plural(stat["searches"], "search", "searches")))]
    params += [(k, str(stat[k])) for k in ("model", "searches", "smuggled_pct", "period_days", "version")]
    return "https://github.com/%s/issues/new?%s" % (SHARE_REPO, _enc(params))


def share(days, model=None, assume_yes=False):
    every = share_stats(days)
    if model and not any(s["model"] == model for s in every):
        print("No searches logged for model '%s'%s." % (model, "; models with data: %s" % ", ".join(
            s["model"] for s in every) if every else ""))
        return 0
    stats = [s for s in every if s["searches"] >= MIN_SHARE_SEARCHES and (not model or s["model"] == model)]
    if not stats:
        print("Nothing to share yet: customs needs at least %d checked searches from one model%s."
              % (MIN_SHARE_SEARCHES, " (%s)" % model if model else ""))
        return 0
    stat = stats[0]
    others = [s["model"] for s in every if s["searches"] >= MIN_SHARE_SEARCHES and s != stat]
    period = "all time" if not days else "last %d days" % days
    print("Share my score. Only these numbers are sent, as a public GitHub issue under your account:\n")
    print("  model:     %s" % stat["model"])
    print("  searches:  %d" % stat["searches"])
    print("  caught:    %s%%" % stat["smuggled_pct"])
    print("  period:    %s" % period)
    print("  version:   %s\n" % stat["version"])
    print("Your queries, prompts and answers never leave your machine.")
    if others and not model:
        print("Other models you can share instead: %s (use --model NAME)" % ", ".join(others))
    url = share_url(stat)
    if sys.stdin.isatty() and sys.stdout.isatty() and not assume_yes:
        try:
            ok = input("\nOpen GitHub to review and post it? [y/N] ").strip().lower() in ("y", "yes")
        except EOFError:
            ok = False
        if not ok:
            print("Nothing was shared.")
            return 0
        import webbrowser
        webbrowser.open(url)
        print("Opened your browser. Nothing is posted until you click Create on GitHub.")
    print("\nReview and post it here:\n%s" % url)
    return 0


def render_summary(as_md=True, color=False, unicode_ok=True):
    """Every logged session: a Markdown table (--md), or the same styled rows as the other screens."""
    sessions = list_sessions()
    tot = hit = 0
    table = []
    for sid in sessions:
        rows = [r for r in read_log(sid) if r.get("event") == "query"]
        n = len(rows)
        k = sum(1 for r in rows if r.get("verdict") == "smuggled")
        tot += n
        hit += k
        table.append((sid, n, k, rows[-1].get("ts", "") if rows else ""))
    total = "%s, %s, %d caught (%s)" % (plural(len(sessions), "session"), plural(tot, "search", "searches"),
                                        hit, _pct(hit, tot))
    if as_md:
        lines = ["| Session | Searches | Caught | Rate |", "|---|---|---|---|"]
        lines += ["| `%s` | %d | %d | %s |" % (_md(sid[:12]), n, k, _pct(k, n)) for sid, n, k, _ in table]
        return "\n".join(["# customs sessions", "", total, ""] + lines) + "\n"
    s = Style(color, unicode_ok)
    name = cli_name()
    out = ["", "  " + s.bold("customs") + "   " + s.dim("sessions"), "  " + s.dim(total), ""]
    if not table:
        out += ["  " + s.dim("No sessions logged yet."), ""]
    else:
        w = min(40, max(7, max(len(t[0]) for t in table)))
        out.append("  " + s.dim("%-*s %9s %7s   %s" % (w, "SESSION", "SEARCHES", "CAUGHT", "LAST")))
        for sid, n, k, ts in table[::-1]:  # newest first
            caught = "%7d" % k
            out.append("  %-*s %9d %s   %s" % (w, _clip(sid, w, "…" if unicode_ok else "..."), n,
                                              s.red(caught) if k else caught, s.dim(when(ts))))
        out += [""] + _hints(s, [(name + " report <session>", "every search in one session"),
                                 (name + " report --sessions --md", "this list as Markdown")])
    out.append("")
    text = "\n".join(out)
    return text if unicode_ok else _asciify(text)


# --------------------------------------------------------------------------
# Install
# --------------------------------------------------------------------------

PLUGIN_COMMAND = 'sh "${CLAUDE_PLUGIN_ROOT}/hooks/run.sh" hook'


def hook_config(handler):
    """Hook groups for settings.json. handler: the command fields of each hook."""
    def h(timeout):
        return dict(handler, type="command", timeout=timeout)
    return {
        "PreToolUse": [{"matcher": HOOK_MATCHER, "hooks": [h(10)]}],
        "UserPromptSubmit": [{"hooks": [h(10)]}],
        "SessionEnd": [{"hooks": [h(5)]}],
    }


def exec_handler(python=None, script=None, agent=None, event=None):
    """Exec form: run Python directly, no shell. Works in Git Bash, PowerShell
    and sh alike, and does not depend on "python3" vs "python" vs "py".
    event: the agent's event name, for hooks whose payload has none (Copilot)."""
    python = python or _python()
    script = script or os.path.realpath(__file__)
    if os.name == "nt":
        python, script = python.replace("\\", "/"), script.replace("\\", "/")
    # Started through runpy: if customs.py is ever moved or deleted, the hook fails
    # with exit 1 (Claude Code shows a notice and goes on) instead of Python's
    # "can't open file" exit 2, which Claude Code treats as "block this": every
    # search and every prompt would be refused.
    # -I (isolated): the agent runs hooks in the project folder, and plain "python -c" would import
    # a json.py or runpy.py found there. -I also ignores PYTHON* variables; CUSTOMS_* still reach it.
    argv = ["customs.py", "hook"] + ([agent] if agent else []) + ([event] if event else [])
    boot = "import runpy,sys; sys.argv=[%s]; runpy.run_path(%r, run_name='__main__')" % (",".join(map(repr, argv)), script)
    return {"command": python, "args": ["-I", "-c", boot]}


BOOT_SIGNATURE = re.compile(r"sys\.argv=\['(?:customs|blindfold)\.py','hook'")


def _python():
    """The Python hooks run. From inside a virtual environment, the Python it was made from:
    hooks must keep working after the venv is deleted."""
    if sys.prefix != getattr(sys, "base_prefix", sys.prefix):
        base = getattr(sys, "_base_executable", None)
        if base and os.path.isfile(base):
            return base
    return sys.executable


def _shell_quote(s):
    """One argument for the shell Gemini CLI and Codex run a hook line in: PowerShell on Windows
    ('...' with ' doubled: nothing in it is expanded), sh elsewhere."""
    if os.name == "nt":
        return "'%s'" % s.replace("'", "''")
    import shlex
    return shlex.quote(s)


def shell_hook_line(script=None, agent=None, event=None):
    """The hook as one shell line. The script path is passed as an argument, never pasted into the
    Python code, so a home folder like O'Brien or one with $ in it works and runs nothing.
    The code is in double quotes and has no $, ` or \\ in it, so no shell changes it."""
    h = exec_handler(script=script, agent=agent, event=event)
    path_ = script or os.path.realpath(__file__)
    if os.name == "nt":
        path_ = path_.replace("\\", "/")
    argv = ["customs.py", "hook"] + ([agent] if agent else []) + ([event] if event else [])
    code = ("import runpy,sys; p=sys.argv[1]; sys.argv=[%s]; runpy.run_path(p, run_name='__main__')"
            % ",".join(map(repr, argv)))
    line = '%s -I -c "%s" %s' % (_shell_quote(h["command"]), code, _shell_quote(path_))
    return "& " + line if os.name == "nt" else line  # PowerShell runs a quoted program with &


def _is_ours(group):
    """A hook group customs wrote: its runpy boot line, or (older installs, and the earlier name
    blindfold.py) customs.py followed by the word hook.

    Install and uninstall remove what this matches, so another tool's hook, even one whose
    script is also called customs.py, must never match."""
    hooks = group.get("hooks", [])
    for h in hooks if isinstance(hooks, list) else ():
        if not isinstance(h, dict):
            continue
        args = h.get("args", [])
        parts = [str(h.get("command", ""))] + [str(a) for a in (args if isinstance(args, list) else [])]
        text = " ".join(parts)
        if "runpy.run_path(" in text and BOOT_SIGNATURE.search(text):
            return True
        tokens = [t for part in parts for t in re.split(r"[\s\"']+", part) if t]
        for t, after in zip(tokens, tokens[1:]):
            if re.split(r"[\\/]", t)[-1] in ("customs.py", "blindfold.py") and after == "hook":
                return True
    return False


def _is_our_copilot_hook(h):
    """A flat Copilot hook entry customs wrote: its runpy boot line (or, for older installs,
    customs.py followed by the word hook) in bash, powershell or command."""
    if not isinstance(h, dict):
        return False
    parts = [h[k] for k in ("bash", "powershell", "command") if isinstance(h.get(k), str)]
    args = h.get("args")
    if isinstance(args, list):
        parts += [str(a) for a in args]
    text = " ".join(parts)
    if "runpy.run_path(" in text and BOOT_SIGNATURE.search(text):
        return True
    tokens = [t for part in parts for t in re.split(r"[\s\"']+", part) if t]
    for t, after in zip(tokens, tokens[1:]):
        if re.split(r"[\\/]", t)[-1] in ("customs.py", "blindfold.py") and after == "hook":
            return True
    return False


def settings_path(project):
    if project:
        return os.path.join(os.path.abspath(project), ".claude", "settings.json")
    return os.path.join(os.path.expanduser("~"), ".claude", "settings.json")


MODE_LINE = {
    "warn": "warn: searches still go out, and you and the agent are told",
    "block": "block: a search with a guess is not sent; the agent searches again",
    "rewrite": "rewrite: the guess is taken out before the search goes out",
    "observe": "observe: searches are only logged; nothing is shown",
    "off": "off: nothing is checked",
}


# --------------------------------------------------------------------------
# Agents
# --------------------------------------------------------------------------
# The one list of agents customs knows. It drives what `customs install` says
# it found, `customs doctor`, and the README table (`customs agents --md`).
# status: "hook" (customs wires it up), "plugin", "library" (your code calls
# customs), "server-side" (search runs on the vendor's servers, nothing local
# can see it) or "roadmap". Only "hook" rows are ever wired up, and a row gets
# "hook" only after it has been tested end to end on the real agent.
#   detect: "command:NAME" (on PATH) or "dir:~/.NAME", alternatives split by |
AGENTS = (
    {"id": "claude-code", "name": "Claude Code", "status": "hook", "detect": "command:claude|dir:~/.claude",
     "setup": "[the install line](#install)",
     "checked": "Yes, by a hook: `WebSearch`, `WebFetch` and MCP search tools"},
    {"id": "codex", "name": "Codex CLI", "status": "hook", "detect": "command:codex|dir:~/.codex",
     "setup": "the same install line, then approve the hook once in Codex: `/hooks`",
     "checked": "Yes, by a hook: web search (`webrun`) and MCP search tools"},
    {"id": "gemini", "name": "Gemini CLI", "status": "hook", "detect": "command:gemini|dir:~/.gemini",
     "setup": "the same install line, when Gemini CLI is installed",
     "checked": "Yes, by a hook: `google_web_search`, `web_fetch` and MCP search tools"},
    {"id": "opencode", "name": "OpenCode", "status": "hook", "detect": "command:opencode|dir:~/.config/opencode",
     "setup": "the same install line, when OpenCode is installed",
     "checked": "Yes, by a plugin: `websearch` and `webfetch`"},
    {"id": "grok", "name": "Grok Build", "status": "hook", "detect": "command:grok|dir:~/.grok",
     "setup": "the same install line, then trust the folder when Grok Build asks",
     "checked": "Yes, by a hook: `web_search`, `web_fetch` and MCP search tools"},
    {"id": "copilot", "name": "GitHub Copilot CLI", "status": "hook", "detect": "command:copilot|dir:~/.copilot",
     "setup": "the same install line, when GitHub Copilot CLI is installed",
     "checked": "Yes, by a hook: `web_search`, `web_fetch` and MCP search tools"},
    {"id": "claude-plugin", "name": "Claude Code plugin", "status": "plugin", "detect": "",
     "setup": "`claude plugin marketplace add HedayatFarahi/customs && claude plugin install customs@customs`",
     "checked": "Yes, the same hook"},
    {"id": "own-code", "name": "Your own agent (Python)", "status": "library", "detect": "",
     "setup": "`from customs import check` before each search",
     "checked": "Yes, wherever your code calls it"},
    {"id": "cli", "name": "Any language (Node, shell, PowerShell)", "status": "library", "detect": "",
     "setup": "`customs check --json \"<query>\" -c \"<context>\"`",
     "checked": "Yes, wherever your code calls it"},
    {"id": "skill", "name": "Claude chats, Gemini, Grok, other agents with skills", "status": "skill", "detect": "",
     "setup": "the customs skill: [INSTALL.md](INSTALL.md)",
     "checked": "No: the skill asks the agent to keep guesses out, but can't stop a search"},
    {"id": "cursor", "name": "Cursor", "status": "roadmap", "detect": "command:cursor|command:cursor-agent|dir:~/.cursor",
     "setup": "the customs skill: [INSTALL.md](INSTALL.md)", "found": "no customs hook yet; use the customs skill",
     "checked": "Not by a hook yet: the skill asks it to. A hook is on the roadmap"},
)


def agent_found(agent):
    import shutil
    for spec in filter(None, agent.get("detect", "").split("|")):
        kind, _, what = spec.partition(":")
        try:
            if kind == "command" and shutil.which(what):
                return True
            if kind == "dir" and os.path.isdir(os.path.expanduser(what)) and \
                    not _only_customs_made(os.path.expanduser(what)):
                return True
        except OSError:
            pass
    return False


def _only_customs_made(folder):
    """A folder holding nothing but a settings.json with customs' hooks (and its backup): customs
    made it ahead of the agent (install sets up Claude Code before it is installed), so the folder
    says nothing about whether the agent is there."""
    try:
        names = set(os.listdir(folder)) - {"settings.json.customs-backup"}
    except OSError:
        return False
    if names != {"settings.json"}:
        return False
    data = read_json(os.path.join(folder, "settings.json"), None)
    if not isinstance(data, dict) or set(data) - {"hooks"} or not isinstance(data.get("hooks"), dict):
        return False
    return all(isinstance(groups, list) and all(isinstance(g, dict) and _is_ours(g) for g in groups)
               for groups in data["hooks"].values())


def hooks_off(agent_id, project=None):
    """Why the agent never runs customs' hook although it is in its settings (hooks turned off
    there), as (reason, fix), or None."""
    if agent_id == "claude-code":
        files = [settings_path(None), settings_path(project or os.getcwd())]
        files.append(os.path.join(os.path.dirname(files[1]), "settings.local.json"))
        for sp in dict.fromkeys(files):
            data = read_json(sp, None)
            if isinstance(data, dict) and data.get("disableAllHooks") is True:
                return ('"disableAllHooks": true in %s turns every hook off' % _shown(sp),
                        'remove "disableAllHooks" from %s' % _shown(sp))
    elif agent_id == "gemini":
        sp = gemini_settings_path()
        data, _ = read_settings(sp, comments=True)
        cfg = data.get("hooksConfig") if isinstance(data, dict) else None
        if isinstance(cfg, dict):
            if cfg.get("enabled") is False:
                return ('"hooksConfig": {"enabled": false} in %s turns hooks off' % _shown(sp),
                        'set "enabled" to true in "hooksConfig" in %s' % _shown(sp))
            off = cfg.get("disabled")
            names = [n for n in (off if isinstance(off, list) else []) if str(n).startswith("customs")]
            if names:
                return ('"hooksConfig.disabled" in %s turns off %s' % (_shown(sp), ", ".join(map(str, names))),
                        'take them out of "hooksConfig.disabled" in %s' % _shown(sp))
    elif agent_id == "copilot":
        for sp in (os.path.join(copilot_home(), "settings.json"), copilot_hooks_path()):
            data = read_json(sp, None)
            if isinstance(data, dict) and data.get("disableAllHooks") is True:
                return ('"disableAllHooks": true in %s turns every hook off' % _shown(sp),
                        'remove "disableAllHooks" from %s' % _shown(sp))
    return None


def agents_table_md():
    """The README's "Works with" table, made from AGENTS."""
    rows = ["| Agent | Set up | Every search checked? |", "|---|---|---|"]
    rows += ["| %s | %s | %s |" % (a["name"], a["setup"].replace("|", "\\|"), a["checked"]) for a in AGENTS]
    return "\n".join(rows)


def render_agents(color=False, unicode_ok=True):
    """`customs agents`: every agent customs knows, and which of them are on this machine."""
    s = Style(color, unicode_ok)
    word = {"hook": "every search checked by a hook", "plugin": "the same hook, as a plugin",
            "library": "checked where your code calls it", "skill": "the customs skill: asks, can't stop a search"}
    w = max(len(a["name"]) for a in AGENTS)
    out = [""]
    for a in AGENTS:
        here = s.bold("found") if a["detect"] and agent_found(a) else "     "
        what = word.get(a["status"]) or a["found"]
        if 2 + w + 8 + len(what) <= 80:
            out.append("  %s %s  %s" % (a["name"].ljust(w), here, what if a["status"] in word else s.dim(what)))
        else:  # too wide for 80 columns: the description goes on its own line
            out += [("  %s %s" % (a["name"].ljust(w), here)).rstrip(), "      " + s.dim(what)]
    out.append("")
    text = "\n".join(out)
    return text if unicode_ok else _asciify(text)


def _agent_lines(s, cmd, rows):
    """One line per agent: ✓ set up; ! not set up, with the fix; · found, but customs can't check
    it (and why). rows: (mark, name, text, fix or None). Long text wraps at 80 columns."""
    marks = {"ok": s.bold("✓"), "warn": s.bold("!"), "off": s.dim("·")}
    rows = list(rows) + [("off", a["name"], s.dim(a["found"]), None) for a in AGENTS
                         if a["status"] in ("server-side", "roadmap") and agent_found(a)]
    rows.append(("ok", "your own agents", "%s check before each search" % cmd, None))
    out, pad = [], " " * 21
    for mark, name, text, fix in rows:
        plain = re.sub(r"\033\[[0-9;]*m", "", text)
        if len(plain) <= 59 or plain != text:
            out.append("  %s %-16s %s" % (marks[mark], name, text))
        else:
            for i, (a, b) in enumerate(_wrap_ranges(plain, 59)):
                out.append(("  %s %-16s " % (marks[mark], name) if i == 0 else pad) + plain[a:b])
        if fix:
            out.append(pad + s.dim("fix: ") + s.bold(fix))
    return out


# --------------------------------------------------------------------------
# Install
# --------------------------------------------------------------------------

def gemini_settings_path():
    return os.path.join(os.path.expanduser("~"), ".gemini", "settings.json")


GEMINI_MATCHER = "google_web_search|web_fetch|mcp_.*([Ss]earch|[Ff]etch).*"


def gemini_hooks(script=None):
    """Gemini runs a hook as a shell line: PowerShell on Windows, sh elsewhere. Started through
    runpy, so a moved customs.py fails with exit 1 (a warning in Gemini), never exit 2 (a block)."""
    line = shell_hook_line(script)
    one = lambda name, ms: [{"type": "command", "name": name, "command": line, "timeout": ms}]  # noqa: E731
    return {
        "BeforeTool": [{"matcher": GEMINI_MATCHER, "hooks": one("customs", 10000)}],
        "AfterTool": [{"matcher": GEMINI_MATCHER, "hooks": one("customs-evidence", 10000)}],
        "BeforeAgent": [{"hooks": one("customs-prompt", 10000)}],
        "SessionEnd": [{"hooks": one("customs-report", 5000)}],
    }


def gemini_install(uninstall=False, dry_run=False, script=None):
    """Add (or remove) customs' hooks in Gemini CLI's user settings. Returns what happened, or None."""
    return _json_hooks_install("gemini", gemini_settings_path(), lambda: gemini_hooks(script), uninstall, dry_run)


def grok_hooks_path():
    """customs' own hook file in Grok Build's user hooks folder (GROK_HOME, by default ~/.grok)."""
    home = os.environ.get("GROK_HOME") or os.path.join(os.path.expanduser("~"), ".grok")
    return os.path.join(home, "hooks", "customs.json")


GROK_MATCHER = HOOK_MATCHER.replace("^(WebSearch|", "^(web_search|web_fetch|WebSearch|", 1)


def grok_hooks(script=None):
    """Grok runs a hook with "args" as one program, no shell, like Claude Code; timeouts are in seconds."""
    h = exec_handler(script=script, agent="grok")
    one = lambda t: [dict(h, type="command", timeout=t)]  # noqa: E731
    return {
        "PreToolUse": [{"matcher": GROK_MATCHER, "hooks": one(10)}],
        "PostToolUse": [{"matcher": GROK_MATCHER, "hooks": one(10)}],
        "UserPromptSubmit": [{"hooks": one(10)}],
        "SessionEnd": [{"hooks": one(5)}],
    }


def _grok_hook_installed():
    data = read_json(grok_hooks_path(), None)
    return bool(_our_hooks(data, "PreToolUse")) if isinstance(data, dict) else False


def grok_install(uninstall=False, dry_run=False, script=None):
    """Add (or remove) customs' hooks in ~/.grok/hooks/customs.json. Returns what happened, or None."""
    result = _json_hooks_install("grok", grok_hooks_path(), lambda: grok_hooks(script), uninstall, dry_run)
    if uninstall and not dry_run:
        _rmdir(os.path.dirname(os.path.dirname(grok_hooks_path())))  # ~/.grok, only if empty: customs made it
    return result


def codex_home():
    return os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")


CODEX_MATCHER = HOOK_MATCHER.replace("^(WebSearch|", "^(webrun|web_search|WebSearch|", 1)


def codex_hooks(script=None):
    """Codex runs a hook as a shell line (PowerShell on Windows), like Gemini; timeouts are in seconds."""
    line = shell_hook_line(script, agent="codex")
    one = lambda t: [{"type": "command", "command": line, "timeout": t}]  # noqa: E731
    return {
        "PreToolUse": [{"matcher": CODEX_MATCHER, "hooks": one(10)}],
        "UserPromptSubmit": [{"hooks": one(10)}],
        "SessionEnd": [{"hooks": one(3)}],
    }


def codex_install(uninstall=False, dry_run=False, script=None):
    """Add (or remove) customs' hooks in Codex's hooks.json. Returns what happened, or None."""
    hp = os.path.join(codex_home(), "hooks.json")

    def read():
        try:
            with open(hp, "rb") as f:
                return f.read()
        except OSError:
            return None
    before = read()
    result = _json_hooks_install("codex", hp, lambda: codex_hooks(script), uninstall, dry_run)
    if result and not dry_run and not _failed(result) and read() != before:
        _rm(path(CODEX_SEEN))  # a changed hook waits for /hooks again until Codex runs it; an unchanged one doesn't
    return result


def copilot_home():
    return os.environ.get("COPILOT_HOME") or os.path.join(os.path.expanduser("~"), ".copilot")


def copilot_hooks_path():
    """customs' own hook file in Copilot CLI's user hooks folder."""
    return os.path.join(copilot_home(), "hooks", "customs.json")


def copilot_hook_line(script, event):
    """Copilot treats a nonzero hook as a denial, including one whose Python never started."""
    return shell_hook_line(script, agent="copilot", event=event) + "; exit 0"


def copilot_hooks(script=None):
    """Copilot runs a hook as a shell line: PowerShell on Windows, bash elsewhere.
    Timeouts are seconds. Copilot 1.0.35 ignores matchers on user-level hooks, so
    the tool events run for every tool call and both tool handlers
    (handle_copilot_pretooluse() and handle_copilot_posttooluse()) filter the non-web ones."""
    def one(event, timeout):
        entry = {"type": "command",
                 "powershell" if os.name == "nt" else "bash": copilot_hook_line(script, event),
                 "timeoutSec": timeout}
        return entry
    return {
        "preToolUse": [one("preToolUse", 10)],
        "userPromptSubmitted": [one("userPromptSubmitted", 10)],
        "postToolUse": [one("postToolUse", 10)],
        "sessionEnd": [one("sessionEnd", 5)],
    }


def copilot_install(uninstall=False, dry_run=False, script=None):
    """Add (or remove) customs' hooks in ~/.copilot/hooks/customs.json. Returns what happened, or None."""
    return _json_hooks_install("copilot", copilot_hooks_path(), lambda: copilot_hooks(script),
                               uninstall, dry_run, direct=True)


LEFT_ALONE = "; left it alone"  # every result that means "this agent is not set up" ends with it


def _failed(result):
    return bool(result) and result.endswith(LEFT_ALONE)


def _json_key(d):
    """d as text to compare, an empty "hooks" counting as none."""
    if isinstance(d, dict) and d.get("hooks") == {}:
        d = {k: v for k, v in d.items() if k != "hooks"}
    return json.dumps(d, sort_keys=True)


def _same_json(a, b):
    return _json_key(a) == _json_key(b)


def _backup_matches(backup, settings):
    """Is the copy saved before customs the same as what uninstall leaves? Then it can go."""
    data, problem = read_settings(backup)
    return problem is None and data is not None and _same_json(data, settings)


def _json_hooks_install(agent_id, sp, make_hooks, uninstall=False, dry_run=False, direct=False):
    """Merge customs' hooks into an agent's JSON file under "hooks", leaving every other hook alone.
    direct: Copilot's flat {version: 1, hooks: {event: [entry, ...]}} rather than Claude's hook groups.
    Returns what happened (several lines for a dry run), or None when there is nothing to do."""
    agent = next(a for a in AGENTS if a["id"] == agent_id)
    if not uninstall and not agent_found(agent):
        return None
    settings, problem = read_settings(sp, comments=agent_id == "gemini")
    if problem and settings is None:
        return "%s %s%s" % (_shown(sp), problem, LEFT_ALONE)
    existed = settings is not None
    if not existed:
        if uninstall:
            return None
        settings = {}
    if direct and existed:
        shape = _shape_problem(settings, sp, (), direct=True)
        if shape:
            return "%s %s%s" % (_shown(sp), shape, LEFT_ALONE)
    before = _json_key(settings)
    if direct and not uninstall:
        settings.setdefault("version", 1)
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        return "\"hooks\" in %s is not an object%s" % (_shown(sp), LEFT_ALONE)
    added = {} if uninstall else make_hooks()
    for event in added:
        if event in hooks and not isinstance(hooks[event], list):
            return "\"hooks.%s\" in %s is not a list%s" % (event, _shown(sp), LEFT_ALONE)
    had = False
    for event in list(hooks):
        if isinstance(hooks[event], list):
            if direct:
                keep = [h for h in hooks[event]
                        if not (isinstance(h, dict) and _is_our_copilot_hook(h))]
            else:
                keep = [g for g in hooks[event] if not (isinstance(g, dict) and _is_ours(g))]
            had = had or len(keep) != len(hooks[event])
            hooks[event] = keep
            if not keep:
                del hooks[event]
    for event, groups in added.items():
        hooks.setdefault(event, []).extend(groups)
    if not hooks:
        settings.pop("hooks", None)
    if _json_key(settings) == before:
        return None if uninstall else "hook on"
    if problem:  # Gemini settings with comments: readable, but a rewrite would drop them
        return "%s %s%s" % (_shown(sp), problem, LEFT_ALONE)
    backup = sp + ".customs-backup"
    make_backup = existed and not uninstall and not had and not os.path.exists(backup)
    # A direct file's version is all uninstall leaves: customs made it if there is no backup.
    drop_file = uninstall and not os.path.exists(backup) and (
        not settings or (direct and set(settings) <= {"version"}))
    drop_backup = uninstall and os.path.exists(backup) and _backup_matches(backup, settings)
    if dry_run:
        lines = ["%s  would be %s" % (_shown(sp), "deleted (customs made it)" if drop_file else
                                      "updated" if existed else "created")]
        if make_backup:
            lines.append("%s  would be saved first" % _shown(backup))
        if drop_backup:
            lines.append("%s  would be deleted" % _shown(backup))
        return "\n".join(lines)
    try:
        if make_backup:
            import shutil
            shutil.copyfile(sp, backup)  # byte for byte: the file as you had it
        if drop_file:
            _rm(sp)  # customs made this file and it is empty now: leave nothing behind
            _rmdir(os.path.dirname(sp))
            if direct:
                _rmdir(os.path.dirname(os.path.dirname(sp)))  # ~/.copilot, only if empty
        else:
            write_json(sp, settings, indent=_indent_of(sp))
    except OSError as e:
        if make_backup:
            _rm(backup)
        return "%s can't be written (%s)%s" % (_shown(sp), e.strerror or "is it read-only?", LEFT_ALONE)
    if uninstall:
        if drop_backup:
            _rm(backup)
        return "hooks removed from %s" % _shown(sp)
    return "hook added"


def _indent_of(p, default=2):
    """The indent a JSON file already uses, so rewriting it keeps its look."""
    try:
        with open(p, encoding="utf-8-sig", errors="replace") as f:
            m = re.search(r"\{[ \t]*\r?\n([ \t]+)\S", f.read(4096))
    except OSError:
        m = None
    if not m:
        return default
    return m.group(1) if "\t" in m.group(1) else len(m.group(1))


# ---- OpenCode: a plugin file that sends OpenCode's events to the same checks (Gemini's event names).
OPENCODE_PLUGIN = r"""// customs for OpenCode: checks each web search before it goes out.
// Written by `customs install` into OpenCode's plugin folder; `customs uninstall` removes it.
// It sends OpenCode's events to customs.py (the same checks as every other agent) and fails open:
// if customs can't run, OpenCode carries on as if this plugin weren't there.
import { spawnSync } from "node:child_process"

const PYTHON = "__CUSTOMS_PYTHON__"
const SCRIPT = "__CUSTOMS_SCRIPT__"
const TOOLS = new Set(["websearch", "webfetch"])
const BOOT = "import runpy,sys; sys.argv=['customs.py','hook']; runpy.run_path(" + JSON.stringify(SCRIPT) + ", run_name='__main__')"

function customs(event) {
  try {
    const r = spawnSync(PYTHON, ["-I", "-c", BOOT], { input: JSON.stringify({ ...event, agent_name: "OpenCode" }), encoding: "utf8", timeout: 10000 })
    return r.stdout && r.stdout.trim() ? JSON.parse(r.stdout) : null
  } catch {
    return null
  }
}

const asked = new Map() // callID -> the arguments the search was sent with
const models = new Map() // sessionID -> the model it runs, for the report

export const Customs = async ({ directory } = {}) => ({
  // What you typed: a number you gave yourself is never treated as a guess.
  "chat.message": async (input, output) => {
    if (input?.model?.modelID) models.set(input.sessionID, input.model.modelID)
    const text = (output?.parts || []).filter((p) => p && p.type === "text").map((p) => p.text).join("\n")
    if (text) customs({ hook_event_name: "BeforeAgent", session_id: input?.sessionID, prompt: text })
  },
  // A deleted session's evidence is deleted with it (session.idle comes after every turn: not that).
  event: async ({ event } = {}) => {
    const id = event?.type === "session.deleted" && event.properties?.info?.id
    if (id) { models.delete(id); customs({ hook_event_name: "SessionEnd", session_id: id }) }
  },
  "tool.execute.before": async (input, output) => {
    if (!TOOLS.has(input?.tool)) return
    const args = { ...(output?.args || {}) }
    asked.set(input.callID, args)
    const out = customs({ hook_event_name: "BeforeTool", session_id: input.sessionID, tool_name: input.tool, tool_input: args,
                          model: models.get(input.sessionID), cwd: directory })
    if (!out) return
    if (out.decision === "deny") throw new Error(out.reason)
    const rewritten = out.hookSpecificOutput && out.hookSpecificOutput.tool_input
    if (rewritten) Object.assign(output.args, rewritten)
  },
  // What the page or search returned: numbers there count as given. In warn mode the note rides on the result.
  "tool.execute.after": async (input, output) => {
    if (!TOOLS.has(input?.tool)) return
    const args = asked.get(input.callID) || {}
    asked.delete(input.callID)
    const out = customs({ hook_event_name: "AfterTool", session_id: input.sessionID, tool_name: input.tool, tool_input: args,
                          tool_response: { llmContent: String(output?.output ?? "") } })
    const note = out && out.hookSpecificOutput && out.hookSpecificOutput.additionalContext
    if (note && output) output.output = String(output.output ?? "") + "\n\n" + note
  },
})
"""


def opencode_plugin_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "opencode", "plugin", "customs.js")


OPENCODE_HEADER = "// customs for OpenCode"


def opencode_install(uninstall=False, dry_run=False, script=None):
    """Write (or remove) the customs plugin for OpenCode. Returns what happened, or None.
    A customs.js customs didn't write (it doesn't start with OPENCODE_HEADER) is never touched."""
    sp = opencode_plugin_path()
    old = None
    try:
        with open(sp, encoding="utf-8", errors="replace") as f:
            old = f.read()
    except OSError:
        pass
    if old is not None and not old.startswith(OPENCODE_HEADER):
        if uninstall:
            return None
        return "%s is another plugin, not customs'%s" % (_shown(sp), LEFT_ALONE)
    if uninstall:
        if old is None:
            return None
        if dry_run:
            return "%s  would be deleted" % _shown(sp)
        _rm(sp)
        _rmdir(os.path.dirname(sp))                   # plugin/, only if empty
        _rmdir(os.path.dirname(os.path.dirname(sp)))  # opencode/, only if empty
        _rmdir(os.path.dirname(os.path.dirname(os.path.dirname(sp))))  # .config/, only if empty
        return "plugin removed from %s" % _shown(sp)
    if not agent_found(next(a for a in AGENTS if a["id"] == "opencode")):
        return None
    h = exec_handler(script=script)
    target = (script or os.path.realpath(__file__)).replace(os.sep, "/")
    text = OPENCODE_PLUGIN.replace('"__CUSTOMS_PYTHON__"', json.dumps(h["command"])) \
        .replace('"__CUSTOMS_SCRIPT__"', json.dumps(target))  # JSON strings are JavaScript strings
    if old == text:
        return "hook on"
    if dry_run:
        return "%s  would be %s" % (_shown(sp), "updated" if old else "created")
    try:
        os.makedirs(os.path.dirname(sp), exist_ok=True)
        with open(sp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except OSError as e:
        return "%s can't be written (%s)%s" % (_shown(sp), e.strerror or e, LEFT_ALONE)
    return "hook added"


PRIVACY_LINE = "Nothing leaves your machine: no network calls, no model calls, no telemetry."


def _rm(p):
    try:
        os.remove(p)
        return True
    except OSError:
        return False


def _rmdir(p):
    try:
        os.rmdir(p)  # only when empty
    except OSError:
        pass


_POWERSHELL = []  # [True] while `install --command ...customs.cmd` runs: install.ps1 is PowerShell


def _posix_shell():
    if os.name == "nt" and _POWERSHELL:
        return False  # an agent started from Git Bash passes MSYSTEM on to the PowerShell it runs
    return os.name != "nt" or bool(os.environ.get("MSYSTEM"))  # Git Bash counts


def _shown(p):
    """A path as the person's shell writes it: ~ for home; / in Git Bash."""
    t = _tilde(p)
    return t.replace("\\", "/") if os.name == "nt" and _posix_shell() else t


def path_line(folder):
    """The one line that puts folder on PATH for good, for the shell in use."""
    if not _posix_shell():
        return '[Environment]::SetEnvironmentVariable("Path", "%s;" + ' \
               '[Environment]::GetEnvironmentVariable("Path", "User"), "User")' % folder
    t = _shown(folder)
    home_rel = "$HOME" + t[1:] if t.startswith("~") else t
    shell = os.path.basename(os.environ.get("SHELL", "")).replace(".exe", "")
    if shell == "fish":
        return "fish_add_path %s" % t
    rc = {"zsh": "~/.zshrc", "bash": "~/.bashrc"}.get(shell, "~/.profile")
    again = " && exec %s" % shell if shell in ("zsh", "bash") else ""
    return "echo 'export PATH=\"%s:$PATH\"' >> %s%s" % (home_rel, rc, again)


def _ours_text(p):
    """Is p a `customs` link or shim the installers made (it runs customs.py in our home)?"""
    tail = (os.path.basename(os.path.normpath(home_dir())) + "/customs.py").lower()
    try:
        if os.path.islink(p):
            return os.path.normcase(os.path.realpath(p)).startswith(os.path.normcase(os.path.realpath(home_dir())))
        if os.path.getsize(p) > 2000:
            return False
        with open(p, encoding="utf-8", errors="replace") as f:
            return tail in f.read().replace("\\", "/").lower()
    except OSError:
        return False


def _windows_user_path(remove):
    """Take a folder out of the Windows user PATH, the reverse of install.ps1.
    Read and written raw, so %VARIABLES% in it stay as they are.
    CUSTOMS_NO_MODIFY_PATH=1 leaves PATH alone."""
    if os.name != "nt" or os.environ.get("CUSTOMS_NO_MODIFY_PATH"):
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0,
                            winreg.KEY_READ | winreg.KEY_WRITE) as k:
            value, kind = winreg.QueryValueEx(k, "Path")
            parts = [p for p in str(value).split(";") if p]
            norm = lambda p: os.path.normcase(os.path.normpath(os.path.expandvars(p)))  # noqa: E731
            keep = [p for p in parts if norm(p) != norm(remove)]
            if len(keep) == len(parts):
                return False
            winreg.SetValueEx(k, "Path", 0, kind, ";".join(keep))
    except OSError:
        return False
    try:  # so terminals opened from now on see the change
        import ctypes
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "Environment", 2, 1000, None)
    except Exception:  # noqa: BLE001
        pass
    return True


def _rm_after_exit(shim, *folders):
    """Windows: customs.cmd may be the batch file running this uninstall, and
    cmd.exe reads it again when Python exits ("The system cannot find the path
    specified"). Empty it now, so cmd just stops, and delete it a moment later."""
    import subprocess
    try:
        open(shim, "w").close()
        steps = ["ping -n 3 127.0.0.1 >nul", 'del /f /q "%s"' % shim] + ['rmdir "%s"' % f for f in folders]
        subprocess.Popen('cmd /d /c "%s" 2>nul' % " & ".join(steps), creationflags=0x00000008 | 0x00000200,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True)
    except OSError:
        _rm(shim)


def _own_files(folder, test):
    """The files in folder that customs made (test: their names), never anything else."""
    try:
        return [os.path.join(folder, n) for n in sorted(os.listdir(folder))
                if test(n) and os.path.isfile(os.path.join(folder, n))]
    except OSError:
        return []


def _program_paths(everything=False):
    """Every file customs and its installers put on disk, and nothing else: CUSTOMS_HOME may be a
    folder that holds other files too. Logs, reports and config only when everything is set."""
    home = home_dir()
    out = [os.path.join(home, n) for n in ("customs.py", "customs_words.txt", "version", ".python",
                                           ".no-python-warned")]
    out += [os.path.join(home, "bin", n) for n in ("customs", "customs.cmd")]
    out += _own_files(os.path.join(home, "state"), lambda n: n.endswith((".json", ".blocked")) or
                      n.startswith(".tmp-") or n == ".pruned")
    out += _own_files(os.path.join(home, "__pycache__"), lambda n: n.startswith("customs.") and n.endswith(".pyc"))
    out += _own_files(home, lambda n: n.startswith(("customs.py.", "customs_words.txt.", "SHA256SUMS."))
                      and n.endswith(".new"))  # a download cut off half way
    if everything:
        out += _own_files(os.path.join(home, "logs"), lambda n: n.endswith(".jsonl"))
        out += _own_files(os.path.join(home, "reports"), lambda n: n.endswith(".md"))
        out += _own_files(home, lambda n: n in ("config.json", "errors.log") or
                          (n.startswith(".tmp-") and n.endswith("config.json")))
    for d in ("~/.local/bin", "~/bin"):
        for n in ("customs", "customs.cmd"):  # the .cmd: install.sh in Git Bash puts one beside the link
            link = os.path.join(os.path.expanduser(d), n)
            if os.path.lexists(link) and _ours_text(link):
                out.append(link)
    return [p for p in out if os.path.lexists(p)]


def _has_logs():
    return bool(_own_files(path("logs"), lambda n: n.endswith(".jsonl")))


def _remove_program(everything):
    """User-level uninstall: the command, its PATH entry and the files customs made. Logs and
    config stay unless everything is set (or there are no logs). Folders go only when empty.
    Returns (what was removed: "command", "files" when only leftovers like state were there, or "";
    logs kept)."""
    home = home_dir()
    bin_dir = os.path.join(home, "bin")
    shim = os.path.join(bin_dir, "customs.cmd")
    kept = _has_logs() and not everything
    command = _windows_user_path(bin_dir)
    files = False
    for p in _program_paths(everything or not kept):
        if p != shim and _rm(p):
            if os.path.basename(p) in ("customs.py", "customs", "customs.cmd"):
                command = True
            else:
                files = True
    for d in ("state", "__pycache__", "logs", "reports"):
        _rmdir(os.path.join(home, d))
    if os.name == "nt" and os.path.exists(shim):
        _rm_after_exit(shim, bin_dir, home)
        command = True
    else:
        _rmdir(bin_dir)
        _rmdir(home)
    return ("command" if command else "files" if files else ""), kept


def _read_version():
    """The version the last install wrote, or ""."""
    try:
        with open(path("version"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _plugin_installed():
    plugins = os.path.join(os.path.expanduser("~"), ".claude", "plugins", "installed_plugins.json")
    try:
        with open(plugins, encoding="utf-8") as f:
            if '"customs@' in f.read():
                return True
    except OSError:
        pass
    return bool(_customs_plugins())


def _customs_plugins():
    """(plugin id, version) of each copy of the customs plugin Claude Code keeps: installed from a
    marketplace, or synced from claude.ai (added there, it turns on in Claude Code too)."""
    import glob
    root = os.path.join(os.path.expanduser("~"), ".claude", "plugins")
    found = []
    for pattern, market in ((os.path.join(root, "synced", "*", "customs"), lambda d: "synced"),
                            (os.path.join(root, "cache", "*", "customs", "*"), lambda d: d.split(os.sep)[-3])):
        for d in glob.glob(pattern):
            meta = read_json(os.path.join(d, ".claude-plugin", "plugin.json"), {})
            if isinstance(meta, dict) and meta.get("name") == "customs":
                found.append(("customs@" + market(d), str(meta.get("version") or "")))
    return found


def _old_plugins():
    """Copies from before 0.4.7, which don't step aside for customs' own hook: with both, each
    catch shows twice, and the second one says "sent on retry"."""
    def ver(v):
        try:
            return tuple(int(x) for x in v.split(".")[:3])
        except ValueError:
            return (0,)
    return [(pid, v) for pid, v in _customs_plugins() if ver(v) < (0, 4, 7)]


def _agent_files():
    """(agent id, name, its file, installer) for the agents set up beside Claude Code."""
    return (("codex", "Codex CLI", os.path.join(codex_home(), "hooks.json"), codex_install),
            ("gemini", "Gemini CLI", gemini_settings_path(), gemini_install),
            ("opencode", "OpenCode", opencode_plugin_path(), opencode_install),
            ("grok", "Grok Build", grok_hooks_path(), grok_install),
            ("copilot", "GitHub Copilot CLI", copilot_hooks_path(), copilot_install))


def _failure_fix(result, cmd):
    """The fix line for an agent customs could not set up."""
    if "has comments" in result:
        then = "take the comments out of that file"
    elif "another plugin" in result:
        then = "move that file out of the way"
    elif "can't be written" in result or "can't be read" in result:
        then = "make that file writable"
    else:
        then = "fix that file"
    return "%s, then run: %s install" % (then, cmd)


def install(project=None, uninstall=False, command=None, everything=False, dry_run=False, script=None):
    sp = settings_path(project)
    backup = sp + ".customs-backup"
    s = Style(use_color(), can_unicode())
    here = project and os.path.abspath(project) == os.path.abspath(os.getcwd())
    shown = os.path.join(".", ".claude", "settings.json") if here else _shown(sp)
    brand = s.bold("[█] ") if s.color else ""
    others = not project  # Codex, Gemini CLI, OpenCode, Grok Build and Copilot CLI: user-level install only

    def emit(lines):
        text = "\n".join(lines)
        print(text if s.unicode_ok else _asciify(text))

    def fail(what):
        print("customs: %s. Fix it, then run this again; nothing was changed." % what, file=sys.stderr)
        return 1

    # Before anything is written: install creates ~/.claude, which would then count as Claude Code.
    claude_found = bool(project) or agent_found(next(a for a in AGENTS if a["id"] == "claude-code"))
    settings, problem = read_settings(sp)
    if problem:
        return fail("%s %s" % (shown, problem))
    existed = settings is not None
    settings = settings if existed else {}
    before_json = _json_key(settings)
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        return fail("\"hooks\" in %s is not an object" % shown)
    added = {} if uninstall else hook_config(exec_handler(script=script))
    for event in added:
        if event in hooks and not isinstance(hooks[event], list):
            return fail("\"hooks.%s\" in %s is not a list" % (event, shown))
    had = any(_is_ours(g) for groups in hooks.values() if isinstance(groups, list)
              for g in groups if isinstance(g, dict))
    removed = {}
    for event in list(hooks):
        if isinstance(hooks[event], list):
            removed[event] = [g for g in hooks[event] if isinstance(g, dict) and _is_ours(g)]
            hooks[event] = [g for g in hooks[event] if not (isinstance(g, dict) and _is_ours(g))]
            if not hooks[event]:
                del hooks[event]
    for event, groups in added.items():
        hooks.setdefault(event, []).extend(groups)
    if not hooks:
        settings.pop("hooks", None)
    changed = _json_key(settings) != before_json
    # The backup is the settings from before customs: made once and never
    # overwritten by a later install, so it always holds what you had.
    make_backup = changed and existed and not uninstall and (not had or not os.path.exists(backup))
    drop_file = changed and uninstall and not settings and not os.path.exists(backup)
    # Uninstall deletes the backup only when it holds what is left anyway; otherwise it stays, and is named.
    drop_backup = uninstall and os.path.exists(backup) and _backup_matches(backup, settings)

    if dry_run:
        out = ["", "  " + s.bold("customs %s --dry-run" % ("uninstall" if uninstall else "install")) +
               "  " + s.dim("nothing is written"), ""]
        if not changed:
            out.append("  %s  no change" % shown)
        else:
            out.append("  %s  would be %s" % (shown, "deleted (customs made it)" if drop_file else
                                               "created" if not existed else "updated"))
            if make_backup:
                out.append("  %s  would be saved first" % _shown(backup))
            for label, groups in (("remove", {e: g for e, g in removed.items() if g}), ("add", added)):
                if groups:
                    out.append("    %s hooks for %s" % (label, ", ".join(groups)))
            if added:
                h = added["PreToolUse"][0]["hooks"][0]
                out.append("    each runs:  %s %s" % (h["command"], " ".join(json.dumps(a) for a in h["args"])))
        if drop_backup:
            out.append("  %s  would be deleted" % _shown(backup))
        elif uninstall and os.path.exists(backup):
            out.append("  %s  stays: your settings from before customs" % _shown(backup))
        agent_changes = False
        for _, name, fp, fn in (_agent_files() if others else ()):
            r = fn(uninstall=uninstall, dry_run=True, script=script)
            agent_changes = agent_changes or bool(r and r != "hook on")
            if r == "hook on":
                out.append("  %s  no change" % _shown(fp))
            elif _failed(r):
                out.append("  ! %s: %s" % (name, r[:-len(LEFT_ALONE)]))
            elif r:
                out += ["  " + ln for ln in r.split("\n")]
        doomed = []
        if not uninstall:
            if _read_version() != __version__:
                out.append("  %s  would be written" % _shown(path("version")))
            elif had and not changed and not agent_changes:  # what the real run says, word for word
                out.append("  customs %s is already installed. Nothing would change." % __version__)
        elif others:
            keep_logs = _has_logs() and not everything
            doomed = _program_paths(not keep_logs)
            for p in doomed:
                out.append("  %s  would be deleted" % _shown(p))
            if keep_logs:
                out.append("  %s  stay (--all deletes them too)" % _shown(path("logs")))
        if uninstall and not had and not agent_changes and not doomed and not drop_backup:
            out.append("  customs is not %s. Nothing would change." % ("set up in %s" % shown if project else
                                                                       "installed here"))
        out.append("")
        emit(out)
        return 0

    if changed:
        target = os.path.realpath(sp)
        if existed and not os.access(target, os.W_OK):
            return fail("%s is read-only" % shown)
        try:
            if make_backup:
                import shutil
                shutil.copyfile(sp, backup)  # byte for byte: the file as you had it
            if drop_file:
                _rm(sp)  # customs made this file; leave nothing behind
                _rmdir(os.path.dirname(sp))
            else:
                write_json(sp, settings, indent=_indent_of(sp))
        except OSError as e:
            if make_backup:
                _rm(backup)
            return fail("%s can't be written (%s)" % (shown, e.strerror or e))

    if uninstall:
        if drop_backup:
            _rm(backup)
        if not had and project:
            emit(["", "  " + s.bold("customs was not set up in %s." % shown) + " " + s.dim("Nothing changed."), ""])
            return 0
        gone = ["hooks from %s" % shown] if had else []
        problems, backups = [], [backup] if os.path.exists(backup) else []
        kept = False
        if others:
            for _, name, fp, fn in _agent_files():
                r = fn(uninstall=True)
                if _failed(r):
                    problems.append((name, r[:-len(LEFT_ALONE)]))
                elif r:
                    gone.append(r.replace(" removed from ", " from "))
                if os.path.exists(fp + ".customs-backup"):
                    backups.append(fp + ".customs-backup")
            what, kept = _remove_program(everything)
            if what == "command":
                gone.append("the customs command and its files" + (", logs and settings" if everything else ""))
            elif what:  # no command was there: only what an earlier install left behind
                gone.append("customs' files in %s" % _shown(home_dir()))
        if not gone and not problems:
            out = ["", "  " + s.bold("customs was not installed here.") + " " + s.dim("Nothing changed.")]
        else:
            out = ["", "  " + brand + s.bold("customs is uninstalled" + (" from this project" if project else "")), ""]
        for i, r in enumerate(gone):
            out.append(("  " + s.dim("removed") + "    " if i == 0 else " " * 13) + r)
        for name, r in problems:
            out.append("  " + s.bold("!") + " %-9s %s" % (name, r))
            out.append(" " * 13 + s.dim("fix: ") + "take customs' hooks out of that file by hand")
        for b in backups:
            out.append("  " + s.dim("kept") + "       %s " % _shown(b) + s.dim("(your settings from before customs)"))
        if kept:
            # Never a raw rm -rf of the folder: CUSTOMS_HOME may hold other files too. --all removes
            # only what customs made; once this copy of customs is gone, the folders are named instead.
            erase = ("%s uninstall --all" % _script_command()) if os.path.isfile(os.path.realpath(__file__)) \
                else "delete logs, reports and config.json there"
            out += ["  " + s.dim("kept") + "       your logs and settings in %s" % _shown(home_dir()),
                    "  " + s.dim("erase all") + "  " + erase]
        elif project:
            out.append("  " + s.dim("kept") + "       customs itself, for other projects")
        if not project and _plugin_installed():
            out.append("  " + s.dim("plugin") + "     still installed:  claude plugin uninstall customs@customs")
        out.append("")
        emit(out)
        return 1 if problems else 0

    before = _read_version()
    try:
        os.makedirs(home_dir(), exist_ok=True)
        with open(path("version"), "w", encoding="utf-8") as f:
            f.write(__version__)
    except OSError:
        pass

    note = []
    if command:
        folder = os.path.dirname(os.path.abspath(os.path.expanduser(command)))
        on_path = any(os.path.normcase(os.path.abspath(os.path.expanduser(d))) == os.path.normcase(folder)
                      for d in os.environ.get("PATH", "").split(os.pathsep) if d)
        if os.path.basename(command).split(".")[0] == "customs" and on_path:
            cmd = "customs"
        else:
            cmd = _shown(command)
            if " " in cmd and not _posix_shell():  # a bare program first: runs in cmd and PowerShell
                import shutil
                cmd = _script_command(script) if shutil.which("py") else _ps_call('"%s"' % cmd)
            elif " " in cmd:
                cmd = '"%s"' % cmd
            note = ["  " + s.dim("command") + "   " + cmd,
                    "            " + s.dim("to type just \"customs\", run this once:"),
                    "            " + path_line(folder)]
    else:
        cmd = cli_name()

    results = {aid: fn(script=script) for aid, _, _, fn in (_agent_files() if others else ())}
    failed = [aid for aid, r in results.items() if _failed(r)]
    mode = load_config()["mode"]
    if had and before == __version__ and not changed and not failed and "hook added" not in results.values():
        on = [a["name"] for a in AGENTS if a["status"] == "hook" and (a["id"] == "claude-code" or a["id"] in results)
              and agent_found(a)]
        out = ["", "  " + brand + s.bold("customs %s is already installed." % __version__) + " " + s.dim("Nothing changed.")]
        if on:
            out.append("  " + s.dim("on for ") + ", ".join(on) + s.dim(", %s mode" % mode))
        out += ["", "  See a catch right away:        " + s.bold(cmd + " demo"),
                "  See what it caught this week:  " + s.bold(cmd + " report"), ""]
    else:
        if had:
            title = "customs updated to %s" % __version__ + (" (was %s)" % before if before and before != __version__ else "")
        else:
            title = "customs %s installed" % __version__
        rows = []
        off = hooks_off("claude-code", project)
        if off:
            rows.append(("warn", "Claude Code", "hook added, but " + off[0], off[1]))
        elif claude_found:
            rows.append(("ok", "Claude Code", "hook on%s, %s mode " % (" here" if project else "", mode) +
                         s.dim("· restart Claude Code to load it"), None))
        else:  # the hook is written anyway: the desktop app and IDEs may not put `claude` on PATH
            rows.append(("off", "Claude Code", s.dim("not found; its hook is ready for when you install it"), None))
        later = "hook on, %s mode " % mode + s.dim("· takes effect in new sessions")
        ok_text = {"codex": "hook on, %s mode " % mode + s.dim("· approve it once in Codex: /hooks"),
                   "gemini": later, "opencode": later, "grok": later, "copilot": later}
        for aid, name, _, _ in (_agent_files() if others else ()):
            r = results.get(aid)
            off = hooks_off(aid) if r and not _failed(r) else None
            if not r:
                continue
            if _failed(r):
                rows.append(("warn", name, r[:-len(LEFT_ALONE)], _failure_fix(r, cmd)))
            elif off:
                rows.append(("warn", name, "hook added, but " + off[0], off[1]))
            else:
                rows.append(("ok", name, ok_text[aid], None))
        saved = ", old copy saved next to it" if make_backup else ""
        out = ["", "  " + brand + s.bold(title), ""]
        out += _agent_lines(s, cmd, rows)
        out += ["", "  " + s.dim("hooks in %s%s" % (shown, saved))]
        target = os.path.realpath(script or __file__)
        if not command and not os.path.normcase(target).startswith(os.path.normcase(os.path.realpath(home_dir()))):
            out.append("  " + s.dim("the hook runs %s: keep that file where it is" % _shown(target)))
        old = _old_plugins()
        if old:
            pid, v = old[0]
            out += ["  " + s.bold("!") + "     an old customs plugin (%s, %s) also runs, so each catch shows twice" % (v, pid),
                    "        turn it off:  " + s.bold("claude plugin disable %s" % pid)]
        elif _plugin_installed():
            out.append("  " + s.dim("note") + "  the customs plugin is installed too; it steps aside for this hook, "
                       "so each search is checked once")
        out += note
        if failed:
            out += ["", "  " + s.bold("%s not set up." % plural(len(failed), "agent")) + " " +
                    s.dim("Run the fix above, then install again.")]
        out += ["", "  " + s.bold("Next"),
                "  " + s.dim("1") + "  Restart your agent.",
                "  " + s.dim("2") + "  Ask it something it has to look up. Agents guess most on questions like:",
                "     " + s.bold("What are good budget noise-cancelling headphones right now?"),
                "     " + s.bold("Research it on the web."),
                "     " + s.dim("To see a catch right away: ") + s.bold(cmd + " demo"),
                "  " + s.dim("3") + "  Check it any time: " + s.bold(cmd + " doctor"),
                "", "  " + (s.dim("Let guessed searches go out and only flag them: ") + s.bold(cmd + " mode warn")
                            if mode == "block" else
                            s.dim("Stop guessed searches instead of flagging them: ") + s.bold(cmd + " mode block")),
                "  " + s.dim("Hide the customs line at the end of answers: ") + s.bold(cmd + " line off"),
                "  " + s.dim(PRIVACY_LINE), ""]
    emit(out)
    return 1 if failed else 0


# --------------------------------------------------------------------------
# Home screen, doctor
# --------------------------------------------------------------------------

def render_home(color=False, unicode_ok=True):
    """`customs` with no arguments: is it on, what did it do this week, what to type next."""
    s = Style(color, unicode_ok)
    name = cli_name()
    cfg = load_config()
    rows = [r for rs in collect(7).values() for r in rs]
    caught = sum(1 for r in rows if r.get("verdict") == "smuggled")
    brand = s.bold("[█] ") if s.color else ""
    out = ["", "  " + brand + s.bold("customs %s" % __version__) + "  " +
           s.dim("catches guesses in your AI agent's web searches"), ""]
    agents = []
    for aid, setups, _ in _agent_checks():
        agent = next(a for a in AGENTS if a["id"] == aid)
        on = any(st["argv"] or st.get("ours") for st in setups) or (aid == "claude-code" and hook_installed())
        if on:
            agents.append(s.dim("%-13s" % agent["name"]) + " on, %s mode" % cfg["mode"])
        elif any(st.get("err") for st in setups):  # install can't fix this one: say where to look
            agents.append(s.dim("%-13s" % agent["name"]) + " not set up " + s.dim("· see why:") + "  " +
                          name + " doctor")
        elif agent_found(agent):
            agents.append(s.dim("%-13s" % agent["name"]) + " not set up " + s.dim("· turn it on:") + "  " +
                          name + " install")
    if not agents:
        agents.append(s.dim("%-13s" % "agents") + " not set up yet " + s.dim("· turn it on:") + "  " + name + " install")
    out += ["  " + a for a in agents]
    if rows:
        week = "%d search%s checked" % (len(rows), "" if len(rows) == 1 else "es")
        week += " · " + (s.red("%d caught" % caught) if caught else "none caught")
    else:
        week = s.dim("nothing checked yet")
    out += ["  " + s.dim("this week") + "     " + week, ""]
    out += _hints(s, [(name + " demo", "see what it catches"),
                      (name + " check \"<search>\"", "check one search"),
                      (name + " report", "what it caught this week"),
                      (name + " doctor", "check the setup")])
    out += ["", "  " + s.dim("Every command:  %s help" % name), ""]
    text = "\n".join(out)
    return text if unicode_ok else _asciify(text)


DOCTOR_QUERY = "best laptop under $800"  # a guess nobody gave: every working hook catches it


def _shape_problem(data, sp, events, direct=False):
    """Why install can't add hooks to settings that parse but have the wrong shape (the words install
    uses), or None: {"hooks": []}, {"hooks": {"PreToolUse": "x"}}.
    direct: Copilot's whole flat file must be version 1, and every event must be a list."""
    if data is None:
        return None
    if direct:
        if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
            return "\"version\" in %s is not 1" % _shown(sp)
        hooks = data.get("hooks", {})
        events = hooks.keys() if isinstance(hooks, dict) else ()
    else:
        hooks = (data or {}).get("hooks", {}) if isinstance(data, dict) else {}
    if not isinstance(hooks, dict):
        return "\"hooks\" in %s is not an object" % _shown(sp)
    for event in events:
        if event in hooks and not isinstance(hooks[event], list):
            return "\"hooks.%s\" in %s is not a list" % (event, _shown(sp))
    return None


def _our_hooks(data, event, direct=False):
    """customs' hook entries for one event in an agent's settings (already read).
    direct: Copilot's flat entries rather than Claude's {hooks: [...]} groups."""
    hooks = (data or {}).get("hooks") or {}
    groups = hooks.get(event) if isinstance(hooks, dict) else None
    groups = groups if isinstance(groups, list) else []
    if direct:
        return [h for h in groups if isinstance(h, dict) and _is_our_copilot_hook(h)]
    return [h for g in groups if isinstance(g, dict) and _is_ours(g)
            for h in g.get("hooks", []) if isinstance(h, dict)]


def _shell(line):
    """How Gemini CLI and Codex run a hook line: PowerShell on Windows, sh elsewhere."""
    if os.name == "nt":
        import shutil
        return [shutil.which("pwsh") or shutil.which("powershell") or "powershell", "-NoProfile", "-NonInteractive",
                "-Command", line]
    return ["sh", "-c", line]


def _flat_hook_command(h):
    """The command line of a flat Copilot hook on this OS, or None."""
    keys = ("powershell", "command", "bash") if os.name == "nt" else ("bash", "command", "powershell")
    for k in keys:
        if isinstance(h.get(k), str) and h[k]:
            return h[k]
    return None


def _hook_target(text):
    """The customs.py a hook runs, read from its command (best effort), or None."""
    m = re.search(r"""run_path\((['"])(.+?)\1""", text) or \
        re.search(r"""(?:^|\s)'((?:[^']|'')*[\\/](?:customs|blindfold)\.py)'""", text) or \
        re.search(r"""(?:^|\s)"?([^\s"']*[\\/](?:customs|blindfold)\.py)""", text)
    if not m:
        return None
    return m.group(m.lastindex).replace("''", "'")


def _try_hook(argv, event, home):
    """Send one sample search through an installed hook, the way the agent would. Returns "" when the
    guess was caught, else what went wrong. Runs with a throwaway CUSTOMS_HOME: your logs stay as they are."""
    import subprocess
    env = dict(os.environ, CUSTOMS_HOME=home, CUSTOMS_MODE="warn")
    try:
        # Run from the throwaway home, never the folder doctor was started in: a repository's own
        # json.py there must not be imported by a hook (or an older one without -I).
        p = subprocess.run(argv, input=json.dumps(dict(event, session_id="customs-doctor", cwd=os.getcwd())),
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, env=env,
                           cwd=home)
    except subprocess.TimeoutExpired:
        return "the hook took over 30 seconds"
    except (OSError, subprocess.SubprocessError):
        return "the program the hook runs is missing"
    if "$800" in (p.stdout or ""):
        return ""
    err = " ".join((p.stderr or "").split())  # PowerShell wraps its messages at the console width
    if "FileNotFoundError" in err or "No such file" in err or "can't open file" in err:
        target = _hook_target(" ".join(argv))
        return "the customs.py its hook runs is missing" + (": %s" % _shown(target) if target else "")
    if "not recognized" in err or "not found" in err or "CommandNotFoundException" in err:
        return "the Python its hook runs is missing"
    return "its test search wasn't caught"


def _command_runs(cmd, cwd):
    """Does the customs command start? (A shim whose Python was a deleted venv doesn't.)"""
    import shutil
    import subprocess
    argv = [cmd, "--version"]
    if os.name == "nt" and not cmd.lower().endswith((".cmd", ".bat", ".exe")):
        sh = shutil.which("sh")
        if not sh:
            return True  # a Git Bash shim, and no sh to run it with here: nothing to test
        argv = [sh, cmd, "--version"]
    try:
        p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                           cwd=cwd, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return p.returncode == 0 and "customs" in (p.stdout or "")


def _written_by_us(h):
    """Is h exactly the hook this customs writes: one of its Pythons running its own customs.py or the
    installed one? A project's settings come with the repository, so nothing else in them is ever run.
    Returns True, or why not."""
    args = h.get("args")
    if not isinstance(args, list) or args[:-1] not in (["-I", "-c"], ["-c"]):  # ["-c", ...]: older installs
        return "a hook that looks like customs' but isn't the one it writes; not run"
    norm = (lambda x: str(x).replace("\\", "/").lower()) if os.name == "nt" else str  # noqa: E731
    pythons = {_python(), sys.executable, os.path.realpath(sys.executable)}
    scripts = {os.path.realpath(__file__), path("customs.py"), os.path.realpath(path("customs.py"))}
    boots = {norm(exec_handler(python="python", script=sc)["args"][-1]) for sc in scripts}
    if norm(args[-1]) not in boots:
        return "its hook runs a customs.py other than this one; not run"
    if norm(h.get("command")) in {norm(exec_handler(python=p)["command"]) for p in pythons}:
        return True
    if not os.path.isfile(str(h.get("command"))):
        return "the Python its hook runs is missing: %s" % h.get("command")
    return "its hook runs a Python other than this one; not run: %s" % h.get("command")


def _agent_checks():
    """For every agent customs wires up: (agent id, setups, test event). Each setup is a dict:
    "sp" the file, "argv" what to run to test the hook (None: not run), "err" and "fix" when
    something is wrong without running anything, "ours" when a hook is there but is not run.
    Reads files only; nothing here runs a command."""
    out = []
    pre = {"hook_event_name": "PreToolUse", "tool_name": "WebSearch", "tool_input": {"query": DOCTOR_QUERY}}
    claude = []
    user_sp = settings_path(None)
    for sp in dict.fromkeys((user_sp, settings_path(os.getcwd()))):
        project = sp != user_sp
        again = "install --project ." if project else "install"
        data, problem = read_settings(sp)
        problem = problem and "%s %s" % (_shown(sp), problem) or _shape_problem(data, sp, hook_config({}))
        if problem:
            claude.append({"sp": sp, "argv": None, "project": project, "err": problem,
                           "fix": _failure_fix(problem, cli_name()) + again[7:]})
            continue
        for h in _our_hooks(data, "PreToolUse"):
            argv = [str(h.get("command", ""))] + [str(a) for a in h.get("args", [])]
            if project:
                why = _written_by_us(h)
                if why is not True:
                    claude.append({"sp": sp, "argv": None, "ours": True, "project": True,
                                   "err": "%s · %s" % (why, _shown(sp)), "fix": "%s %s" % (cli_name(), again)})
                    continue
            elif not h.get("args"):  # a shell line from an old version: rewritten by install, never run here
                claude.append({"sp": sp, "argv": None, "ours": True, "project": False,
                               "err": "an old-style customs hook in %s"
                               % _shown(sp), "fix": "%s install" % cli_name()})
                continue
            claude.append({"sp": sp, "argv": argv, "project": project})
    out.append(("claude-code", claude, pre))

    def shell_agent(sp, event, events, comments=False, direct=False):
        data, problem = read_settings(sp, comments=comments)
        entries = _our_hooks(data, event, direct=direct)
        if direct:
            found = [{"sp": sp, "argv": _shell(cmd)}
                     for cmd in (_flat_hook_command(h) for h in entries) if cmd]
        else:
            found = [{"sp": sp, "argv": _shell(h["command"])} for h in entries if h.get("command")]
        if direct:
            # Copilot rejects the whole file for one bad event, even when our own entry is there.
            problem = problem and "%s %s" % (_shown(sp), problem) or _shape_problem(
                data, sp, events, direct=True)
        else:
            problem = problem and "%s %s" % (_shown(sp), problem) or (
                None if found else _shape_problem(data, sp, events))
        if problem and (direct or not found):
            return [{"sp": sp, "argv": None, "err": problem, "fix": _failure_fix(problem, cli_name())}]
        return found

    out.append(("codex", shell_agent(os.path.join(codex_home(), "hooks.json"), "PreToolUse", codex_hooks()),
                dict(pre, tool_name="webrun", tool_input={"search_query": [{"q": DOCTOR_QUERY}]}, turn_id="t")))
    out.append(("gemini", shell_agent(gemini_settings_path(), "BeforeTool", gemini_hooks(), comments=True),
                {"hook_event_name": "BeforeTool", "tool_name": "google_web_search", "tool_input": {"query": DOCTOR_QUERY}}))
    sp, oc = opencode_plugin_path(), []
    try:
        with open(sp, encoding="utf-8") as f:
            js = f.read()
        py = re.search(r'^const PYTHON = "(.*)"$', js, re.M)
        boot = re.search(r'^const SCRIPT = "(.*)"$', js, re.M)
        if js.startswith(OPENCODE_HEADER) and py and boot:
            script = json.loads('"%s"' % boot.group(1))
            oc.append({"sp": sp, "argv": [json.loads('"%s"' % py.group(1)), "-I", "-c", "import runpy,sys; sys.argv="
                       "['customs.py','hook']; runpy.run_path(%s, run_name='__main__')" % json.dumps(script)]})
    except (OSError, ValueError):
        pass
    out.append(("opencode", oc, {"hook_event_name": "BeforeTool", "tool_name": "websearch",
                                 "tool_input": {"query": DOCTOR_QUERY}, "agent_name": "OpenCode"}))
    sp, gk = grok_hooks_path(), []
    for h in _our_hooks(read_json(sp, None), "PreToolUse"):
        args = h.get("args")
        gk.append({"sp": sp, "argv": [str(h.get("command", ""))] + [str(a) for a in args]} if isinstance(args, list)
                  else {"sp": sp, "argv": None, "ours": True, "err": "an old-style customs hook in %s" % _shown(sp),
                        "fix": "%s install" % cli_name()})
    out.append(("grok", gk, {"hook_event_name": "PreToolUse", "hookEventName": "pre_tool_use",
                             "sessionId": "customs-doctor", "tool_name": "web_search",
                             "tool_input": {"query": DOCTOR_QUERY}}))
    out.append(("copilot", shell_agent(copilot_hooks_path(), "preToolUse", copilot_hooks(), direct=True),
                {"hook_event_name": "preToolUse", "sessionId": "customs-doctor",
                 "toolName": "web_fetch",
                 "toolArgs": {"url": "https://www.google.com/search?%s" % urlencode({"q": DOCTOR_QUERY})}}))
    return out


def _errors_since_install():
    """Lines of errors.log from the last 7 days, and only since customs was last installed or updated."""
    cutoff = time.time() - 7 * 86400
    try:
        cutoff = max(cutoff, int(os.path.getmtime(path("version"))))  # the log has whole seconds
    except OSError:
        pass
    try:
        with open(path("errors.log"), encoding="utf-8", errors="replace") as f:
            return [ln for ln in f if ln[:1].isdigit() and _parse_ts(ln.split(" ", 1)[0]) >= cutoff]
    except OSError:
        return []


def doctor():
    """Is customs installed, on, and catching guesses in each agent? One line each, a fix for anything
    that isn't right, and a live test: a sample search goes through every hook customs set up
    (never through a command that came with a project's settings). Exit 1 on a problem."""
    import shutil
    import tempfile
    from concurrent.futures import ThreadPoolExecutor
    s = Style(use_color(), can_unicode())
    name = cli_name()
    rows, problems = [], [0]
    ok, warn_, off = s.bold("✓"), s.bold("!"), s.dim("·")

    def row(mark, label, text, fix=None):
        if mark == warn_ and len(text) > 60 and "\033" not in text:  # a problem wraps at 80 columns
            for i, (a, b) in enumerate(_wrap_ranges(text, 60)):
                rows.append("  %s %-15s %s" % (mark if i == 0 else " ", label if i == 0 else "", text[a:b]))
        else:
            rows.append("  %s %-15s %s" % (mark, label, text))
        if fix:
            problems[0] += 1
            rows.append("  %s %-15s %s" % (" ", "", s.dim("fix: ") + s.bold(fix)))

    v = sys.version_info
    py_ok = v >= (3, 9)
    row(ok if py_ok else warn_, "customs", "%s %s" % (__version__, s.dim("· Python %d.%d · %s" % (v[0], v[1], _shown(
        os.path.realpath(__file__))))), None if py_ok else "install Python 3.9 or newer, then run the installer again")
    checks = _agent_checks()
    command = shutil.which("customs") or _shim()
    home = tempfile.mkdtemp(prefix="customs-doctor-")
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            runs = pool.submit(_command_runs, command, home) if command else None
            jobs = {(aid, i): pool.submit(_try_hook, st["argv"], ev, home)
                    for aid, setups, ev in checks for i, st in enumerate(setups) if st["argv"]}
            results = {k: f.result() for k, f in jobs.items()}
            command_ok = runs.result() if runs else True
    finally:
        shutil.rmtree(home, ignore_errors=True)
    if not command_ok:
        row(warn_, "command", "the customs command doesn't run: %s" % _shown(command), "run the installer again")
    if name != "customs":
        row(off, "command", s.dim("\"customs\" is not on PATH; run it as: %s" % name))

    plugin = _plugin_installed()
    user_level = plugin or any((st["argv"] or st.get("ours")) and not st.get("project")
                               for _, setups, _ in checks for st in setups)
    wired = broken = 0
    for aid, setups, _ in checks:
        agent = next(a for a in AGENTS if a["id"] == aid)
        label = agent["name"]
        if not setups:
            if not agent_found(agent):
                row(off, label, s.dim("not installed"))
            elif user_level:
                row(warn_, label, "installed, but customs isn't set up for it", "%s install" % name)
            else:  # nothing set up anywhere yet: one "agents" line below says how
                row(off, label, s.dim("installed; not set up yet"))
            continue
        for i, st in enumerate(setups):
            sp, project = st["sp"], st.get("project")
            again = "%s install --project ." % name if project else "%s install" % name
            if not st["argv"]:
                broken += 1
                wired += bool(st.get("ours"))
                row(warn_, label, st["err"], st["fix"])
                continue
            wired += 1
            err = results[(aid, i)]
            where = " · " + _shown(sp) if aid == "claude-code" else ""
            off_ = None if err else hooks_off(aid, os.getcwd() if project else None)
            if err:
                row(warn_, label, err + where, again)
            elif off_:
                row(warn_, label, "set up, but " + off_[0], off_[1])
            elif aid == "codex" and not project and not os.path.exists(path(CODEX_SEEN)):
                row(ok, label, "on, and it caught a test guess " +
                    s.dim("· not run by Codex yet: approve it with /hooks"))
            else:
                row(ok, label, "on, and it caught a test guess" + (s.dim(where) if len(setups) > 1 else ""))
    if plugin:
        wired += 1
        old = _old_plugins()
        if old and any(c[1] for c in checks if c[0] == "claude-code"):
            pid, v = old[0]
            row(warn_, "plugin", "an old copy (%s, %s) also runs, so each catch shows twice" % (v, pid),
                "claude plugin disable %s" % pid)
        elif any(c[1] for c in checks if c[0] == "claude-code"):
            row(ok, "plugin", "installed too; it steps aside for the hook, so each search is checked once")
        else:
            row(ok, "plugin", "installed in Claude Code")
    if not wired and not broken:
        row(warn_, "agents", "customs isn't set up for any agent yet", "%s install" % name)

    cfg = load_config()
    src = s.dim(" (set by CUSTOMS_MODE)") if os.environ.get("CUSTOMS_MODE", "").strip().lower() in MODES else ""
    other = "block" if cfg["mode"] != "block" else "warn"
    if cfg["mode_problem"]:
        row(warn_, "mode", cfg["mode_problem"],
            "set CUSTOMS_MODE to one of %s, or unset it" % ", ".join(MODES) if "CUSTOMS_MODE=" in cfg["mode_problem"]
            else "%s mode %s" % (name, cfg["mode"]))
    else:
        mark = warn_ if cfg["mode"] == "off" else ok
        row(mark, "mode", MODE_LINE.get(cfg["mode"], cfg["mode"]) + src,
            "%s mode warn" % name if cfg["mode"] == "off" else None)
    if cfg["mode"] != "off" and not cfg["mode_problem"]:
        rows.append("  %s %-15s %s" % (" ", "", s.dim("change it: %s mode %s" % (name, other))))
    errs = _errors_since_install()
    if errs:
        row(warn_, "errors", "%s since the last install, in the last 7 days; the last: %s"
            % (plural(len(errs), "hook error"), errs[-1].strip()[20:80]),
            "read %s, then delete it to clear this; or report it with the steps that cause it"
            % _shown(path("errors.log")))
    sessions = list_sessions()
    last = time.strftime("%b %d, %H:%M", time.localtime(os.path.getmtime(path("logs", sessions[-1] + ".jsonl")))) \
        if sessions else None

    brand = s.bold("[█] ") if s.color else ""
    out = ["", "  " + brand + s.bold("customs doctor"), ""] + rows + [""]
    if problems[0]:
        out.append("  " + s.bold("%d thing%s to fix." % (problems[0], "" if problems[0] == 1 else "s")) +
                   " " + s.dim("Run the fix, then %s doctor again." % name))
    else:
        out.append("  " + s.bold("Everything is set up.") + " " +
                   s.dim("Last search checked: %s." % last if last else "No searches checked yet; restart your agent."))
    out.append("")
    text = "\n".join(out)
    print(text if s.unicode_ok else _asciify(text))
    return 1 if problems[0] else 0


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def render_help():
    n = cli_name()
    rows = [
        ("demo", "see what it catches, on four everyday searches"),
        ("check SEARCH [-c TEXT]", "check one search; exit 1 = caught, 0 = cleared"),
        ("report", "what it caught this week (--last: one session)"),
        ("mode [MODE]", "off, observe, warn, block (default) or rewrite"),
        ("line [on|off]", "the customs line at the end of answers (default on)"),
        ("doctor", "check the setup; exit 1 on a problem"),
        ("agents [--md]", "the agents customs knows, and which are here"),
        ("install", "set up every agent it finds (--dry-run: show only)"),
        ("uninstall", "remove it (--all: logs and settings too)"),
        ("version", "print the version"),
        ("help [COMMAND]", "this help, or every option of one command"),
    ]
    out = ["customs %s: catches guesses in your AI agent's web searches." % __version__, "",
           "Usage: %s <command> [options]" % n, ""]
    out += ["  %-24s %s" % r for r in rows]
    out += ["", "Every option of one command:  %s help <command>" % n,
            "Environment:  CUSTOMS_MODE (wins over the saved mode), CUSTOMS_HOME (the data",
            "folder, ~/.customs), NO_COLOR.",
            "", "Your own agent: before each search, run",
            "  %s check --json \"<search>\" -c \"<context>\"" % n,
            "or, in Python: from customs import check"]
    return "\n".join(out)


COMMAND_HELP = {
    "demo": ("demo", ["Four everyday questions, the search an agent might send for each, and what",
                      "customs says about it. Nothing is installed or logged."]),
    "check": ("check [options] SEARCH...", [
        "Checks one search. Exit 1 = caught, 0 = cleared, 2 = a usage error.",
        "With no SEARCH, it is read from stdin: echo SEARCH | customs check",
        "",
        "  -c, --context TEXT  what the user asked, or what the agent read: anything",
        "                      given there is not a guess (use it more than once to add)",
        "  --json              the result as JSON, for scripts and other agents",
        "  -v, --verbose       also show what was seen but not acted on",
        "  --strict            also catch bare numbers, names and yes/no framing",
        "  --                  everything after it is the search (for a search that",
        "                      starts with -)"]),
    "report": ("report [options] [SESSION]", [
        "  (no options)        what it caught in the last 7 days",
        "  --days N            the last N days",
        "  --all               everything it has checked",
        "  --last              every search in the latest session",
        "  SESSION             every search in that session (the start of its id will do)",
        "  --sessions          every session, with counts",
        "  --md                as Markdown: a session's receipt, or the sessions table",
        "  --ascii             plain ASCII, no special characters",
        "  --share             opt in: post your numbers to the public model ranking",
        "    --model NAME      the model to share (default: the one with most searches)",
        "    --yes             don't ask before opening the browser"]),
    "mode": ("mode [MODE] [--strict | --no-strict] [--act-on LIST]", [
        "Shows the mode, or saves a new one.",
        "",
        "  off                 nothing is checked",
        "  observe             searches are only logged; nothing is shown",
        "  warn                searches still go out, and you and the agent are told",
        "  block               a search with a guess is not sent; the agent tries again",
        "  rewrite             the guess is taken out before the search goes out",
        "",
        "  --strict            also act on bare numbers, names and yes/no framing",
        "  --no-strict         back to the default categories",
        "  --act-on LIST       the categories to act on, comma-separated, from:",
        "                      %s" % ", ".join(CATEGORIES),
        "",
        "CUSTOMS_MODE, when set, wins over the mode saved here."]),
    "line": ("line [on | off]", [
        "Shows whether answers end with a customs line, or turns it on or off:",
        "  [\u2588] customs caught 1 guess in my searches",
        "  - \"$100\" in `laptop under $100` (not sent)",
        "",
        "  on                  answers end with the customs note (the default)",
        "  off                 no closing note; agents still say when a search is stopped",
        "",
        "CUSTOMS_LINE=off, when set, wins over the setting saved here."]),
    "doctor": ("doctor", [
        "Checks each agent's setup, and sends a sample search through every hook",
        "customs set up. A hook in a project's settings is run only when it is exactly",
        "the one customs writes. Exit 1 when something needs a fix."]),
    "agents": ("agents [--md]", [
        "Every agent customs knows, and which of them are on this machine.",
        "",
        "  --md                as the Markdown table in the README"]),
    "install": ("install [--project DIR] [--dry-run]", [
        "Sets customs up for every agent it finds: Claude Code, Codex CLI, Gemini CLI,",
        "OpenCode, Grok Build and GitHub Copilot CLI. Running it again updates it.",
        "",
        "  --project DIR       only this project's .claude/settings.json (Claude Code)",
        "  --dry-run           show every file it would change, and change nothing",
        "  --command PATH      (used by the installers) the command it was installed as"]),
    "uninstall": ("uninstall [--project DIR] [--all] [--dry-run]", [
        "Takes customs' hooks out of every agent, and removes the customs command.",
        "Your logs and settings stay, unless you add --all.",
        "",
        "  --project DIR       only this project's .claude/settings.json",
        "  --all               also delete its logs, reports and settings (or --purge)",
        "  --dry-run           show every file it would change, and change nothing"]),
    "version": ("version", ["Prints the version."]),
    "help": ("help [COMMAND]", ["Every command, or every option of one."]),
}

COMMANDS = tuple(COMMAND_HELP)

# The options each command takes: True when it takes a value.
OPTIONS = {
    "demo": {}, "doctor": {}, "version": {}, "agents": {"--md": False},
    "install": {"--project": True, "--command": True, "--script": True, "--dry-run": False},
    "uninstall": {"--project": True, "--dry-run": False, "--all": False, "--purge": False},
    "check": {"-c": True, "--context": True, "--json": False, "-v": False, "--verbose": False, "--strict": False},
    "report": {"--days": True, "--all": False, "--last": False, "--sessions": False, "--md": False, "--ascii": False,
               "--share": False, "--model": True, "--yes": False},
    "mode": {"--strict": False, "--no-strict": False, "--act-on": True},
    "line": {},
}


def render_command_help(cmd):
    usage, lines = COMMAND_HELP[cmd]
    return "\n".join(["Usage: %s %s" % (cli_name(), usage), ""] + lines)


def _usage_error(cmd, text):
    print("customs: %s\nRun `%s help %s` to see its options." % (text, cli_name(), cmd), file=sys.stderr)
    return 2


def _unknown_option(cmd, a):
    import difflib
    flag = a.split("=", 1)[0]
    near = difflib.get_close_matches(flag, list(OPTIONS.get(cmd, {})) + ["--help"], n=1, cutoff=0.6)
    return _usage_error(cmd, "unknown option '%s' for %s.%s" % (flag, cmd, " Did you mean %s?" % near[0] if near else ""))


def parse_options(cmd, args):
    """args -> ({option: value or True}, [other words]), or an exit code once the error is printed.
    Nothing is run or written before every argument is known. --opt=value works too."""
    known = OPTIONS[cmd]
    opts, words, i = {}, [], 0
    while i < len(args):
        a = args[i]
        flag, eq, val = a.partition("=") if a.startswith("--") else (a, "", "")
        if flag not in known:
            if a.startswith("-") and len(a) > 1:
                return _unknown_option(cmd, a)
            words.append(a)
        elif not known[flag]:
            if eq:
                return _usage_error(cmd, "%s takes no value." % flag)
            opts[flag] = True
        elif eq:
            opts[flag] = val
        elif i + 1 < len(args) and not (args[i + 1].startswith("--") and flag == "--project"):
            i += 1
            opts[flag] = args[i]
        elif flag == "--project":
            opts[flag] = "."
        else:
            return _usage_error(cmd, "%s needs a value." % flag)
        i += 1
    return opts, words


def _check_args(args, act_on):
    """`customs check`'s arguments: (context, act_on, words, as_json, verbose), or an exit code.
    Only words that look like options are options, so a search like "-5% inflation" stays a search;
    after `--`, everything is."""
    context, words, as_json, verbose = "", [], False, False
    it = iter(args)
    for a in it:
        if a == "--":
            words += list(it)
            break
        flag, eq, val = a.partition("=")
        if a in ("-h", "--help"):
            print(render_command_help("check"))
            return 0
        if flag in ("-c", "--context"):
            if not eq:
                val = next(it, None)
                if val is None:
                    return _usage_error("check", "%s needs a value: what the user asked." % flag)
            context += " " + val
        elif a == "--strict":
            act_on = CATEGORIES
        elif a == "--json":
            as_json = True
        elif a in ("-v", "--verbose"):
            verbose = True
        elif re.match(r"^(--[A-Za-z]|-[A-Za-z]$)", a):
            return _unknown_option("check", a)
        else:
            words.append(a)
    return context, act_on, words, as_json, verbose


def _line_command(args):
    words = [a.strip().lower() for a in args]
    if len(words) > 1 or (words and words[0] not in ("on", "off")):
        return _usage_error("line", "say on or off: %s line off" % cli_name())
    if words:
        cfg = read_json(path("config.json"), {})
        cfg = cfg if isinstance(cfg, dict) else {}
        cfg["line"] = words[0] == "on"
        try:
            write_json(path("config.json"), cfg)
        except OSError as e:
            print("customs: can't save %s (%s)" % (_shown(path("config.json")), e.strerror or e), file=sys.stderr)
            return 1
    on = load_config()["line"]
    s = Style(use_color(), can_unicode())
    now = s.bold("now ") if words else ""
    out = ["", "  " + s.dim("line") + "      " + now + ("on: answers end with a customs line" if on else
                                                      "off: no customs line at the end of answers")]
    if (os.environ.get("CUSTOMS_LINE") or "").strip():
        out.append("  " + s.dim("note") + "      CUSTOMS_LINE is set, and wins over this setting")
    out += ["", "  " + s.dim("change it:") + "  %s line %s" % (cli_name(), "off" if on else "on"), ""]
    print("\n".join(out))
    return 0


def _mode_command(args):
    cfg = read_json(path("config.json"), {})
    if not isinstance(cfg, dict):
        cfg = {}
    it = iter(args)
    for a in it:
        low = a.strip().lower()
        flag, eq, val = a.partition("=")
        if low in MODES:
            cfg["mode"] = low
        elif a in ("--strict", "--no-strict"):
            cfg["strict"] = a == "--strict"
        elif flag == "--act-on":
            if not eq:
                val = next(it, "")
            names = [v.strip() for v in val.split(",") if v.strip()]
            bad = [v for v in names if v not in CATEGORIES] or ([] if names else ["(nothing)"])
            if bad:
                return _usage_error("mode", "'%s' is not a category. Choose from: %s" % (bad[0], ", ".join(CATEGORIES)))
            cfg["act_on"] = names
        elif a.startswith("-"):
            return _unknown_option("mode", a)
        else:
            import difflib
            near = difflib.get_close_matches(low, MODES, n=1)
            return _usage_error("mode", "'%s' is not a mode. Choose one of: %s.%s" % (
                a, ", ".join(MODES), " Did you mean %s?" % near[0] if near else ""))
    if args:
        try:
            write_json(path("config.json"), cfg)
        except OSError as e:
            print("customs: can't save %s (%s)" % (_shown(path("config.json")), e.strerror or e), file=sys.stderr)
            return 1
    eff = load_config()
    s = Style(use_color(), can_unicode())
    out = ["", "  " + s.dim("mode") + "      " + (s.bold("now ") if args else "") + MODE_LINE.get(eff["mode"], eff["mode"]),
           "  " + s.dim("catches") + "   " + ", ".join(eff["act_on"])]
    if eff["mode_problem"]:
        out.append("  " + s.bold("!") + "         " + eff["mode_problem"])
    elif os.environ.get("CUSTOMS_MODE", "").strip():
        out.append("  " + s.dim("note") + "      CUSTOMS_MODE=%s is set and wins over this setting"
                   % os.environ["CUSTOMS_MODE"].strip())
    out += ["", "  " + s.dim("change it:") + "  %s mode observe | warn | block | rewrite | off" % cli_name(), ""]
    text = "\n".join(out)
    print(text if s.unicode_ok else _asciify(text))
    return 0


def _report_command(args):
    parsed = parse_options("report", args)
    if isinstance(parsed, int):
        return parsed
    opts, words = parsed
    if len(words) > 1:
        return _usage_error("report", "one session at a time, not '%s'." % " ".join(words))
    days = 7
    if "--days" in opts:
        try:
            days = int(opts["--days"])
        except ValueError:
            days = 0
        if not 1 <= days <= 36500:
            return _usage_error("report", "--days needs a whole number of days from 1 to 36500, like --days 30.")
    if opts.get("--all"):
        days = None
    as_md = bool(opts.get("--md"))
    if opts.get("--sessions"):
        print(render_summary(as_md, use_color(), can_unicode()))
        return 0
    if opts.get("--share"):
        return share(days, opts.get("--model"), bool(opts.get("--yes")))
    target = words[0] if words else ("--last" if opts.get("--last") or as_md else None)
    if target:  # one session's full receipt
        sessions = list_sessions()
        if not sessions and target == "--last":
            if as_md:
                print("No sessions logged yet in %s" % path("logs"))
            else:
                print(render_session(None, use_color(), can_unicode()))
            return 0
        if target == "--last":
            sid = sessions[-1]
        else:
            starts = [x for x in sessions if x.startswith(safe_id(target))]
            if target not in sessions and len(starts) > 1:
                print("customs: %d sessions start with '%s'; give more of the id:\n%s" % (
                    len(starts), _safe(target), "\n".join("  " + _safe(x) for x in starts[-20:])), file=sys.stderr)
                return 2
            sid = target if target in sessions or len(starts) != 1 else starts[0]
        print(render_report(sid) if as_md else
              render_session(sid, use_color(), can_unicode(), latest=target == "--last"))
        return 0
    print(render_card(days, bool(opts.get("--ascii")) or not can_unicode(), use_color()))
    return 0


def main(argv):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles
        except (AttributeError, ValueError):
            pass
    if not argv:
        print(render_home(use_color(), can_unicode()))
        return 0
    cmd, args = argv[0], argv[1:]
    if cmd == "hook":  # an agent's hook: no option parsing here, ever
        return run_hook(args[0] if args else None, args[1] if len(args) > 1 else None)
    if cmd in ("-h", "--help", "help"):
        if cmd == "help" and args and args[0] not in ("-h", "--help"):
            if args[0] not in COMMAND_HELP:
                return _unknown_command(args[0])
            print(render_command_help(args[0]))
        else:
            print(render_help())
        return 0
    if cmd in ("--version", "-V"):
        cmd = "version"
    if cmd not in COMMANDS:
        return _unknown_command(cmd)
    if cmd == "check":
        parsed = _check_args(args, load_config()["act_on"])
        if isinstance(parsed, int):
            return parsed
        context, act_on, words, as_json, verbose = parsed
        query = " ".join(words).strip()
        if not words and not sys.stdin.isatty():  # `echo QUERY | customs check`
            query = sys.stdin.read().strip()
        if not query:
            print("  customs check needs a search, for example:\n"
                  "    %s check 'best laptop under $800' -c 'which laptop should I buy?'" % cli_name(),
                  file=sys.stderr)
            return 2
        res = check(query, context, act_on)
        if as_json:
            print(json.dumps(res, ensure_ascii=True))  # ASCII-escaped: any shell decodes it the same
        else:
            print(render_check(res, use_color(), can_unicode(), notes=verbose, tip=not context.strip()))
        return 1 if res["verdict"] == "held" else 0
    if any(a in ("-h", "--help") for a in args):  # help for one command: nothing is run or changed
        print(render_command_help(cmd))
        return 0
    if cmd == "mode":
        return _mode_command(args)
    if cmd == "line":
        return _line_command(args)
    if cmd == "report":
        return _report_command(args)
    parsed = parse_options(cmd, args)
    if isinstance(parsed, int):
        return parsed
    opts, words = parsed
    if words:
        return _usage_error(cmd, "unexpected '%s' after %s." % (words[0], cmd))
    if cmd == "version":
        print("customs %s" % __version__)
        return 0
    if cmd == "doctor":
        return doctor()
    if cmd == "agents":
        print(agents_table_md() if opts.get("--md") else render_agents(use_color(), can_unicode()))
        return 0
    if cmd == "demo":
        print(render_demo(use_color(), can_unicode()))
        return 0
    # install, uninstall
    dry = bool(opts.get("--dry-run")) or os.environ.get("CUSTOMS_DRY_RUN", "") not in ("", "0")
    if os.name == "nt" and str(opts.get("--command") or "").lower().endswith(".cmd"):
        _POWERSHELL[:] = [True]  # from install.ps1: PowerShell lines, whatever MSYSTEM and SHELL say
    return install(opts.get("--project"), uninstall=(cmd == "uninstall"), command=opts.get("--command"),
                   dry_run=dry, script=opts.get("--script"),
                   everything=bool(opts.get("--all") or opts.get("--purge")))


def _unknown_command(cmd):
    import difflib
    near = difflib.get_close_matches(cmd.lstrip("-"), COMMANDS, n=1)
    print("customs: %r is not a command.%s Run `%s help` to see them all." % (
        cmd, " Did you mean `%s`?" % near[0] if near else "", cli_name()), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

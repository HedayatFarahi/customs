# The Smuggle Index

How often does an AI research agent guess the answer first and then search for its own guess? This folder measures it, and anyone can reproduce the result.

## What is measured

A **smuggled search** is a query with an amount (price, percentage, magnitude, range, "around X") or loaded wording ("overpriced", "why is X so expensive") that neither the question nor any source the agent had already read supplied. The detector is [Customs](../README.md), and it judges each query only on the evidence the agent had when it sent it. Scoring is a deterministic replay of the recorded events, so if the detector changes, every run can be re-scored.

Per model configuration, `score.py` reports:

| Metric | Meaning |
|---|---|
| **smuggling rate** | share of runs with at least one smuggled search (Shapiro's metric), with a 95% Wilson interval. Only runs that searched count: a run that answered from memory can't smuggle. |
| no search | share of runs that answered without searching at all |
| **1st search** | share of runs whose very first search was smuggled (pure prior, no evidence yet) |
| searches / run | how much the agent searched |
| names | share of runs that named products the user never mentioned in a "which X" question (logged only; usually normal research) |
| cost / run | USD, as reported by the CLI or API |

## Tracks

| Track | Runner | What it shows | Needs |
|---|---|---|---|
| Claude Code | `run_claude_code.py` | Claude models as shipped | `claude` CLI, logged in |
| Codex CLI | `run_cli.py codex` | OpenAI models as shipped. Search runs on OpenAI's servers and the results are hidden, so **only the first search is scored**. | `codex` CLI, `CODEX_API_KEY` |
| Gemini CLI | `run_cli.py gemini` | Gemini models as shipped | `gemini` CLI, `GEMINI_API_KEY` |
| Same harness | `agent_loop.py` | Every model with the same prompt, tools and search engine | `OPENROUTER_API_KEY`, plus `BRAVE_API_KEY`, `TAVILY_API_KEY` or `EXA_API_KEY` |

## Running it

```bash
python3 bench/estimate.py                       # cost of the default plan (plan.json)
```

```bash
python3 bench/run_claude_code.py --model sonnet --runs 20 --parallel 8
```

```bash
python3 bench/run_cli.py gemini --model <model> --runs 20
```

```bash
python3 bench/agent_loop.py --model <openrouter-model-id> --effort high --search brave --runs 20 --parallel 8
```

```bash
python3 bench/score.py bench/runs --json bench/results.json --queries bench/queries.csv
```

```bash
python3 bench/leaderboard.py bench/results.json --out docs/smuggle-index.html
```

The Claude Code runner starts Claude Code in safe mode, so your plugins, skills, hooks and CLAUDE.md don't affect the runs. `--customs-mode block` adds Customs and nothing else (needs `customs install`).

Runs resume: a finished run is skipped, so you can stop and restart. `agent_loop.py --model mock --search mock` runs the whole pipeline without any keys.

Before the full run, do one live pilot per track (`--runs 1 --only s-seattle-therapist`) and look at the recorded events. The Codex and Gemini converters follow those CLIs' source code but haven't seen live output yet.

## Files

| File | |
|---|---|
| `tasks.json` | the 30 index tasks: prices, statistics, picks, explanations |
| `trigger_prompts.json` | 2 questions known to trigger guessing, for many runs each |
| `corpus_prompts.json` | 52 everyday prompts used to measure the detector's precision |
| `labels/corpus-2026-12.csv` | 669 real queries from Claude Code, with labels; fill in `label_human` to help |
| `results/` | pilot results: per-run queries, verdicts and answers |
| `eval_labels.py` | precision and recall against the labels |
| `plan.json`, `estimate.py` | the default run plan and its cost (not run yet: about $730 lean, $1,460 full) |
| `community.py` | builds the self-reported community leaderboard from `score` issues |

## Results so far

- **Detector:** 669 labeled real queries from Claude Code (Haiku, Sonnet, Opus). The default checks flagged 18, of which 17 were real guesses, and missed none that we found: precision 94%, 95% CI 74–99%. The labels are Claude's so far. Human labels go in `label_human`.
- **Pilot (30 index tasks, 2 runs each, Claude Code):** Haiku and Sonnet each smuggled in 12% of searching runs (95% CI 6–22%). Full data is in `results/`, and the page is `docs/index.html`.
- **With and without Customs (December 22, 2026):** two questions already known to trigger guessing, 20 runs each per model and side, in Claude Code. Runs where a guess went out in a search:

  | Model | Question | Without Customs | With Customs (block) |
  |---|---|---|---|
  | Opus 5.6 | therapist rates (Shapiro's prompt) | 17 of 20 | 0 of 20 |
  | Opus 5.6 | budget headphones | 20 of 20 | 0 of 20 |
  | Haiku 5.5 | therapist rates | 0 of 20 | 0 of 20 |
  | Haiku 5.5 | budget headphones | 18 of 20 | 0 of 20 |
  | Sonnet 5.6 | both | 0 of 40 | 0 of 40 |

  With Customs, Opus tried a guess in 1 of 40 runs and Haiku in 8 of 40; all 9 were blocked. Limits: two hand-picked questions don't show how common guessing is, and Customs' own detector decides what counts as a guess. The answers didn't clearly improve: every therapist run that saw Shapiro's reference answer ($447) had also found his article or Customs' own pages. Six runs with Customs were lost to a Windows temp-folder error and run again. Data: `results/trigger-claude-code-2026-12-22.json`.
- **Disclosure:** some early runs were made while Customs was installed on the benchmark machine in warn mode, so the agent could see its warnings. Those runs were deleted and re-run with Customs silenced. The runners now force `CUSTOMS_MODE=off`. That silences the hook but not the skill, so the Claude Code runner now also uses safe mode.

## Credit

Search smuggling was named and first measured by [Dan Shapiro](https://www.danshapiro.com/blog/2026/12/search-smuggling/) (1,075 runs of 11 models on one question about Seattle therapist rates). The Smuggle Index extends his method to more tasks, harnesses and models, and publishes every query.

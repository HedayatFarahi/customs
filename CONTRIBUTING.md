# Contributing

customs grows with the people who use it, toward one goal: an agent's searches carry only what the user said
and what its sources say. Anything that moves it toward that goal is welcome, including ideas nobody has listed
yet. For a big change, open an issue first so we can talk it through.

A few ways to start, from easiest to hardest:

1. **Share your score.** Run `customs report --share` after a week of normal use. It opens an issue with three numbers and nothing else; once a maintainer has looked at it, they go on the [community leaderboard](https://hedayatfarahi.github.io/customs/community.html).
2. **Report a wrong call.** If customs [caught something it shouldn't](../../issues/new?template=false-alarm.yml), or [missed a guess](../../issues/new?template=missed-guess.yml), the issue form asks for the search and what you asked. Each report becomes a regression test.
3. **Add your agent.** See below. Every new agent makes customs useful to more people.
4. **Add models to the benchmark.** The harness in [`bench/`](bench/) runs Codex CLI, Gemini CLI and any OpenRouter model. See [bench/README.md](bench/README.md).

## Add your agent

customs works with any agent through `customs check`, but some agents can run it automatically, before every search, through a hook or plugin. Claude Code, Codex CLI, Gemini CLI, OpenCode, Grok Build and GitHub Copilot CLI do today. If your agent has a hook that runs **before a tool call** and can stop it or change its arguments, it can join them.

An adapter is small: it translates your agent's hook into one of the event shapes customs already understands, and back. Look at the existing ones in `customs.py`:

| Agent | What its hook sends | Look at |
|---|---|---|
| Claude Code | `PreToolUse`, `UserPromptSubmit` | `handle_pretooluse` |
| Codex CLI | `PreToolUse` (web search is the `webrun` tool), `UserPromptSubmit` | `handle_codex_pretooluse`, `codex_install` |
| Gemini CLI | `BeforeTool`, `AfterTool`, `BeforeAgent` | `handle_gemini_beforetool`, `gemini_install` |
| OpenCode | a plugin file that sends Gemini's event names | `OPENCODE_PLUGIN`, `opencode_install` |
| Grok Build | Claude Code's events, its own field names beside Claude's (`web_search`, `web_fetch`) | `handle_grok_pretooluse`, `grok_install` |
| GitHub Copilot CLI | `preToolUse`, `userPromptSubmitted`, `postToolUse` | `handle_copilot_pretooluse`, `handle_copilot_posttooluse`, `handle_copilot_prompt`, `copilot_install` |

To add one:

1. Find the agent's tool names for web search and page fetch, and add them to `GEMINI_TOOLS` if its hook can send the `BeforeTool` / `AfterTool` events, or write a small handler like Gemini's.
2. Pass the user's prompt in (a `BeforeAgent` event). Without it, a number the user typed would be caught as a guess.
3. Add a row to `AGENTS`, plus an install function like `gemini_install` that adds the hook on `customs install` and removes it on `customs uninstall`. Then paste the new table into README.md with `customs agents --md`.
4. Test it **live**, in the real agent: a guessed number is caught, a number the user gave is not, and block, rewrite and warn each do what they say. Put what you saw in the pull request.
5. Add tests in `tests/` for the adapter (see `tests/test_gemini.py` and `tests/test_opencode.py`).

An agent whose web search runs entirely on the vendor's servers can't be checked by any local hook, so it can't be added this way.

## Code

- customs is one Python file, `customs.py`, with no dependencies. Please keep it that way. `plugin/customs.py` is a copy for the Claude Code plugin, which needs its own because Claude Code installs a plugin by copying only the plugin's folder: after changing `customs.py`, copy it there (a test checks they match).
- Run the tests before you open a pull request:

```bash
python3 -m unittest discover -s tests
python3 bench/eval_labels.py bench/labels/corpus-2026-12.csv
```

On Windows, run them with `py -3` instead of `python3` (a plain `python` can be the Microsoft Store stub):

```powershell
py -3 -m unittest discover -s tests
py -3 bench/eval_labels.py bench/labels/corpus-2026-12.csv
```

- Every fix for a false alarm or a missed guess comes with a regression test, in both directions.
- Keep messages to the agent short and neutral. They're read by a model in the middle of its work.

## License

By contributing, you agree that your contribution is licensed under the [Apache License 2.0](LICENSE), the same license as the project.

# Good first issues (drafts)

Drafts to open on GitHub with the `good first issue` label. Each is self-contained and testable.

## 1. Add Qwen Code
Qwen Code has `PreToolUse` hooks shaped like Claude Code's (`~/.qwen/settings.json`, tools `web_search` and
`web_fetch`). Follow "Add your agent" in CONTRIBUTING.md and test it live with a Qwen account.

## 2. Test GitHub Copilot CLI live
Copilot CLI has `preToolUse` hooks (`~/.copilot/hooks/*.json`); its web search arrives as `web_fetch`. Needs a
Copilot plan that includes the CLI to test live. User-level matchers do not run in 1.0.35, so the adapter must
filter non-web tools itself. Note: a crashing Copilot hook blocks the call, so the adapter must always exit 0.

## 3. Add Factory Droid
Droid's hooks are Claude-shaped (`~/.factory/settings.json`, tools `WebSearch` and `FetchUrl`). Its `PreToolUse`
drops `additionalContext`, so warn mode can only show the user a message: say so in the PR.

## 4. Label the corpus by hand
`bench/labels/corpus-2026-12.csv` has 669 real search queries labeled with Claude (`label_claude`). Fill in
`label_human` for any you can judge (smuggled or clean), then run `python bench/eval_labels.py
bench/labels/corpus-2026-12.csv`. Human labels make the precision number stronger.

## 5. Catch more loaded words in your language
customs catches loaded wording like "overpriced" or "why is X so expensive" in English and some German. Add words
for another language, with a regression test that each is caught and that ordinary uses are not.

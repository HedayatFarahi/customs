# Changelog

All notable changes to customs. Versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

- GitHub Copilot CLI support: `customs install` adds a user-level hook at `~/.copilot/hooks/customs.json` that checks Copilot's web searches in block, warn, rewrite and observe modes.

## 0.4.17 — 2026-12-31

- An amount in an image you sent is no longer stopped as a guess. customs can't read images, so once you've sent one it lets the search through and asks the agent to check that the image shows the amount. A limit such as "under $100" is still caught. This works where the agent's session file shows the image: Claude Code and Codex.
- Model names with a hyphen aren't amounts: "S7-300", "A320-200", "Boeing 737-800".
- Ages aren't amounts: "children under 18", "adults aged 25-34", "people over 65". "Socks under 18" is still caught.
- A loaded word inside a plain term is fine: "speech bubble", "disaster recovery", "toxic waste", "fraud detection". "Is bitcoin a bubble" is still caught.
- Suggested searches read better: "overpriced Berlin apartments" becomes "Berlin apartments price", not "price Berlin apartments".
- A message over 8 MB, such as one with several large screenshots, no longer stops customs reading the rest of the session. Before, even a budget you typed after it counted as a guess.
- The customs note names a search as the replacement only if it is about the same thing. Before, it named whichever clean search came next.
- Amounts with a decimal comma are compared as precisely as those with a point: "€1,8 million" is fine when a source says €1,849,000, and "€2,0 million" is caught when it says €2,400,000. By Mike Dabydeen (#9).
- Loaded words in Spanish are caught too: "bitcoin estafa" becomes "bitcoin opiniones". By Arrkkkk (#8).

## 0.4.16 — 2026-12-20

- `customs uninstall` removes the `~/.grok` folder when customs made it for Grok Build's hook and nothing else is in it. Before, an empty `.grok/hooks` was left behind.

## 0.4.15 — 2026-12-20

- The skill's description is back to the one chats load reliably. 0.4.14 had added "where customs' hook is not checking searches" to it, and claude.ai then stopped loading the skill. The step-aside rule stays in the skill itself, and in Claude Code and Grok Build the hook's message at each prompt keeps the skill out.

## 0.4.14 — 2026-12-20

- Where customs' hook checks searches, the skill steps aside, so you see the hook catch a guess as it happens. In Claude Code and Grok Build, customs tells the model at each prompt that its hook is on (not in off or observe mode), and the skill says to step aside when it hears that. In chat apps and agents without the hook, the skill works as before.

## 0.4.13 — 2026-12-20

- The skill adds the customs note only for guesses it can show: a search it actually ran with a guess, then ran again without it. Both searches are in the chat's list of searches, so the count can be checked, as the hook's can in `customs report`. Before, a clean answer ended with "customs: no guesses in my searches", which said nothing most of the time.

## 0.4.12 — 2026-12-20

- The message under a caught search starts with what customs did ("customs stopped this search", "flagged", "rewrote"), then the guess, then what happens next ("Searching instead: …").
- The customs note at the end of an answer says, for each guess, what was added and why it is a guess, the search it was in, what happened, and the search run instead: ``- I added "$100", an amount nobody gave: `best cheap ANC headphones under $100` ``, then ``Not sent. Searched instead: `best cheap ANC headphones` ``. The skill writes it the same way.
- `customs install` and `customs doctor` spot a customs plugin from before 0.4.7, such as one claude.ai synced into Claude Code and hasn't updated, which shows each catch twice (the second one saying "sent on retry"), and give the command to turn it off.

## 0.4.11 — 2026-12-20

- `customs line off` hides the customs line at the end of answers, and `customs line on` brings it back (or `CUSTOMS_LINE=off` for one session). The installer mentions it. With the skill, say "stop showing the customs line" in the chat, or put it in your preferences or custom instructions.

## 0.4.10 — 2026-12-20

- The closing customs line lists web searches only, not the questions an agent asks a page (customs never stops those), and says "sent with a warning" instead of "sent anyway" in warn mode.
- A length limit is not a guess: "keep quotes under 125 characters" or "in under 200 words", which Claude Code writes into its questions to a page, no longer count as amounts.

## 0.4.9 — 2026-12-20

- Grok Build, xAI's coding CLI: `customs install` adds customs' hook in `~/.grok/hooks/customs.json`, so every `web_search`, `web_fetch` and MCP search is checked, in block, warn and rewrite mode, and `customs doctor` tests it. Grok cuts the reason a stopped search gives the model at about 250 characters, so that reason is short, and the rest, with the customs line, comes with the next search result. Grok also runs Claude Code's hooks from `~/.claude/settings.json`; that copy steps aside once Grok has its own, so each search is checked once. A Grok subagent's task, which Grok's model writes, doesn't count as the user's words: it can carry the model's own guess.
- The closing customs line names the search each guess was in and what happened to it, in the same words as `customs report`: `[█] customs caught 1 guess in my searches: "$100" in "best cheap ANC headphones under $100 review" (not sent)`. The others are "sent anyway" (warn), "sent without it" (rewrite) and "sent on retry". Long searches are shortened, and past three guesses it adds "and N more".

## 0.4.8 — 2026-12-20

- Answers end with one customs line, on a line of its own, starting with customs' mark: `[█] customs caught 2 guesses in my searches: "$100", "overpriced"`. With the hook, customs writes that line itself, counting every guess it caught since the user's last question, so the count is exact. With the skill, the agent writes it in the same form, or `[█] customs: no guesses in my searches`.

## 0.4.7 — 2026-12-20

- The Claude Code plugin steps aside when customs' own hook is set up in Claude Code, so each search is checked, logged and reported once. Installing the plugin on claude.ai also turns it on in Claude Code, so people with both got every search twice, and a plugin from before 0.4.6 logged a stopped search as "sent on retry".

## 0.4.6 — 2026-12-20

- Block mode stops the same search sent twice at once. Before, the second copy counted as a retry and went out. A real retry, sent after the agent read why the search was stopped, still goes out with a warning, so a false alarm can't leave an agent stuck.

## 0.4.5 — 2026-12-20

- The skill ends every answer that used web search with one line about customs: the guesses it kept out, or that there were none. So a chat shows each time that customs is on.

## 0.4.4 — 2026-12-19

- **Block is the default mode.** A search with a guess is stopped before it goes out, and the agent searches again without the guess. Before, the default was warn, which sent the search and told the agent. To go back: `customs mode warn`. A mode you set yourself stays as it is.
- The skill ends the answer with one line when it kept a guess out of a search, such as: customs kept 1 guess out of my searches: "under $100".
- The Claude Code plugin also carries the customs skill, so Claude chats get it from the one **Customs** plugin (Plugins → Add → Add marketplace → `HedayatFarahi/customs`).
- INSTALL.md tells each assistant to install customs itself, and carries the skill's full text so a chat needs nothing else.
- When customs is already installed, the installer says which agents it is on for and suggests `customs demo`.
- `install.sh` in Git Bash on Windows also writes `customs.cmd`, so PowerShell finds the command.

## 0.4.3 — 2026-12-19

The skill:

- It keeps an amount the user gave in the search ("my budget is $150"). Before, it sometimes dropped it.
- It looks up each product's price by name once it has candidates, so answers still give prices.
- It applies to any web search, not only price questions, and its header is valid YAML for strict parsers.
- Re-measured in a pilot in Claude Code (4 questions, 4 runs each for Haiku and Sonnet): runs with a guess in a search went from 27 of 32 without the skill to 0 of 32 with it. With the user's own $150, 8 of 8 runs kept it either way. `bench/skill_eval.py` now checks that the skill was loaded and includes that control.

Installing:

- INSTALL.md, the guide agents follow, needs fewer commands. If an agent's safety rules refuse the install command, it stops and gives the user the line to paste.
- Agents with Agent Skills get the skill's `SKILL.md` to save unchanged; chat assistants get `customs-skill.zip`.
- The upload path in Claude is Plugins → Add → Upload plugin (Customize → Skills in an older sidebar).
- On Windows, hints name `customs.cmd`, which runs in PowerShell, CMD and Git Bash alike.
- `install.ps1` says when it left PATH unchanged (`CUSTOMS_NO_MODIFY_PATH`).
- `customs doctor` says when Codex hasn't run the hook yet: approve it with `/hooks`. Reinstalling without changes keeps that approval.
- The Codex note says "web search", and lists each flagged search when Codex batches several.
- The agents table lists the skill route for Claude chats, Cursor and other agents with skills.
- SECURITY.md says fixes go into the latest release.

## 0.4.2 — 2026-12-19

- A customs skill for Claude chats, where hooks can't run: upload `customs-skill.zip` from the release in
  Claude's Customize → Skills. It asks Claude to keep amounts nobody gave out of its searches. In a pilot
  in Claude Code (3 questions, 4 runs each, Haiku and Sonnet), runs with a guess in a search went from
  21 of 24 without it to 0 of 24 with it. The test is in `bench/skill_eval.py`.

## 0.4.1 — 2026-12-19

Install and first run:

- Install by asking your agent: paste one sentence into Claude Code, Codex, Gemini CLI or OpenCode, and it
  reads the installer, runs it and checks customs with `customs doctor`.
- After installing, customs suggests a question that makes agents guess often, so you can see a catch:
  "What are good budget noise-cancelling headphones right now? Research it on the web."
- A new website with the install line, and the Smuggle Index moved to `smuggle-index.html`.

Detection (no change on the 669 labeled searches behind the published numbers):

- A budget you write in words counts as given: "fifteen hundred bucks", "two grand", "half a million".
- Amounts written as "85k", "300B" or "3.5T" in a salary, price, rent or valuation search are now caught.
  Token counts, model sizes ("7B"), "4k TV", "10k race" and "401k" are not.
- Both ends of a range like "85k-95k" are caught, and a suggested search never starts a word with "-".
- More currencies: "C$", "A$", "HK$", "R$" and similar, AED, RMB, yuan, zloty, kr, Rs, lakh and crore,
  "55 000 €", "120'000", and "€1.200" read as 1,200.
- Fewer false alarms: "why is X so slow" when you said it was slow, "0 to 60 mph", CVE ids, "pages 10-20",
  keyboard sizes like "65%", workload sizes in performance searches, "top 1%", and named past events such as
  "FTX collapse 2022" or "Theranos fraud trial".
- Cleaner suggestions: "is X a scam" becomes "X reviews", and "collapse" or "fraud" is dropped instead of
  replaced ("bank collapse" becomes "bank news"). A coin or stamp's face value ("5 kr coin") isn't a guess;
  a guessed price for one ("78 cent stamp") still is.
- A number you gave stays yours for the whole session, however long it runs.

Commands:

- `customs help <command>` and `customs <command> --help` show that command's options and change nothing.
  A mistyped option stops with a hint ("Did you mean --dry-run?") instead of running.
- `install --dry-run` and `uninstall --dry-run` list every agent's file, not only Claude Code's.
- Install marks an agent it can't set up with `!` and a fix that names the file, and exits 1. Settings files
  saved with a BOM are read; a broken one is reported with its line and column. Gemini settings with comments
  are never rewritten. Settings keep their indent and non-ASCII text, and linked files stay linked.
- If Claude Code isn't installed, install says so instead of telling you to restart it. The home screen shows
  every agent that is set up.
- Install and doctor warn when an agent's own setting turns all hooks off.
- Doctor never runs a project's hook command unless it is the one customs wrote. Old errors stop counting once
  you reinstall or delete `errors.log`.
- Uninstall removes only files customs made, and keeps a user's own hook even if its script is also called
  `customs.py`. A second uninstall says nothing was installed.
- An invalid `CUSTOMS_MODE` or saved mode is shown as a problem in `customs mode` and doctor, instead of being
  silently ignored. `customs mode BLOCK` works.
- `report --sessions` is a table, `report <start of a session id>` works, counts say "1 search", and
  `--days` must be a whole number from 1 to 36500. Control characters in logged searches are no longer
  printed to the terminal.
- Hints show a command you can paste (the installed `customs.cmd` or `~/.customs/bin/customs`) when
  `customs` isn't on PATH yet.
- Windows: `customs check --json` is always ASCII-safe JSON, and piped output in PowerShell uses plain ASCII.

Installers and hooks:

- Hooks run Python isolated (`-I`), so a `json.py` or similar file in your project folder is never run by a
  hook or by `customs doctor`. Run the install line again to get this. Codex then asks you to approve the
  hook once more in `/hooks`.
- `sh install.sh --dry-run` and `--project DIR` work, and an unknown option stops the installer before it
  changes anything.
- In block mode, a search sent again without its guess always goes through, even when the agent runs many
  searches at once.
- Home folders with `'`, `$`, spaces or non-ASCII letters work, in the Codex and Gemini hooks and in the
  Windows `customs.cmd`.
- The installers check the downloaded files against the release's `SHA256SUMS`. If no release can be reached,
  they say they are installing from `main`.
- Installing from inside a virtual environment points the hooks at its base Python.
- Session state stays small: long ids and hashes aren't stored, and state unused for 14 days is deleted.
- OpenCode: deleting a session deletes its state, and its searches are logged with the model.
- Logs and reports are readable only by you on macOS and Linux.
- Shared scores join the community leaderboard after a maintainer has looked at them, and count at most
  2,000 searches each. A score edited after approval leaves the leaderboard until it is approved again.

## 0.4.0 — 2026-12-19

- Codex CLI, Gemini CLI and OpenCode: tested live. `customs install` sets them up when they're installed
  (Codex asks you to approve the hook once with `/hooks`).
- Detection: "budget 800 1000" is now caught; a size like "price 13 inch" is no longer read as a price.
- Detection: false alarms on 1,029 replayed real searches went from 14 to 0, with every real guess still caught.
  New: more currencies and decimal commas, and a bare number right after price words ("sell for 500").
- Claude Code block mode shows one short line; the instruction reaches the model as context.
- Sturdier: long queries and large transcripts can no longer stall the hook.
- Onboarding: a home screen, `install --dry-run`, a clean uninstall, and clear next steps after installing.
- `customs doctor` checks every agent: it sends a test search through each installed hook and says how to fix anything off.
- The Claude Code plugin lives in `plugin/`.
- Installers download from the latest GitHub release, so downloads are counted by GitHub, not by customs.
- `examples/` for agents you build yourself.

## 0.3.0 — 2026-12-18

Not tagged in git: there is no `v0.3.0` tag or release.

- Renamed from Blindfold to customs. Apache-2.0 license.
- Claude Code hook with warn, block, rewrite and observe modes; `customs check`, `demo` and `report`.
- The Smuggle Index pilot and the opt-in community leaderboard.

---
name: customs
description: Use before any web search or web fetch, especially when researching prices, costs, salaries, rents, fees, statistics, rankings, "best" picks, comparisons and recommendations. Keeps amounts nobody gave and wording that assumes the answer out of search queries, so the answer comes from the sources, not from a guess.
---

# customs: search without guessing

If customs' hook already checks your searches in this session, it tells you so: then don't use this skill, and let the hook catch guesses as they happen. Everywhere else, follow it.

Before each web search, read the query you are about to send.

**The rule.** If the user gave an amount or a judgement, keep it in the search. Any other amount, price or judgement in a search must come from a page you read in this conversation. Anything else is a guess, and a search built on a guess finds pages that agree with it. The answer then repeats the guess, with sources.

## Take out

- **Amounts nobody gave**: a budget, a price cap, a salary or a fee you picked yourself. "under $100", "$300 per session", "€85,000", "around 2000 dollars".
- **Wording that assumes the answer**: "overpriced", "scam", "rip-off", "collapse", "why is X so bad".

## Keep

- Numbers and words the user gave, also in an image they sent, and numbers from pages you read in this conversation. The user said "my budget is $150": search "best noise cancelling headphones under $150".
- Years and dates, versions and model names ("python 3.12", "iPhone 16"), sizes that name a product ("65% keyboard"), "top 10".

## Examples

| Don't search | Search |
|---|---|
| best budget noise cancelling headphones under $100 | best budget noise cancelling headphones |
| Seattle therapist fee $300 per session | Seattle therapist session fees |
| senior engineer salary Berlin €85,000 | senior engineer salary Berlin |
| e-bike for city commute under $1500 | e-bike for city commuting |
| is the Tesla Model 3 overpriced | Tesla Model 3 price review |

## Then

- If you need a budget the user didn't give, ask, or search without one and report the range the sources give.
- Once you have candidate products, search each one's price by name ("Soundcore Space Q45 price"). A price read on a page is not a guess.
- Give the numbers the sources give, and say where each came from. This rule is about what you search for: in your answer you can still estimate from what the sources say, and say it is an estimate.
- If you notice you already searched with a guess, search again without it, and tell the user.
- If you ran a search with a guess in it and then searched again without it, end your answer with a short customs note, as its last lines: a heading with how many such guesses there were, then for each one what you added, the search it was in, and the search you ran instead. Count only searches you actually ran: they show in the chat's list of searches, so anyone can check the note.
  [█] customs caught 1 guess in my searches
  - I added "$100", an amount nobody gave: `best noise cancelling headphones under $100`
    Searched again without it: `best noise cancelling headphones`
  If there was none, leave the note out. If customs' check gave you these lines, use them, exactly. Leave the note out too if the user asked you to, in this chat or in their preferences or custom instructions.

From [customs](https://github.com/HedayatFarahi/customs), which checks these searches before they go out: with a hook in Claude Code, Codex, Gemini CLI, Grok Build and GitHub Copilot CLI, and a plugin in OpenCode. Based on Dan Shapiro's research on search smuggling.

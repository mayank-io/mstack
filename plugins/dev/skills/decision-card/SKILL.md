---
name: decision-card
description: Use when a decision has to be put to a human - the user says "decision card", "write this up as a decision", "put this decision to me", "card for D12", "check the decision cards", or a session is about to ask the user to choose between options. Writes the decision as a card (question-form Decide, what depends on it, options table with a One-way door? column, Why, answer line) into the decisions page, and checks every card on a page with a committed checker.
argument-hint: "<draft or question> [--into <page>]"
---

# Decision Card

Put one decision to one human reader as a **card**: a fixed shape they can answer in a line, without re-reading the case or asking what a word means. The reader has been away, reads only the card, and decides from it.

**Violating the letter of these rules is violating their spirit.** A card with a prose list, a bare `§4`, an option that does not say whether it is a one-way door, or a figure nobody measured today is not a card.

## Arguments

| Argument | Meaning |
|---|---|
| `<draft or question>` | The decision in any form: a rough question, an older write-up, a D number already on the page. |
| `--into <page>` | The decisions page to write into. Without it, use the page the project already keeps for decisions waiting on the reader; if there is none, ask where it goes before writing. |

## Step 1: measure before writing

A figure the decision rests on (a count, a size, a date, a state such as "paused" or "symlinked") is checked **today**, and the card states the measurement and how it was taken (`checked with readlink today`, `40 of 40 on 2026-01-05`). A figure carried over from an earlier message or document is re-measured or left out. If it cannot be measured, the card says so in words.

## Step 2: write the card in this shape

```markdown
### D<n> — <title as a question>? (<date>)

**Decide.** <One sentence, in question form, naming what is stopped and what is being decided>?

**What depends on it.**

| Depends on D<n> | Today | After yes |
|---|---|---|
| <thing in the system> | <its state now> | <its state once the answer is yes> |

**Impact of each option.**

| # | Option | What happens | What is lost | Risk | One-way door? |
|---|---|---|---|---|---|
| 1 | <recommended option> (rec) | ... | ... | ... | **No**: <the way back> |
| 2 | <other option> | ... | ... | ... | **Yes**: <what cannot be undone> |

**Why 1.** <One paragraph on why the recommended option is the most accurate one. Cost is stated separately, after it.>

<Background, last: only what the reader needs that the sections above do not hold.>

**Answer [<reader's tag>]:**
```

Rules for each part:

- **Number.** New decision: the next free D number across the page **and its archive**. A re-ask, a narrowed question or a new fact keeps the original number; replace that card in place (or add a dated addendum under it, if the page's own rules say so). A number is never reused for a different decision.
- **Title.** A question, then the date in parentheses.
- **Decide.** One sentence that ends in `?`. It names what is stopped until the answer comes, and what exactly is being decided. Explain any term the reader has not used themselves inside the sentence.
- **What depends on it.** A table, one row per thing in the system whose state changes with the answer: today, and after yes. Things that stay untouched get a row saying so when the reader would otherwise wonder.
- **Impact of each option.** A table with the six columns above. The recommended option is row 1 and carries `(rec)`. **One-way door?** is `**Yes**: <what cannot be undone>` when the choice cannot be undone (data deleted, a message sent, a session retired), or `**No**: <the way back>`. The word comes first and is bold; the column header is exactly `One-way door?`.
- **Why <n>.** One paragraph, on accuracy: why this option is right. Cost (time, money, effort) is separate and never the reason.
- **Lists are bullets, never prose.** Four or more items in a sentence become a bullet list or a table.
- **Section references are named in words, then linked**, never bare and never a made-up label: `the queue layout (one queue per job type; [design §4](design.md#4-queue-layout))`, not `§4` and not `the layout list`.
- **Background last**, and short.
- **Answer line.** `**Answer [<tag>]:**` with nothing after it. The tag is the one the page's other cards use for the reader; ask once if the page has none.
- **One copy.** The decision's text lives on the decisions page only. Every other document links to the card.

## Step 3: write it into the page

1. Read the page from disk, and its own "how this page works" section if it has one; that section wins where it is stricter.
2. If the D number is already on the page, replace that card: from its heading to the line before the next heading of the same level. Otherwise append the card at the end of the page's waiting section.
3. Touch no other card.

## Step 4: check it

`CHECK` below is `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/decision_card_check.py` (plain python3, no other dependency; `--help` lists every rule).

```bash
set -euo pipefail
PAGE="${PAGE:?PAGE unset}"
python3 "${CLAUDE_PLUGIN_ROOT:?CLAUDE_PLUGIN_ROOT unset}/scripts/decision_card_check.py" "$PAGE" --only "D<n>"
```

| Exit | Meaning | Do |
|---|---|---|
| 0 | The card passes. Warnings may still be printed. | Read each warning; fix it or say in the reply why it stands. |
| 1 | The card fails; each row on stdout names the card, the rule and the line. | Fix the card and run again. Never hand over a failing card. |
| 2 | Bad arguments or an unreadable page. | Fix the command. |

Failures: `decide-missing`, `decide-not-question`, `dependents-table-missing`, `options-table-missing`, `door-column-missing`, `door-value`, `bare-section-ref`, `answer-line-missing`, `duplicate-d-number` (the page and its archive, found next to the page as `archive/<page>-archive.md` or `<page>-archive.md`, or named with `--archive`). Warnings: `title-not-question`, `decide-extra-sentences`, `options-columns`, `rec-not-first`, `door-header-old` (the column is headed `Door`), `door-cell-old` (a cell starts `one-way` or `two-way`), `door-no-detail` (nothing follows the bold word), `why-missing`, `prose-list` (a heuristic).

Run it without `--only` to check every card on a page. `--strict` makes warnings fail; `--json` prints the findings as JSON; `--answer-tag <tag>` requires that tag on the answer line.

The checker reads shape, not truth. It cannot tell whether a figure was measured today, whether the door answer is honest, or whether the recommendation is right: those are Step 1 and Step 2, and they are yours.

## Step 5: reply

One line with the card's D number, its title and the page path, then the checker's result (`passes`, or the warnings left standing and why). Do not paste the card into the reply as a second copy; link to it.

## Red flags

| Thought | Reality |
|---|---|
| "The number is from this morning's message" | Measure it now or leave it out. |
| "Everyone knows what the layout list is" | Name the section in words and link it. |
| "This option is obviously reversible" | Then the cell says **No** and names the way back. |
| "A short sentence with five items reads fine" | Bullets. |
| "The checker passed, so the card is right" | The checker reads shape only. |

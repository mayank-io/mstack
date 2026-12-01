---
name: weekly
description: "Render the weekly portfolio report, or apply the decisions the user typed under one. Use when the user says \"render the weekly\", \"weekly report\", \"apply my weekly decisions\", \"what did the weekly propose\", \"re-render this week\", or when the weekly agent's run needs a hand. Not for changing one page's status by hand (project-portfolio:set-status, project-portfolio:set-note-status)."
argument-hint: "render [--week YYYY-Www] | decisions | mark"
---

# Weekly

Two commands of the plugin script. `weekly` collects the portfolio into one Markdown report for the ISO week that is due and writes it under the configured weekly folder. `decisions` reads the lines the user typed under a report (and mail replies the agent hands it) and applies each one exactly once through the same transitions every `set-*` skill uses.

Every vault-specific value comes from `~/.mstack/project-portfolio/config.toml`; the optional `[weekly]` table sets the folder, the stale-task threshold, the proposal and hygiene caps and the quiet window. If the script exits 2 with `config not found`, run `ccimprove:setup-config`, then have the user fill in `vault.path`.

## The report

`<[weekly].dir>/Weekly YYYY-Www.md` (`type: weekly-report`; the folder defaults to the value in `config-defaults/config.toml`), eleven numbered sections: Headline, Active projects, What moved, Blocked and waiting, Ideas review, Lessons, Next week, Unrouted and program inbox, Hygiene, Icebox and completed, and last `## 10. Decisions and overrides`. Section 10 holds, in order: a quote of what was applied since the previous report, a `Proposed` list of checkbox lines (`- [ ] n · <proposal>`), a hidden marker comment, then `Your lines`, where the user writes. **Everything above the marker is generated; everything below it belongs to the user and is never rewritten**, not even by `--force`.

A proposal is a line the script wrote from the data: a stale task to drop, an inbox idea to keep or park, a lesson to promote, a revive condition that passed, the open tasks of an icebox project. Ticking its box, or writing `ok 1,3`, applies the line as written; `2 drop: reason` retargets proposal 2 with a different action.

## Commands

```bash
P="${CLAUDE_PLUGIN_ROOT:?CLAUDE_PLUGIN_ROOT unset}/scripts/portfolio.py"
python3 "$P" weekly                       # render to stdout; nothing written
python3 "$P" weekly --apply               # write the file, the daily line, the register
python3 "$P" weekly --apply --force       # re-render an existing report, keeping its Decisions block
python3 "$P" weekly --week 2026-W49       # a past week, or the current one once it is due
python3 "$P" decisions                    # dry run: every line under the marker, what it would do
python3 "$P" decisions --apply            # apply, mark each line, write the ledger
python3 "$P" decisions --apply --json     # the same, with the report as the only stdout
```

The agent's flags (`--queue-pack`, `--pack-out`, `--from-pack`, `--model-pack`, `--fill-slots`, `--headline-out`, `--replies`, `--mark --keys`) belong to the scheduled run; by hand they are not needed.

## Steps

1. **Render.** Dry-run first and read the Hygiene section: it names pages the collectors could not read and what the report left out. Then `--apply`. Exit 3 means the week's file exists; `--force` re-renders it from today's data and keeps §10 as it stands.
2. **Let the user write.** Under the marker, one decision per line, `- ` bullets at column 0. The shapes:

   | Line | Does |
   |---|---|
   | `ok 1,3` or `ok all` | applies those proposals as written |
   | `2 drop: reason`, `2 keep`, `2 park until <date or condition>` | proposal 2 with another action |
   | `status [[Project - X]] paused until <date or condition>: reason` | `set-status`; `until` is required for paused and icebox and refused otherwise |
   | `milestone [[Project - X]]: text` | `set-milestone` |
   | `archive [[Project - X]]: reason` | `archive` |
   | `plan [[Project - X]]: text` | a dated `- [ ]` step under the page's Current State and Next Steps |
   | `idea [[X]] keep` / `park until …[: reason]` / `drop: reason` / `promote: [[Project - Y]][ milestone text]` | `set-note-status` on an idea |
   | `task [[X]] done` / `todo` / `keep` / `drop: reason` | `set-note-status` on a task |
   | `tasks [[Project - X]] keep` or `drop: reason` | every open task of that icebox or archived project, as the report froze them |
   | `lesson [[X]] promote to project\|repo-agents\|vault-agents\|memory` / `drop: reason` | `set-note-status` on a lesson |
   | `move [[X]] to [[Project - Y]]` | re-parent a task, idea or lesson |
   | `route 17 to <scope>` | re-route a held capture; the agent posts it to the queue and marks the line on its next run |
   | `candidate [[X]] no` | never propose this page again (`suppressed.json` in the weekly folder) |

   Wikilinks are the safe form; a bare name works when it resolves to exactly one page or alias, and an ambiguous name is reported rather than guessed.
3. **Apply.** `decisions` reads the newest eight weekly files that have been quiet for `quiet_minutes` (so a file the user is still typing in is left alone), applies every unmarked line, and appends an outcome to each: `· applied YYYY-MM-DD`, `· already so`, `· duplicate`, or `· not understood: <why>`. Dry-run first when the user is unsure; the diff shows every page that would change.
4. **Report.** Applied, already so, not understood, with the reason for each line that failed. A `not understood` line is left for the user to fix; the next run reads it again. Nothing is retried on its own.

## How it stays safe

- **Every decision has a key** (the week, the normalised text, its occurrence number) recorded in `.decisions-ledger.json` beside the reports. A line is applied once; a repeat of the same text in the same week is `duplicate`; a crash between writes leaves a re-run that finishes without applying anything twice.
- **Pages change only through the transitions**, with the same checks, history rows, daily lines and mirror tag as the `set-*` skills. The restore tag is `weekly-decisions-<week>`.
- **The report's own text is untrusted.** A model narration cannot carry a heading, a checkbox, a comment, a link with a URL or a line the grammar recognises; a frozen pack whose proposals differ from its data is refused (exit 8 or 2, nothing written).
- **The daily note** gets one `- weekly | decisions | n applied, m not understood | [[Weekly YYYY-Www]]` line per day, replaced in place as the count grows.

## Exit codes

| Code | Meaning | What to do |
|---|---|---|
| 0 | done, or the dry run was printed | report it |
| 2 | config, bad week, not yet due, bad arguments | quote the message |
| 3 | the week's report exists (`weekly`), or nothing to apply (`decisions`) | say so; `--force` for a re-render |
| 4 | vault unreadable, a write failed and was rolled back, the ledger or `suppressed.json` is not valid JSON | fix what it names; re-run once after a rollback |
| 5 | the mirror is locked | wait a minute, re-run once |
| 6 | git failed on the mirror | report, do not retry |
| 7 | a file changed between the plan and the write | re-run once |
| 8 | a generated input was refused: the model pack, the heading check, a report whose §10 cannot be verified | nothing written; the message names the file |
| 9 | unexpected | paste the traceback |

Full contract: the plugin README, "Weekly report" and "Decisions".

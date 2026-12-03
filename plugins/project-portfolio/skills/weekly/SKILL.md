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

A proposal is a line the script wrote from the data: a stale task to drop, an inbox idea to keep or park, a lesson to promote, an approved lesson to apply, a revive condition that passed, the open tasks of an icebox project. Ticking its box, or writing `ok 1,3`, applies the line as written; `2 drop: reason` retargets proposal 2 with a different action.

Lessons land in two steps, and the user sees the words before they land. §6 shows a `Lands as` column beside every inbox lesson: the first line of what promoting it to the proposed target would write, under which heading and in which file, or why it would not land. Once `lesson [[X]] promote to <target>` has set `approved`, §6 lists the lesson under `Ready to land` and §10 proposes `lesson [[X]] apply <code>`, where the code is the first 8 hex characters of the sha256 of the lesson's `rule:`. The `Lands as` text is frozen in the pack with the rest of the report.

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
   | `lesson [[X]] promote to project\|repo-agents\|vault-agents\|memory` / `drop: reason` | `set-note-status` on a lesson; an applied `promote to` is acknowledged with the ready line: `· applied <date> · ready: lesson [[X]] apply <code>; lands as: under <heading> in <file>: <first line>` (the first line is cut to fit, never inside a link) |
   | `lesson [[X]] apply <code>` | `promote-lesson --apply`: appends the rule under the target's managed heading and sets the lesson `promoted`. The code must match the lesson's rule now; an edited rule is `not applied: rule changed since the diff` and the next report proposes the new code. The code binds the rule only: the target files are derived again at apply from the project page as it is then (its `repos:` and their `PROJECT.md`), so the daily line and the ledger entry (`targets`, and `undo` for a memory target) name where it actually landed. `apply` alone, or `apply to <target>`, is not understood: the code is part of the decision and the target was chosen with `promote to` |
   | `move [[X]] to [[Project - Y]]` | re-parent a task, idea or lesson |
   | `route 17 to <scope>` | re-route a held capture; the agent posts it to the queue and marks the line on its next run |
   | `candidate [[X]] no` | stop proposing it for 90 days, in one of two lists chosen by the page's state when the line is applied: `structure:X` for a program or an active leaf (structure candidates, fold-back and programs in name only), `revive:X` for a paused or icebox leaf or a parked idea (revive candidates). Acknowledged `· applied <date> · structure|revive suppressed until <date>`, a `revive:` one with `(page is <state> now)`. Kept in `suppressed.json` in the weekly folder; a key without a prefix, written before the two lists, is read as `revive:`, and expired entries are dropped when the file is rewritten. Any other page is not understood |

   Wikilinks are the safe form; a bare name works when it resolves to exactly one page or alias, and an ambiguous name is reported rather than guessed.
3. **Apply.** `decisions` reads the newest eight weekly files that have been quiet for `quiet_minutes` (so a file the user is still typing in is left alone), applies every unmarked line, and appends an outcome to each: `· applied YYYY-MM-DD`, `· already so`, `· duplicate`, `· not understood: <why>`, or `· not applied: <why>` (understood, but the target refused it: a public repo, a branch, a dirty file, a changed rule). Dry-run first when the user is unsure; the diff shows every page that would change.
4. **Report.** Applied, already so, not understood, not applied, with the reason for each line that failed. A `not understood` line is left for the user to fix; the next run reads it again. A `not applied` line is final for that week; the proposal comes back next week. A line whose write found a file changed since its plan is left unmarked and unledgered and named under `rolled_back` and in the hygiene list; the other lines land, the day's summary line is rewritten from them, and the run exits 7 so the next run reads that line, or the reply it came in, again. When that line is marked, the decisions an earlier run already landed are reported with it as applied, so the line is acknowledged once. `weekly --apply` stops with 7 before rendering when one of its pending decisions was rolled back.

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
| 7 | a file changed between the plan and the write; for `decisions`, the sets that could land did, and the rest are read again | re-run once (the weekly agent does so next hour, keeping replies held) |
| 8 | a generated input was refused: the model pack, the heading check, a report whose §10 cannot be verified | nothing written; the message names the file |
| 9 | unexpected | paste the traceback |

Full contract: the plugin README, "Weekly report" and "Decisions".

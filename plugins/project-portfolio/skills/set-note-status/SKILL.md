---
name: set-note-status
description: "Change the status of a task, idea or lesson note (done, todo, dropped, parked, promoted, approved …), move it under another project, or record that it was kept, through the portfolio script. Use when the user says \"mark task X done\", \"drop idea Y\", \"park Z until March\", \"promote this lesson to memory\", \"move task X to project Y\". Not for project pages (project-portfolio:set-status)."
argument-hint: "<note> [<status>] because <reason> [--revive-when T] [--project [[Project - X]]]"
---

# Set Note Status

Change the `status` of one task, idea or lesson note with the plugin script, which also prepends a row to the note's `## Status history` table (created when the note has none) and adds one line to today's daily note. The weekly decisions use the same command, so a change made here and a change typed under a weekly report leave the same three records.

Every vault-specific value comes from `~/.mstack/project-portfolio/config.toml`; the per-type vocabularies are `vocab.task_statuses`, `vocab.idea_statuses` and `vocab.lesson_statuses`. If the script exits 2 with `config not found`, run `ccimprove:setup-config`, then have the user fill in `vault.path`.

## Input

`$ARGUMENTS`: the note (basename or alias), the new status, the reason, and any of:

| Flag | For | Meaning |
|---|---|---|
| `--revive-when T` | an idea going to `parked` | a date or condition; refused on other types, cleared when the idea leaves `parked` |
| `--project "[[Project - X]]"` | any note | move it under that project or program page; the status is optional when this alone changes |
| `--promote-to project\|repo-agents\|vault-agents\|memory` | a lesson | where the rule goes |
| `--promoted-to "[[…]]"` | an idea or lesson | where it went |
| `--keep` | any note | a `kept` history row only, once a day; no status |

## Steps

1. Dry-run and show the user the diff:

   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT:?CLAUDE_PLUGIN_ROOT unset}/scripts/portfolio.py" set-note-status "<note>" "<status>" --reason "<reason>"
   ```

2. If the diff is what the user meant, add `--apply`.
3. Report one line: the note, old → new value, the restore tag the script printed or `no mirror tag`, and that the daily line went into today's note.

## Exit codes

Shared with every `portfolio.py` command: 0 done or dry-run printed; 2 bad argument, config, note or value (the message names the vocabulary); 3 already so; 4 write failed and rolled back, or the daily note cannot be created; 5 mirror locked; 6 git failed; 7 a file changed since the plan; 9 unexpected. Archived and completed targets for `--project` are refused (2).

## Rules

- **Never edit the frontmatter, the history table or the daily-note line by hand.** `project-portfolio:lint` checks they agree.
- **Dry-run first, read the diff, then `--apply`.**
- `--reason` is the audit record: the user's own words, never empty. `--by` is `user` (default), `weekly`, `triage`, `user via weekly` or `session:<name>`.

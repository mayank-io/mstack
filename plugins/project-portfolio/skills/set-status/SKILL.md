---
name: set-status
description: "Change a project page's status to active, paused, icebox or completed through the portfolio script. Use when the user says \"pause X\", \"icebox X\", \"resume X\", \"X is back on\", \"mark X completed\", \"set X to paused\". Not for archiving (project-portfolio:archive) and not for reporting where a project stands (dev:complete-status)."
argument-hint: "<page> <status> because <reason>"
---

# Set Status

Change the `status` of one project page with the plugin script, which also writes `status_since`, prepends a row to the page's `## Status history` table and adds one line to today's daily note.

Every vault-specific value comes from `~/.mstack/project-portfolio/config.toml`. If the script exits 2 with `config not found`, run `ccimprove:setup-config` (it seeds the file from the plugin's `config-defaults/`), then have the user fill in `vault.path` and, if they keep a git mirror, `vault.git_dir`. Do not guess paths.

## Input

`$ARGUMENTS`: the page (basename, with or without the `Project - ` prefix), the new status, the reason, and for `paused` or `icebox` the revive condition. Example: `"Example App" icebox because the work moved to another repo, revive when the client signs`. If the status is `archived`, use `project-portfolio:archive`; the script refuses it here because archiving also moves the page.

**`paused` and `icebox` take `--revive-when "<date or condition>"`**, written to the page's `revive_when` key and shown in the register; `lint` warns when it is missing, and the weekly report proposes reviving a page whose dated condition has passed. The same flag on a page already paused or iceboxed replaces the condition and records the change as its own history row. On any other status it is refused (exit 2). `active` and `completed` clear the key.

## Steps

1. Dry-run and show the user the diff:

   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT:?CLAUDE_PLUGIN_ROOT unset}/scripts/portfolio.py" set-status "<page>" "<status>" --reason "<reason>" [--revive-when "<date or condition>"]
   ```

2. If the diff is what the user meant, apply:

   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT:?CLAUDE_PLUGIN_ROOT unset}/scripts/portfolio.py" set-status "<page>" "<status>" --reason "<reason>" --apply
   ```

3. Report one line: the page, old → new value, the restore tag the script printed (`restore point: tag pre-set-status-<stamp>`) or `no mirror tag` when none is configured, and that the daily line went into today's note under the configured heading.

Valid statuses come from `vocab.statuses` in the config; exit 2 lists them when the value is wrong. Program pages carry no status (exit 2).

## Exit codes

| Code | Meaning | What to do |
|---|---|---|
| 0 | done, or the dry-run diff was printed | report it |
| 2 | bad argument, config, page or value; nothing written | quote the message: it names the key, page or value |
| 3 | the value is already set and the history row agrees | say so; nothing to do. When the key is right but the history has no row or disagrees, the same command records the row instead (reason suffixed `(recorded; value unchanged)`), which is how lint findings on pre-script pages are repaired |
| 4 | the write failed and was rolled back, the daily note is missing and so is the template, the heading block is missing, or a config or permissions problem | `originals were restored`: re-run once. `daily note missing` with `template is missing`: the vault has no daily-note template at `triage.daily_template`; create today's note by the vault's convention, then re-run (when the template exists the script creates the note itself). `no '<heading>' block`: add the heading, re-run. Anything else (vault path, permissions): report it |
| 5 | the mirror is locked by another writer | a message ending `try again` or `try again in a minute`: wait a minute, re-run once. A message ending `by hand`: do what it says; it names the lock directory |
| 6 | git failed on the mirror before any write (not a git dir, git missing, status/add/commit/tag failed) | git or the config is broken; report, do not retry |
| 7 | a file changed, or appeared, between the plan and the write; nothing written | re-run once (`changed since the plan`, `appeared since the plan`) |
| 9 | unexpected failure, or a rollback that could not complete | if the message names files that could not be restored, restore them from the `restore point` tag the run printed before anything else; otherwise paste the traceback |

## Rules

- **Never edit the frontmatter, the history table or the daily-note line by hand**, not even to tidy up after the script. The script is the only writer of those three records; `project-portfolio:lint` checks they agree. When they disagree, re-running the `set-*` command with the intended value records the missing row (see exit 3).
- **Dry-run first, read the diff, then `--apply`.** The dry-run shows the two files that will change (the page, and today's daily note).
- With a mirror configured, `--apply` first commits any uncommitted edits to those pages on the mirror and tags it `pre-<command>-<stamp>`; that tag is the undo.
- `--reason` is the audit record: the user's own words or a one-line why, never empty.
- `--by` is `user` when the user asked, the name of the job that proposed it (`weekly`, `triage`), `user via weekly` for a decision the user typed into a weekly report, or `session:<name>` when a coding session proposes it and the user approves. Anything else is exit 2: the set is `vocab.bys` in the config plus the `session:` form.

Full contract, including every exit code: the plugin README.

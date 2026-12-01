---
name: archive
description: "Archive a project page through the portfolio script: status archived plus a move into the archived folder. Use when the user says \"archive X\", \"X is over\", \"we will not do X\", \"kill X\", \"X is dead\". Not for pausing or iceboxing (project-portfolio:set-status) and not for program pages, which the script refuses."
argument-hint: "<page> because <reason>"
---

# Archive

Set `status: archived` on one project page, record the history row and daily-note line, and move the page into the configured archived folder. Inbound wikilinks keep resolving because Obsidian links by basename. A page that is already `archived` but still sits outside the folder is only moved: no new history row, and the daily line reads `moved: archived → archived`.

Every vault-specific value comes from `~/.mstack/project-portfolio/config.toml`. If the script exits 2 with `config not found`, run `ccimprove:setup-config` (it seeds the file from the plugin's `config-defaults/`), then have the user fill in `vault.path` and, if they keep a git mirror, `vault.git_dir`. Do not guess paths.

## Input

`$ARGUMENTS`: the page and the reason. Example: `"Example App" because the market moved on`.

## Steps

1. Dry-run and show the user the diff (its header shows the move as `--- old path` / `+++ new path`):

   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT:?CLAUDE_PLUGIN_ROOT unset}/scripts/portfolio.py" archive "<page>" --reason "<reason>"
   ```

2. If that is what the user meant, apply:

   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT:?CLAUDE_PLUGIN_ROOT unset}/scripts/portfolio.py" archive "<page>" --reason "<reason>" --apply
   ```

3. Report one line: the page, its new path, the restore tag (`restore point: tag pre-archive-<stamp>`) or `no mirror tag`, and that the daily line went into today's note.

A program page exits 2: archive or move its leaves first, then the user deletes the program page by hand.

## Exit codes

| Code | Meaning | What to do |
|---|---|---|
| 0 | done, or the dry-run diff was printed | report it |
| 2 | bad page or config, a program page, or the destination already exists; nothing written | quote the message; for a destination in the way, name the file to the user |
| 3 | already archived and already in the folder | say so; nothing to do |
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

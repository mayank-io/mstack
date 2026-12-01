# Project Portfolio Plugin

Scripted state transitions for a project portfolio kept as Markdown pages in a notes vault. Every change of `status`, `milestone`, `program` or `area` on a project page goes through one script, so each change leaves three records that `lint` can check against each other:

1. the frontmatter key on the page;
2. a row in the page's `## Status history` table (`| Date | From | To | Reason | By |`, newest first);
3. one line in the day's daily note, under its `## Notes` block.

Dry-run is the default. A command prints the unified diff of every file it would change and writes nothing; `--apply` re-checks that no file changed since the diff was made, tags the vault's git mirror `pre-<command>-<UTC stamp>` (when a mirror is configured), then writes all files or none. The daily line names the tag.

## Subcommands

| Subcommand | Role |
|---|---|
| `set-status` | change `status` (and `status_since`) within the configured vocabulary |
| `set-milestone` | change the current milestone |
| `set-program` | move a page under another program page (`type: program`) |
| `set-area` | change the area within the configured vocabulary |
| `archive` | `status: archived` and move the page to the archived folder |
| `lint` | check pages, history rows and repo contracts against each other (Phase 3) |
| `register` | generate the portfolio register page from frontmatter and repo contracts (Phase 3) |

```
python3 scripts/portfolio.py set-status "Example" paused --reason "waiting on the client"
python3 scripts/portfolio.py set-status "Example" paused --reason "waiting on the client" --apply
python3 scripts/portfolio.py set-program "Example" "Program - Platform" --reason "regrouped" --by weekly --apply
python3 scripts/portfolio.py archive "Old Thing" --reason "will not be done" --apply
```

## Contract: `~/.mstack/project-portfolio/config.toml`

The script is generic. Everything about your vault comes from this file; a missing key stops the command with its name. Copy `config-defaults/config.example.toml` there and fill it in.

| Key | Meaning |
|---|---|
| `vault.path` | absolute path to the vault |
| `vault.git_dir` | git dir of the vault mirror used for restore tags; empty disables tagging |
| `vault.projects_dir`, `vault.archived_dir` | where project and program pages live, and where archived ones go |
| `vault.daily_notes_dir`, `vault.daily_notes_heading` | the daily note folder (`YYYY-MM-DD.md`) and the block the line is inserted into |
| `vault.register_page` | the page `register` writes |
| `pages.project_prefix`, `pages.program_prefix` | file-name prefixes; a page is found by its basename with or without them |
| `vocab.statuses`, `vocab.areas` | allowed values; `statuses` must include `archived` |
| `vocab.history_heading` | the heading of the per-page history table |

## Rules the script enforces

- Program pages (`type: program`) carry no `status` or `milestone`; the command refuses.
- A value equal to the current one is exit 3 and writes nothing.
- Frontmatter edits are line-surgical: only the owned key's value changes; a trailing `# comment` on the line, the rest of the file, a BOM and CRLF line endings are kept. Keys with list or block values, or that appear twice, are refused rather than corrupted.
- Only pages with `type: project` or `type: program` are touched; a task or doc note with the same basename is refused.
- Wikilinks are written by basename only (`"[[Program - X]]"`), never with a folder inside the brackets.
- The daily-note line goes after the last `- ` item of the configured block, never at the end of the file.
- With a mirror configured, `--apply` takes the mirror's `writer.lock` (a `mkdir` lock with an `owner` pid file, shared with any other writer to the mirror) across the tag and the write; a lock held by a live process is exit 5. Before tagging, uncommitted edits to the touched pages are committed so the tag is a true restore point.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | done, or dry-run printed |
| 2 | bad arguments, config or page; nothing written |
| 3 | no change needed |
| 4 | vault, page or daily note not in a writable state; a file changed mid-run, or a write failed and the originals were restored |
| 5 | mirror locked or git failed before any write |
| 9 | unexpected failure |

## Tests

```
uv run --group dev pytest plugins/project-portfolio -q
```

One test per row of the smoke table and one per helper; every test builds a throwaway vault under a temp directory.

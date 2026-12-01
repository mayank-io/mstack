# Project Portfolio Plugin

Scripted state transitions for a project portfolio kept as Markdown pages in a notes vault. Every change of `status`, `milestone`, `program` or `area` on a project page goes through one script, so each change leaves three records that `lint` can check against each other:

1. the frontmatter key on the page;
2. a row in the page's `## Status history` table (`| Date | From | To | Reason | By |`, newest first; a page without the table gets it just before its `## Notes` heading, or at the end);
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
| `lint` | check every project and program page: schema, history agreement, program rules, repo contract, mirror hygiene; writes nothing |
| `register` | generate the register page (`vault.register_page`) from frontmatter, each repo's `PROJECT.md` and git |

```
python3 scripts/portfolio.py set-status "Example" paused --reason "waiting on the client"
python3 scripts/portfolio.py set-status "Example" paused --reason "waiting on the client" --apply
python3 scripts/portfolio.py set-program "Example" "Program - Platform" --reason "regrouped" --by weekly --apply   # --by: vocab.bys or session:<name>
python3 scripts/portfolio.py archive "Old Thing" --reason "will not be done" --apply
```

## Contract: `~/.mstack/project-portfolio/config.toml`

The script is generic. Everything about your vault comes from this file; a missing key stops the command with its name. `ccimprove:setup-config` seeds it from `config-defaults/config.toml`; then fill in `vault.path` and, if you keep a git mirror, `vault.git_dir`.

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
| `vocab.inputs_heading` | the heading whose dated `- YYYY-MM-DD` lines feed the register's `Last touched` |

## Rules the script enforces

- Program pages (`type: program`) carry no `status` or `milestone`; the command refuses.
- A value equal to the current one is exit 3 and writes nothing, unless the history table disagrees (no row for that field, or its newest row names another value): then the row is recorded with the reason suffixed `(recorded; value unchanged)`, `status_since` is filled if missing, and the key is left as it is. This is how pages that predate the script get their first row.
- Frontmatter edits are line-surgical: only the owned key's value changes; a trailing `# comment` on the line, the rest of the file, a BOM and CRLF line endings are kept. Keys with list or block values, or that appear twice, are refused rather than corrupted.
- Only pages with `type: project` or `type: program` are touched; a task or doc note with the same basename is refused.
- Wikilinks are written by basename only (`"[[Program - X]]"`), never with a folder inside the brackets.
- The daily-note line goes after the last `- ` item of the configured block, never at the end of the file.
- With a mirror configured, `--apply` takes the mirror's `writer.lock` (a `mkdir` lock with an `owner` pid file, shared with any other writer to the mirror) across the tag and the write; a lock held by a live process is exit 5. Before tagging, uncommitted edits to the touched pages are committed so the tag is a true restore point.

## Lint

One finding per stdout line, `ERROR | <page> | <check> | <message>` or `WARN | ...`; the count goes to stderr. Exit 1 when any ERROR, else 0.

| Check | ERROR | WARN |
|---|---|---|
| `schema` | project page: `status` not in vocab, `status_since` missing or not a date, `area` missing or not in vocab; any owned key that is a list, block or duplicate | |
| `history` | `status` with no history row; `status`, `program`, `area` or `milestone` differing from the newest row's `To` for that field | `milestone` with no row |
| `program` | a program page carrying `status`, `status_since`, `milestone`, `goal` or `repos`; `program:` pointing at a missing page or a non-program page; a leaf whose `area` differs from its program's; a cycle of programs | a program with fewer than two active children (leaves or nested programs that are not `archived`) |
| `repo` | a repo in `repos:` whose `PROJECT.md` is malformed, lacks `name` or `vault_pages`, does not list the page, or lists a program page | repo path not found; a relative path (typo?); no `PROJECT.md` (public repos carry none) |
| `duplicate` | two pages with the same basename under the projects dir | |
| `mirror` | with `vault.git_dir` set: tracked files matched by the mirror's ignore rules | |

`program` and `area` with no history row are accepted: they are set when a page is created. `milestone: ""` counts as absent. `set-program` refuses a target that would close a cycle, and `archive` refuses program pages.

## Register

`register` renders one table per area (vocab order, then `unclassified`): programs as header rows with their leaves indented by `↳`, then leaves with no program; within a group, statuses in vocab order. Columns: Area, Program, Project, Status, Page, Repos, Beads, Goal, Current milestone, Last touched, Revive when. `Last touched` is the newest of the page's modification date, the newest commit across the page's `repos:` that exist on this machine, and the last dated `- YYYY-MM-DD` line under `vocab.inputs_heading`; all dates are local, like `status_since`. `Beads` comes from `PROJECT.md`. Dry-run prints the diff; `--apply` writes the one generated page atomically (no mirror tag: a generated page needs no restore point). `register` refuses to overwrite a page it did not generate (exit 4); a dry-run still renders when pages are duplicated or unreadable, with the findings on stderr, but `--apply` then refuses (exit 2, naming the pages) unless `--force` is given; programs caught in a cycle are listed as roots with a warning. A run whose only difference is the generation date is a no-op: stdout stays empty, stderr says `register: no change`, exit 0.

## Triage: `triage.py`

`triage.py` is the deterministic half of capture triage: grammar, resolver, router and daily-line logger. A worker (outside this plugin) feeds it one capture and files the result; the skill `project-portfolio:triage` runs it by hand.

| Subcommand | Does | Writes |
|---|---|---|
| `parse --subject S [--body-file F] [--attachment [NAME]]` | first line → `{type, scope, tags, title, url, body_clip, error}` | nothing |
| `parse --correction --body-file F` | a reply's first unquoted line → `{mode: none\|drop\|type\|line\|error\|scope, value, scope}`; `drop` only for `drop`, `drop it`, `drop this` | nothing |
| `resolve SCOPE` | area, or a `type: project\|program` page by basename (with or without prefix) or `aliases`, case-insensitive → `{kind, page, area, status, error}` | nothing |
| `route --subject S …` | parse + resolve + the routing matrix → adds `held_reason, target_page, target_dir, needs_browser, icebox` | nothing |
| `log --kind K --note N [--target T] --item ID [--by B] [--today D]`, or `--held REASON` | `- capture \| [[N]] \| K → [[T]] \| item ID \| B` (or `- capture \| held \| K \| REASON \| item ID \| B`) under `vault.daily_notes_heading`, creating the day's note from `triage.daily_template` when missing (the heading is appended when the template lacks it; no template → exit 4, never a made-up note); one atomic write; idempotent on the exact line within the day; note, target and by may not carry control characters, `\|`, `[[` or `]]`, while the held reason is made safe (brackets unpaired, `\|` escaped); `clip` only with `--held` | the daily note |

Routing: a `todo` with no program or project is held; every other type files with the area recorded when only an area was given (a leaf without an `area` takes its program's). Archived and completed targets hold, as does a matched page with a malformed `status`, `area` or `type` key or a duplicated basename; an icebox target routes with `icebox: true`. A clip with a URL sets `needs_browser: true`. `route` carries a `held_code` (`no_type`, `empty_title`, `extra_word`, `clip_without_content`, `unknown_scope`, `ambiguous_scope`, `archived_target`, `completed_target`, `page_fault`, `todo_needs_target`) for callers to branch on, and `has_attachment`. The separator is the first `:` outside a URL and `10:30`, or the first `.` that ends a word other than an abbreviation (`Dr.`, `e.g.`). Exit codes: 0, 2 (arguments or config), 4 (`log` could not write; no file is left behind), 7 (the daily note changed between read and write; re-run), 9.

Optional `[triage]` keys (defaults shown in `config-defaults/config.toml`): `type_aliases` (extra words per type, added to the defaults; a word belongs to one type and may not be an area name or `drop`), `tasks_dir`, `ideas_dir`, `lessons_dir`, `biz_ideas_dir`, `daily_template`. The table is validated with the rest of the config, so a bad key stops every command.

## Repo contract: `PROJECT.md`

```markdown
---
name: my-repo
vault_pages:
  - "[[Project - Something]]"
beads: my-repo   # optional
---
```

`vault_pages` names leaf (project) pages only, never a program page.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | done, or dry-run printed, or lint clean |
| 1 | lint found at least one ERROR |
| 2 | bad arguments, config or page; nothing written |
| 3 | no change needed |
| 4 | vault, page or daily note not in a writable state (the daily note is created from `triage.daily_template` when missing; no template is exit 4), or a write failed and the originals were restored |
| 5 | mirror locked by another writer; nothing written |
| 6 | git failed on the mirror before any write |
| 7 | a file changed, or appeared, between the plan and the write; nothing written, re-run |
| 8 | a generated input was refused (the weekly model pack or heading check; from M3) |
| 9 | unexpected failure |

## Layout

| File | Holds |
|---|---|
| `scripts/portfolio.py` | the CLI: argument parsing and `main` |
| `scripts/portfolio_transitions.py` | the page transitions (`set-*`, `archive`) as a typed API: `transition` plans onto a `WorkingSet` (several compose on one page or one daily note), `run_plan` locks, tags and writes |
| `scripts/portfolio_core.py` | config, frontmatter pages, history table, daily note, mirror lock, git, the all-or-none writer |
| `scripts/portfolio_report.py` | the page inventory, `lint` and `register` |
| `scripts/triage.py` | capture grammar, resolver, router and the `capture` daily line (see Triage) |

The modules import each other by name; `portfolio.py` puts its own directory on `sys.path`, so it also runs under `python3 -I`. A job that wants the reports without the CLI adds `scripts/` to `sys.path`, imports `portfolio_report`, and passes the `Change` that `plan_register` returns to `portfolio_core.write_changes` to write it.

## Tests

```
uv run --group dev pytest plugins/project-portfolio -q
```

One test per row of the smoke table and one per helper; every test builds a throwaway vault under a temp directory.

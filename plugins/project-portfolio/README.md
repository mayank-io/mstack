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
| `set-note-status` | change the status of a task, idea or lesson note, move it under another page, or record a `kept` row (see Note status) |
| `weekly` | render the week's portfolio report (see Weekly report) |
| `decisions` | apply the decisions typed under a weekly report or mailed back as replies (see Decisions) |
| `idea-why` | `--pack-out`: the frozen evidence pack for this week's `exploring` ideas (`[ideas].why_per_week`, oldest first); `--from-pack --model-pack --apply`: write the model's Why and Why-not into each idea note's slot blocks once, set `why_drafted` (exit 8 and nothing written on any unsafe fragment) |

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
- `paused` and `icebox` take `--revive-when "<date or condition>"`, written to `revive_when`; `lint` warns when a paused or icebox page lacks it. The same flag on an already paused or iceboxed page replaces the condition with its own history row; on any other status it is refused, and `active` and `completed` clear the key.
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
| `parse --subject S [--body-file F] [--attachment [NAME]]` | first line → `{type, scope, tags, title, url, body_clip, body, inherited, share_candidate, error, error_code}` | nothing |
| `parse-many --subject S [--body-file F] [--attachment [NAME]]` | the whole mail → `{children: [parse fields + body, inherited], points: [{text, child}], error, error_code}`: one child per grammar line (subject first; a body line is grammar when it is a URL alone or a type word followed by `,` or `:`), bullet lines that are not grammar are points on the preceding child, prose is the body of a `clip`, `note` or `lesson` child and a point otherwise; capped by `[capture]` | nothing |
| `parse --correction --body-file F` | a reply's first unquoted line → `{mode: none\|drop\|type\|line\|error\|scope, value, scope}` (the M2 shape; `drop` only for `drop`, `drop it`, `drop this`) | nothing |
| `parse-corrections --body-file F` | a reply, every unquoted line → a list of `{mode: none\|resume\|drop\|type\|line\|add\|scope\|point\|error, value, scope, child, capture}`; `drop [n]`, `<n> <alias\|type\|URL\|line>` (also `<n>.`) aim at child n; `<n>. text` is numbering; quoted text skipped wherever it is | nothing |
| `resolve SCOPE` | area, or a `type: project\|program` page by basename (with or without prefix) or `aliases`, case-insensitive → `{kind, page, area, status, error}` | nothing |
| `route --subject S …` | parse + resolve + the routing matrix → adds `held_reason, target_page, target_dir, needs_browser, icebox` | nothing |
| `log --kind K --note N [--target T] --item ID [--by B] [--today D]`, or `--held REASON` | `- capture \| [[N]] \| K → [[T]] \| item ID \| B` (or `- capture \| held \| K \| REASON \| item ID \| B`) under `vault.daily_notes_heading`, creating the day's note from `triage.daily_template` when missing (the heading is appended when the template lacks it; no template → exit 4, never a made-up note); one atomic write; idempotent on the exact line within the day; note, target and by may not carry control characters, `\|`, `[[` or `]]`, while the held reason is made safe (brackets unpaired, `\|` escaped); `clip` and `note` only with `--held` (both are logged by their ingest line) | the daily note |

Routing: a `todo` with no program or project is held; every other type files with the area recorded when only an area was given (a leaf without an `area` takes its program's). Archived and completed targets hold, as does a matched page with a malformed `status`, `area` or `type` key or a duplicated basename; an icebox target routes with `icebox: true`. A clip with a URL sets `needs_browser: true`. `route` carries a `held_code` (`no_type`, `empty_title`, `extra_word`, `clip_without_content`, `unknown_scope`, `ambiguous_scope`, `archived_target`, `completed_target`, `page_fault`, `todo_needs_target`) for callers to branch on, and `has_attachment`. The separator is the first `:` outside a URL and `10:30`, or the first `.` that ends a word other than an abbreviation (`Dr.`, `e.g.`). Exit codes: 0, 2 (arguments or config), 4 (`log` could not write; no file is left behind), 7 (the daily note changed between read and write; re-run), 9.

Optional `[triage]` keys (defaults shown in `config-defaults/config.toml`): `type_aliases` (extra words per type, added to the defaults; a word belongs to one type and may not be an area name or `drop`), `tasks_dir`, `ideas_dir`, `lessons_dir`, `biz_ideas_dir`, `clippings_dir` (where `note` captures go), `daily_template`. Optional `[capture]` keys: `max_children` (6), `max_points` (20), `digest` (`off` or `daily`), `receipt_hidden_tags` (tag names a capture receipt leaves out because they say how a note arrived, not what it is about; default `clippings`, `inbox`, `x-post`, `linkedin-post`, `youtube`, `article`, `reading`). Both tables are validated with the rest of the config, so a bad key stops every command. Optional M4 tables, also validated at load: `[lessons]` (where an approved lesson may land: `memory_dir` and `undo_dir`, absolute, outside the vault and not symlinks, `undo_dir` required with `memory_dir`; `public_repos`; the four headings; `vault_max`), `[ideas]` (`why_per_week`, the excerpt and fragment sizes, and `exclude_dirs`: vault-relative folders never read for evidence; the daily notes, the weekly reports, hidden folders, symlinked folders and any note with `private: true` are always left out) and `[structure]` (the signal store, a `.json` file under `[weekly].dir`, and its thresholds). Defaults are in `config-defaults/config.toml`. A decision whose target refuses it (exit 10) is marked `not applied: <reason>` on its line and is final for that week.

## Note status: `set-note-status`

`set-note-status <note> [<status>] --reason R [--by B] [--revive-when T] [--project "[[Project - X]]"] [--promote-to T] [--promoted-to L] [--keep] [--apply]` is the `set-status` of task, idea and lesson notes (`type: task | idea | lesson`, found by basename or `aliases`). The status is validated against `vocab.task_statuses`, `vocab.idea_statuses` or `vocab.lesson_statuses` (defaults in `config-defaults/config.toml`), and is optional when `--project` alone changes (a move) or `--keep` is given (a `kept` row, once a day). `--revive-when` is an idea field (refused elsewhere) and is cleared when the idea leaves `parked`; `--promote-to` is a lesson field; `--promoted-to` an idea or lesson field. A target page for `--project` that is archived or completed is refused. The note gets a `## Status history` row (the table is created before `## Notes`, or at the end, when the note has none) and the day gets a daily line, like every other transition.

## Weekly report: `weekly`

`weekly [--now T] [--week YYYY-Www] [--apply] [--force] [--no-model | --model-pack F] [--queue-pack F] [--pack-out F] [--from-pack F] [--fill-slots] [--headline-out F] [--json]` renders `Weekly YYYY-Www.md` (`type: weekly-report`) in `[weekly].dir` for the ISO week that is due. Without `--apply` the report goes to stdout; with it the file, the daily line and the register are written, exit 3 when the week's file already exists, `--force` re-renders from today's data and keeps `## 10. Decisions and overrides` byte for byte.

Sections 1 to 9 and 11 are collected from the pages: active projects per area with their last change, what moved (history rows, commits across `repos:`, Inputs lines), blocked and waiting (`**Waiting on you:**`), ideas and lessons in inbox, next week's planned steps, the unrouted captures and program inbox (from the `--queue-pack` the agent writes), hygiene (what could not be read, capped by `hygiene_cap`), icebox and completed. Section 10 holds, in order: `> Applied since last report`, the `Proposed` checkbox list (`- [ ] n · <line>`, capped by `proposal_cap`: stale tasks past `stale_task_days`, inbox ideas, inbox lessons, revive conditions that passed, the open tasks of icebox and archived projects), a marker comment `<!-- decisions YYYY-Www <hex> -->`, and `Your lines`. Everything below the marker belongs to the user and is never rewritten.

The agent's pipeline is frozen packs: `--pack-out` writes the collected data as JSON; `--from-pack` renders from it (the proposals are rebuilt from the pack's data and a pack whose proposal lines differ is refused, exit 2); `--model-pack` carries up to four model-written fragments (`headline`, `project_detail`, `ideas_proposed`, `next_week`, each ≤ 4000 characters) that fill `<!-- slot: name -->` blocks, with `--fill-slots` replacing the slots of an existing file in place. A fragment is refused as a whole (exit 8, nothing written) on an ATX heading, a setext underline, an HTML comment or tag, an Obsidian comment, a math block, a reference definition, a checkbox-shaped line, a link or image with a URL, an autolink or bare URL, an embed, an unbalanced fence, a carriage return, NUL, or a line the decisions grammar recognises; after filling, the set of `## n.` headings must be unchanged with `## 10.` last. `--headline-out` writes the mail body (headline, the proposals as numbered text, open items); `--json` prints `{week, path, narrated, proposals, hygiene, stale_tasks, batch_tasks}`.

The ledger `.decisions-ledger.json` in the weekly folder records, per week, the proposal lines as numbered (so a reply to the mail resolves `ok 3` to the line the user saw) and the frozen task paths behind each `tasks` proposal; `suppressed.json` beside it maps `structure:<page>` and `revive:<page>` keys to the date a `candidate [[X]] no` holds until (90 days); a key without a prefix, written before the two lists, is read as `revive:`.

## Decisions: `decisions`

`decisions [--now T] [--apply] [--replies F] [--mark --keys F] [--json]` reads every `- ` line at column 0 below the marker of the newest eight weekly files that have been quiet for `[weekly].quiet_minutes`, plus the replies in `--replies` (`[{id, body, outbox_id, week}]`; `week` null makes `ok n` and `n <verb>` lines in that reply `not understood`, other lines still apply). Each line is one decision in this grammar (wikilinks are the safe form; a bare name must resolve to exactly one page or alias, and an ambiguous one is reported, not guessed):

| Line | Transition |
|---|---|
| `ok 1,3`, `ok all`; a ticked `- [x] n · …` whose text matches the recorded proposal | the proposals as written |
| `2 drop: reason`, `2 keep`, `2 park until <date or condition>`, `2 paused until …: reason` | proposal 2 with another action |
| `status [[Project - X]] <status>[ until <date or condition>][: reason]` | `set-status`; `until` required for paused and icebox, refused otherwise |
| `milestone [[Project - X]]: text` | `set-milestone` |
| `archive [[Project - X]]: reason` | `archive` |
| `plan [[Project - X]]: text` | a `- [ ] YYYY-MM-DD (weekly): text` step appended to the list under the page's Current State and Next Steps, with its `**Last updated:**` bumped |
| `idea [[X]] keep` / `park until …[: reason]` / `drop: reason` / `promote: [[Project - Y]][ milestone text]` | `set-note-status` |
| `task [[X]] done` / `todo` / `keep` / `drop: reason` | `set-note-status` |
| `tasks [[Project - X]] keep` or `drop: reason` | each frozen task path of that proposal (missing, moved out of the tasks folder, already done or dropped, and refused ones are counted, not errors) |
| `lesson [[X]] promote to project\|repo-agents\|vault-agents\|memory` / `drop: reason` | `set-note-status` |
| `move [[X]] to [[Project - Y]]` | `set-note-status --project` |
| `route <item> to <scope>` | reported in `--json` as `routes: [{item, scope, key, source}]` for the agent to post; `--mark --keys [{key, result}]` then writes the outcome (`routed`, or `not applied: <status>`) to the ledger and the marker to the line once the file is quiet |
| `candidate [[X]] no` | stop proposing it for 90 days, in one of two lists chosen by the page's state when the line is applied: `structure:X` for a program or an active leaf (structure candidates, fold-back and programs in name only), `revive:X` for a paused or icebox leaf or a parked idea (revive candidates). Acknowledged `· applied <date> · structure|revive suppressed until <date>`, a `revive:` one with `(page is <state> now)`. Kept in `suppressed.json` in the weekly folder; a key without a prefix, written before the two lists, is read as `revive:`, and expired entries are dropped when the file is rewritten. Any other page is not understood |

Every decision has a key: the week, the normalised line (NFC, invisible and control characters removed, smart quotes and dashes folded) and its occurrence number in the file, or the reply id and line number; proposals share one key between a ticked box and `ok n`. The ledger maps keys to outcomes and is written last in every change set, after the pages, the daily note and the marked report. A key that is `applied`, `already so`, `duplicate` or `not applied` is never read again; `not understood` is re-parsed on every run so the user can fix the line in place. Each applied or refused line gets one outcome suffix (`· applied YYYY-MM-DD`, `· already so`, `· duplicate`, `· not understood: <why>`, `· not applied: <why>`), written once per line even when the line held several decisions. Free text in a decision (reason, plan step, milestone, condition) is neutralised before it lands on a page: comments, embeds, tags and HTML are escaped, wikilinks kept, length bounded.

Writes go through the same lock, tag (`weekly-decisions-<weeks>`, or `-replies`) and all-or-none writer as the transitions; a run whose only decisions are routes still waiting for `--mark` takes no lock and makes no tag. The day's daily note gets one `- weekly | decisions | n applied, m not understood | [[Weekly YYYY-Www]]` line, replaced in place as the counts grow; replies are journalled in the ledger under their mail id, so a reply is read once. A crash between any two writes leaves a re-run that applies each decision exactly once (tested by killing after each write of a twelve-write fixture). Exit 0 when anything was applied, refused, routed or skipped; 3 when there was nothing to read; `--json` makes the report the only stdout and sends the diffs to stderr.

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
| 8 | a generated input was refused: the weekly model pack, the heading check after a slot fill, or a report whose §10 cannot be verified against the ledger |
| 9 | unexpected failure |

## Layout

| File | Holds |
|---|---|
| `scripts/portfolio.py` | the CLI: argument parsing and `main` |
| `scripts/portfolio_transitions.py` | the page transitions (`set-*`, `archive`) as a typed API: `transition` plans onto a `WorkingSet` (several compose on one page or one daily note), `run_plan` locks, tags and writes |
| `scripts/portfolio_core.py` | config, frontmatter pages, history table, daily note, mirror lock, git, the all-or-none writer |
| `scripts/portfolio_report.py` | the page inventory, `lint` and `register` |
| `scripts/portfolio_weekly.py` | the weekly collectors, the renderer, the model-pack and slot checks, the ledger file format |
| `scripts/portfolio_decisions.py` | the decisions grammar, the file and reply scanners, the ledger-keyed application |
| `scripts/triage.py` | capture grammar, resolver, router and the `capture` daily line (see Triage) |

The modules import each other by name; `portfolio.py` puts its own directory on `sys.path`, so it also runs under `python3 -I`. A job that wants the reports without the CLI adds `scripts/` to `sys.path`, imports `portfolio_report`, and passes the `Change` that `plan_register` returns to `portfolio_core.write_changes` to write it.

## Tests

```
uv run --group dev pytest plugins/project-portfolio -q
```

One test per row of the smoke table and one per helper; every test builds a throwaway vault under a temp directory.

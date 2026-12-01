---
name: lint
description: "Check every project and program page of the portfolio for consistency: schema, history agreement, program rules, repo contracts (PROJECT.md), duplicate basenames, mirror hygiene. Use when the user says \"lint the portfolio\", \"lint the projects\", \"is the portfolio consistent\", \"check the project pages\", before a migration step, or after hand edits. Writes nothing. Not a status report (dev:complete-status)."
---

# Lint

Run the portfolio lint and turn its findings into a short report. The script writes nothing.

Every vault-specific value comes from `~/.mstack/project-portfolio/config.toml`. If the script exits 2 with `config not found`, run `ccimprove:setup-config` (it seeds the file from the plugin's `config-defaults/`), then have the user fill in `vault.path` and, if they keep a git mirror, `vault.git_dir`. Do not guess paths.

## Steps

```bash
python3 "${CLAUDE_PLUGIN_ROOT:?CLAUDE_PLUGIN_ROOT unset}/scripts/portfolio.py" lint
```

Each stdout line is `LEVEL | page | check | message` (`ERROR` or `WARN`); stderr carries the count.

## Report

Group findings by `check` and list pages per message, so a migration gap reads as one line ("`status_since` missing on 23 pages") rather than 23 lines. Then, per check, say what fixes it:

| Check | Fix |
|---|---|
| `schema` | missing or bad `status`, `status_since`, `area`: run the matching `set-*` skill with the intended value; when the key already holds it, the command records the history row and fills `status_since` instead of exiting 3. A list, duplicate or block value on an owned key must be fixed by hand first, and say so |
| `history` | `status` with no row, or a key disagreeing with its newest row: the page predates the script or was edited by hand; run the `set-*` skill with the value the key should hold. Same value as the key: the row is recorded. Different: the key changes and the row says so |
| `program` | missing or non-program parent, area mismatch, cycle, forbidden key on a program page, program with fewer than two active children: `set-program` / `set-area`, or a hand edit of the program page (programs carry no status, status_since, milestone, goal or repos) |
| `repo` | `relative repo path` or `repo path not found`: fix the `repos:` list on the page by hand (`repos` is not an owned key). `PROJECT.md` missing, malformed, lacking `name` or `vault_pages`, not listing the page, or naming a program: edit the repo's `PROJECT.md` (shape in the plugin README). `is unreadable`: a permissions problem on the repo, not a malformed file |
| `duplicate` | two pages share a basename under the projects dir: the user decides which stays |
| `mirror` | tracked files that the mirror's ignore rules now match: `git rm --cached` them in the mirror. `git ls-files failed`: quote it; the mirror itself is broken |

Do not fix anything from this skill; it reports. The user picks what to fix, and each fix goes through its own skill so the audit log stays complete.

## Exit codes

| Code | Meaning | What to do |
|---|---|---|
| 0 | no ERROR; WARN findings may still be present | say so, and report any WARNs |
| 1 | at least one ERROR | the report above |
| 2 | bad config or arguments, or the projects dir does not exist | quote the message |
| 4 | `vault.path` is not a directory, or the projects dir cannot be listed (`cannot read`, Full Disk Access) | report it; a config or permissions problem |
| 6 | `vault.git_dir` is set but is not a git dir, or git is missing | report it; fix the config or unset `git_dir` |
| 9 | unexpected failure | paste the traceback |

Full contract: the plugin README.

---
name: triage
description: "Parse one capture (a mail subject and body, a dictated line, a shared link, an attachment) into type, scope, tags and title, resolve the scope to an area, program or project page, and say where it files or why it is held. Use when the user says \"triage this capture\", \"where would this file\", \"parse this capture line\", \"what does the grammar make of X\", or when a worker needs the route for a queued item. Deterministic and read-only except `log`, which writes one daily-note line."
argument-hint: "<subject> [body] | resolve <scope> | log ..."
---

# Triage

Run the capture grammar, resolver and router from `triage.py`. The script decides; this skill reports. Every vault-specific value comes from `~/.mstack/project-portfolio/config.toml` (the optional `[triage]` table adds type aliases and target directories). If the script exits 2 with `config not found`, run `ccimprove:setup-config`, then have the user fill in `vault.path`.

## Grammar

The first line (the subject, or the first non-empty body line when the subject is empty) is `<Type>[, <scope>][, #tag…]: <title>`. The separator before the title is the first `:` outside any URL and not between two digits (`10:30`), or the first `.` that ends a word and is not a common abbreviation (`5.30`, `node.js`, `Dr.`, `e.g.` and the alias `a.x` are never split), whichever comes first; `Todo:x` needs no space. A scope may be typed as a wikilink (`[[Beta]]`, `[[Project - Beta|Beta]]`). `Idea, alpha` with no title is grammar with an empty title (held and asked), never a title. Types by default: `clip`, `idea`, `bizidea` (`biz idea`, `business idea`), `lesson` (`lesson learned`), `todo` (`to do`, `to-do`, `task`); `[triage].type_aliases` adds words. `Fwd:`/`Re:` prefixes, curly quotes, `hashtag <word>`, `<url>` wrapping and mail signatures are normalised first. A bare URL, a body that is only a URL under a line with no type (or `Idea Lab:`-style head that resolves to nothing), or an attachment with no type word is a `clip`.

## Commands

```bash
T="${CLAUDE_PLUGIN_ROOT:?CLAUDE_PLUGIN_ROOT unset}/scripts/triage.py"
python3 "$T" parse --subject "<first line>" [--body-file F|-] [--attachment [NAME]]   # grammar only, no vault access
python3 "$T" route --subject "<first line>" [--body-file F|-] [--attachment [NAME]]   # parse + resolve + routing matrix
python3 "$T" resolve "<scope>"                                                      # area | program | project | none, with the page
python3 "$T" parse --correction --body-file -                                       # a reply's first unquoted line → {mode, value, scope}
python3 "$T" log --kind <type> --note "<title>" [--target "<page>"] --item <id> [--by triage] [--today YYYY-MM-DD]
python3 "$T" log --kind <type> --held "<reason>" --item <id>
```

All subcommands print one JSON object on stdout. `route` fields: `type, scope, tags, title, url, body_clip, kind, area, status, held_reason, held_code, target_page, target_dir, needs_browser, icebox, has_attachment`; the filing fields are set only when `held_reason` is null. Branch on `held_code`, never on the text: `no_type`, `empty_title`, `extra_word`, `clip_without_content`, `unknown_scope`, `ambiguous_scope`, `archived_target`, `completed_target`, `page_fault`, `todo_needs_target`. Correction modes: `drop` (exactly `drop`, `drop it` or `drop this`; a longer sentence is read as a scope and asked about), `type` with an optional `scope` (`Idea`, `Idea, beta`, `todo beta`), `line` (a full grammar line), `error` (a grammar line or type head that does not parse; the value is the error), `scope` (any other word), `none` (empty or all quoted). `has_attachment` is echoed so the worker attaches the file whatever the type.

## Report

For `route`: one line, `<type> → <target_page or area or unassigned>` plus `held: <reason>` when held, then `needs_browser` and `icebox` only when true. Hold reasons and what fixes them:

| `held_reason` | Fix |
|---|---|
| `no capture type` | the first line starts with none of the type words; reply with `Type, scope: title` |
| `empty title` | nothing after the separator |
| `unexpected word '…' before the separator` | two scope words; only one is allowed, tags take `#` |
| `unknown scope '…'` | no area, program or project matches by basename or `aliases`; add the alias to the page or use another word |
| `ambiguous scope '…': A, B` | two pages share the alias; the user decides which page keeps it |
| `archived target '…'` / `completed target '…'` | the page is closed; pick a live project or revive it with `set-status` |
| `todo needs a program or project` | a todo with no scope, or an area only; reply with a program or project alias |
| `clip without content` | a clip with no URL, body or attachment |
| `duplicate on '…'` / `unreadable page '…'` / `schema on '…'` | the matched page has a twin basename or a malformed key; `project-portfolio:lint` names it |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | done |
| 2 | bad arguments or config (message on stderr) |
| 4 | the daily note has no heading block, the day's note is missing and so is the template, or the write failed (`log` only); nothing is left behind, never a made-up note |
| 7 | the daily note changed between the read and the write (`log` only); nothing written, re-run once |
| 9 | unexpected failure; paste the traceback |

Full contract: the plugin README, section "Triage".

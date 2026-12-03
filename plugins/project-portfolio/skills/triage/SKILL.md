---
name: triage
description: "Parse a capture mail (subject and body, a dictated line, a shared link, an attachment) into one or more captures with type, scope, tags and title plus the bullet points between them, resolve the scope to an area, program or project page, and say where it files or why it is held. Use when the user says \"triage this capture\", \"where would this file\", \"parse this capture line\", \"what does the grammar make of X\", or when a worker needs the route for a queued item. Deterministic and read-only except `log`, which writes one daily-note line."
argument-hint: "<subject> [body] | resolve <scope> | log ..."
---

# Triage

Run the capture grammar, resolver and router from `triage.py`. The script decides; this skill reports. Every vault-specific value comes from `~/.mstack/project-portfolio/config.toml` (the optional `[triage]` table adds type aliases and target directories). If the script exits 2 with `config not found`, run `ccimprove:setup-config`, then have the user fill in `vault.path`.

## Grammar

The first line (the subject, or the first non-empty body line when the subject is empty) is `<Type>[, <scope>][, #tag…]: <title>`. The separator before the title is the first `:` outside any URL and not between two digits (`10:30`), or the first `.` that ends a word and is not a common abbreviation (`5.30`, `node.js`, `Dr.`, `e.g.` and the alias `a.x` are never split), whichever comes first; `Todo:x` needs no space. A scope may be typed as a wikilink (`[[Beta]]`, `[[Project - Beta|Beta]]`). `Idea, alpha` with no title is grammar with an empty title (held and asked), never a title. Types by default: `clip`, `idea`, `bizidea` (`biz idea`, `business idea`), `lesson` (`lesson learned`), `todo` (`to do`, `to-do`, `task`), `note` (`notes`: a clipping made of the mail's own text, filed in `Clippings`); `[triage].type_aliases` adds words. `Fwd:`/`Re:` prefixes, curly quotes, `hashtag <word>`, `<url>` wrapping and mail signatures are normalised first. A bare URL, a body that is only a URL under a line with no type (or `Idea Lab:`-style head that resolves to nothing), or an attachment with no type word is a `clip`.

## One mail, several captures

`parse-many` reads the whole mail: the subject is child 1 (as `parse` reads it), then every body line is a capture when it is a URL alone or a type word followed by `,` or `:` (`Note that…` is prose). A bullet line (`- `, `* `, `• `, `1. `) that is not grammar is a **point** on the preceding child (child 1 before any); non-bullet prose goes into the body of a `clip`, `note` or `lesson` and is a point otherwise. A subject that is not grammar becomes a point when the body holds captures, and is `no capture type` when nothing does. Quoted `>` lines are dropped wherever they are, with their `On … wrote:` header; an `On … wrote:` header over unmarked text, or an Outlook `____` separator, ends the user's text; a forwarded-mail marker (`--- Forwarded message ---`, `Begin forwarded message:`, or a `From:` line carrying an address or followed by `Sent:`/`Date:`/`To:`) cuts the body and the forwarded text becomes child 1's body (never its link); a trailing sign-off line (`thanks`, `cheers`, `best regards`, `-ab`) and up to two short name lines after it (`Alex Smith`, `-alex`) go, nothing else; a prose sign-off that is still the mail's last point (two lines read as one) is dropped too, a bullet never. A share sheet's link-preview card loses its furniture before any of this: a line that is a host name alone binds to the nearest link above it in the same run of lines when the site matches (`www.`, `m.`, `mobile.` ignored; `twitter.com` is `x.com`, `youtu.be` is `youtube.com`) and no other link or capture line sits between; that host line, a post's `Name (@handle) N likes · N replies` line, repeats of the link and an `[image: …]` line directly above its first copy go. The card's preview text stays and reads as points (the receipt leaves out a point that is the clipped page's own text). A numbered reply line that is a remark (`2 compare with the deck`) keeps its whole line, number included, and carries the number as its item; the worker sends it to that item only when the mail has several items and that one exists, else it is a remark on item 1. Consecutive prose lines are one paragraph; an indented line continues the bullet above it; every child's `body` keeps the prose and bullets under it as written. A URL alone under a URL-less `Clip: title` is that clip's link. A URL child with no scope or tags inherits the subject's, flagged `inherited`. At most `[capture].max_children` (6) children, the overflow lines listed as points; at most `[capture].max_points` (20) points, the last carrying `(and N more lines)`.

## Commands

```bash
T="${CLAUDE_PLUGIN_ROOT:?CLAUDE_PLUGIN_ROOT unset}/scripts/triage.py"
python3 "$T" parse --subject "<first line>" [--body-file F|-] [--attachment [NAME]]   # grammar only, no vault access
python3 "$T" route --subject "<first line>" [--body-file F|-] [--attachment [NAME]]   # parse + resolve + routing matrix
python3 "$T" resolve "<scope>"                                                      # area | program | project | none, with the page
python3 "$T" parse-many --subject "<subject>" [--body-file F|-] [--attachment [NAME]] # the whole mail → {children: [parse fields + body, inherited], points: [{text, child}], error, error_code}
python3 "$T" parse --correction --body-file -                                       # a reply's first unquoted line → {mode, value, scope} (the M2 shape)
python3 "$T" parse-corrections --body-file -                                        # a reply, every unquoted line → a list of {mode, value, scope, child, capture}
python3 "$T" log --kind <type> --note "<title>" [--target "<page>"] --item <id> [--by triage] [--today YYYY-MM-DD]
python3 "$T" log --kind <type> --held "<reason>" --item <id>
```

All subcommands print one JSON value on stdout (an object; a list for `parse-corrections`). `route` fields: `type, scope, tags, title, url, body_clip, kind, area, status, held_reason, held_code, target_page, target_dir, needs_browser, icebox, has_attachment`; the filing fields are set only when `held_reason` is null. Branch on `held_code`, never on the text: `no_type`, `empty_title`, `extra_word`, `clip_without_content`, `unknown_scope`, `ambiguous_scope`, `archived_target`, `completed_target`, `page_fault`, `todo_needs_target`. `parse-corrections` modes, one per reply line: `resume` (`signed in`, `logged in`), `drop` with an optional `child` (`drop`, `drop 2`, `2. drop`), `type` with an optional `scope` (`Idea`, `Idea, beta`, `todo beta`, `2 todo`), `line` (`2 Idea, beta: retitled`, `2 https://…`: a grammar line aimed at child 2), `add` (a grammar line or a URL on its own: a new capture, in `capture`), `scope` (a word or `[[link]]` that resolves to an area, program or project, or is ambiguous between pages; `2 beta` aims it at child 2), `error` (a grammar head that does not parse, child 0, or two child numbers; the value is the error), `point` (anything else: free text for the model; `1. text` is list numbering, `2 more ideas tomorrow` is a sentence), `none` (empty, all quoted, or only a sign-off). Quoted text is skipped wherever it is. `parse --correction` keeps the M2 reading of the first line only. `has_attachment` is echoed so the worker attaches the file whatever the type.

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
| `clip without content` | a clip with no URL, body or attachment (a `note` needs only its title) |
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

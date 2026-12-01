"""Tests for triage.py: every grammar row of plan §4.1, the resolver table and routing matrix of §4.2, the correction cases of §4.3, `log` placement, and config loading."""
from __future__ import annotations

import json
import tempfile
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import portfolio_core as pc  # noqa: E402
import triage as tr  # noqa: E402

TODAY = "2026-12-01"
ALIASES = pc.TRIAGE_DEFAULTS["type_aliases"]
SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "triage.py"


def page(ptype: str, name: str, *, status: str = "active", area: str = "personal", aliases: list[str] | None = None, program: str | None = None) -> str:
    fm = [f"type: {ptype}", f"area: {area}"]
    if ptype == "project":
        fm += [f"status: {status}", "status_since: 2026-11-30"]
    if program:
        fm.append(f'program: "[[{program}]]"')
    if aliases is not None:
        fm.append("aliases:")
        fm += [f"  - {a}" for a in aliases]
    return "---\n" + "\n".join(fm) + f"\n---\n\n# {name}\n\n## Overview\n\nbody\n"


DAILY = """---
tags:
  - daily
---
## Notes

![Daily.base](Daily.base)

- [[Some note]] | a line the user wrote

## Predictions for Today

## Tomorrow
"""

TEMPLATE = """---
tags:
  - daily
date: {{date}}
---
## Notes

![Daily.base](Daily.base)

---

## 🔮 Predictions for Today

```dataview
TABLE x
```

## Tomorrow

<!-- What to focus on tomorrow -->
"""


def make_vault(tmp_path: Path, *, triage_section: str = "", daily: bool = True) -> tuple[Path, Path]:
    vault = tmp_path / "vault"
    pdir = vault / "Notes/Projects"
    (pdir / "Archived").mkdir(parents=True)
    (vault / "Daily Notes").mkdir()
    (vault / "Templates").mkdir()
    (vault / "Templates/Daily Note Template.md").write_text(TEMPLATE)
    (pdir / "Program - Alpha.md").write_text(page("program", "Program - Alpha", aliases=["alpha", "a.x"]))
    (pdir / "Project - Beta.md").write_text(page("project", "Project - Beta", aliases=["Beta"], program="Program - Alpha"))
    (pdir / "Project - Gamma & Co.md").write_text(page("project", "Project - Gamma & Co"))
    (pdir / "Archived/Project - Old Thing.md").write_text(page("project", "Project - Old Thing", status="archived"))
    (pdir / "Project - Cold.md").write_text(page("project", "Project - Cold", status="icebox"))
    (pdir / "Project - Done.md").write_text(page("project", "Project - Done", status="completed"))
    (pdir / "Project - Dup One.md").write_text(page("project", "Project - Dup One", aliases=["dup"]))
    (pdir / "Project - Dup Two.md").write_text(page("project", "Project - Dup Two", aliases=["dup"]))
    (pdir / "Archived/Project - Live In Arch.md").write_text(page("project", "Project - Live In Arch", status="active"))
    (pdir / "Project - Messy.md").write_text(page("project", "Project - Messy").replace("---\n\n#", "aliases: {a: b}\n---\n\n#", 1))
    (pdir / "Project - Twice.md").write_text(page("project", "Project - Twice").replace("---\n\n#", "aliases:\n  - t1\naliases:\n  - t2\n---\n\n#", 1))
    (pdir / "Project - Orphan.md").write_text(page("project", "Project - Orphan", program="Program - Alpha").replace("area: personal\n", ""))
    (pdir / "Tasks").mkdir()
    (pdir / "Tasks/Some task.md").write_text('---\ntype: task\nproject: "[[Project - Beta]]"\nstatus: todo\naliases:\n  - tasky\n---\n\nbody\n')
    (pdir / "Docs").mkdir()
    (pdir / "Docs/Some doc.md").write_text('---\ntype: project-doc\nproject: "[[Project - Beta]]"\naliases:\n  - docky\n---\n\nbody\n')
    if daily:
        (vault / "Daily Notes" / f"{TODAY}.md").write_text(DAILY)
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'''
[vault]
path = "{vault}"
git_dir = ""
projects_dir = "Notes/Projects"
archived_dir = "Notes/Projects/Archived"
daily_notes_dir = "Daily Notes"
daily_notes_heading = "## Notes"
register_page = "Notes/Projects/Project Portfolio.md"

[pages]
project_prefix = "Project - "
program_prefix = "Program - "

[vocab]
statuses = ["active", "paused", "icebox", "completed", "archived"]
areas = ["personal", "family", "work"]
history_heading = "## Status history"
inputs_heading = "## Inputs"
{triage_section}
''')
    return vault, cfg


@pytest.fixture
def cfg(tmp_path):
    _, c = make_vault(tmp_path)
    return pc.load_config(c)


# ------------------------------------------------------------------ grammar ----
def P(subject, body="", **kw):
    return tr.parse(subject, body, type_aliases=ALIASES, **kw)


GRAMMAR = [
    # id, subject, body, kwargs, expected fields
    ("g1", "Idea, alpha: cache the tables", "", {}, dict(type="idea", scope="alpha", tags=[], title="cache the tables", url=None, error=None)),
    ("g2", "Clip: https://example.com/a?utm_source=x", "", {}, dict(type="clip", scope=None, title="https://example.com/a", url="https://example.com/a", error=None)),
    ("g3", "https://example.com/a", "", {}, dict(type="clip", title="https://example.com/a", url="https://example.com/a", error=None)),
    ("g4", "Anthropic: the next step", "<https://example.com/post>", {}, dict(type="clip", title="Anthropic: the next step", url="https://example.com/post", error=None)),
    ("g5", "Todo, beta, #gtm, #research: call the clerk.", "", {}, dict(type="todo", scope="beta", tags=["gtm", "research"], title="call the clerk", error=None)),
    ("g6", "lesson, work: ask for the budget first", "", {}, dict(type="lesson", scope="work", tags=[], title="ask for the budget first", error=None)),
    ("g7", "", "BizIdea: tokenised compliance", {}, dict(type="bizidea", scope=None, title="tokenised compliance", error=None)),
    ("g8", "Fwd: Fwd: Re: Idea: x", "", {}, dict(type="idea", title="x", error=None)),
    ("g9", "Hello there", "just a note", {}, dict(type=None, error="no capture type")),
    ("g10", "Idea: ", "", {}, dict(type="idea", title="", error="empty title")),
    ("g11", "Idea, alpha, extra, #t: a", "", {}, dict(error="unexpected word 'extra' before the separator")),
    ("g12", "Clip: see https://x.y/z) and more", "", {}, dict(type="clip", title="see https://x.y/z) and more", url="https://x.y/z", error=None)),
    ("g13", "Clip: Title", "https://x.y/z", {}, dict(type="clip", title="Title", url="https://x.y/z", body_clip=False, error=None)),
    ("g14", "Clip: Post by someone", "pasted post text, no link", {}, dict(type="clip", title="Post by someone", url=None, body_clip=True, error=None)),
    ("g15", "Idea alpha: no comma", "", {}, dict(type="idea", scope="alpha", title="no comma", error=None)),
    ("g16", "To do, beta: dictated hashtag gtm call them", "", {}, dict(type="todo", scope="beta", tags=["gtm"], title="dictated call them", error=None)),
    ("g17", "Business idea: x", "", {}, dict(type="bizidea", title="x", error=None)),
    ("g18", "Foo: bar", "no url", {}, dict(type=None, error="no capture type")),
    ("g19", "Report.pdf", "", {"has_attachment": True, "attachment_name": "Report.pdf"}, dict(type="clip", title="Report.pdf", url=None, error=None)),
    ("g20", "Idea, alpha’s thing: y", "", {}, dict(type="idea", scope="alpha's thing", title="y", error=None)),
    ("g21", "Lesson learned: why startups fail", "https://example.com/p", {}, dict(type="clip", title="Lesson learned: why startups fail", url="https://example.com/p", error=None)),
    ("g23", "Todo, beta. Call the clerk", "", {}, dict(type="todo", scope="beta", title="Call the clerk", error=None)),
    ("g24", "To do beta call the clerk", "", {}, dict(type="todo", scope=None, title="beta call the clerk", error=None)),
    ("g25", "", "", {"has_attachment": True, "attachment_name": "IMG_0412.jpeg"}, dict(type="clip", title="IMG_0412.jpeg", error=None)),
    ("g26", "Clip: nothing here", "", {}, dict(type="clip", error="clip without content")),
    ("g27", "Idea #later: tag in the head", "", {}, dict(type="idea", scope=None, tags=["later"], title="tag in the head", error=None)),
    ("g28", "Idea, beta: title with #inline tag", "", {}, dict(type="idea", scope="beta", tags=["inline"], title="title with tag", error=None)),
    # separators never split inside a URL, a time, a version or a file name
    ("g29", "Clip https://example.com/a", "", {}, dict(type="clip", scope=None, title="https://example.com/a", url="https://example.com/a", error=None)),
    ("g30", "Todo read https://x.y/z", "", {}, dict(type="todo", scope=None, title="read https://x.y/z", url="https://x.y/z", error=None)),
    ("g31", "Todo, beta: call at 10:30", "", {}, dict(type="todo", scope="beta", title="call at 10:30", error=None)),
    ("g32", "Todo call the clerk at 5.30", "", {}, dict(type="todo", scope=None, title="call the clerk at 5.30", error=None)),
    ("g33", "Idea add support for node.js", "", {}, dict(type="idea", scope=None, title="add support for node.js", error=None)),
    ("g34", "Idea a.x thing", "", {}, dict(type="idea", scope=None, title="a.x thing", error=None)),
    ("g35", "Lesson 3.pdf", "", {"has_attachment": True, "attachment_name": "Lesson 3.pdf"}, dict(type="clip", title="Lesson 3.pdf", error=None)),
    # share sheet with a mail signature below the link
    ("g36", "Anthropic: the next step", "https://example.com/post\n\nSent from my iPhone", {}, dict(type="clip", title="Anthropic: the next step", url="https://example.com/post", error=None)),
    ("g37", "Anthropic: the next step", "https://example.com/post\n-- \nA. Person", {}, dict(type="clip", url="https://example.com/post", error=None)),
    # attachment with body text and no type word is a clip titled with the subject
    ("g38", "Meeting notes", "see attached", {"has_attachment": True, "attachment_name": "notes.pdf"}, dict(type="clip", title="Meeting notes", url=None, body_clip=False, error=None)),
    ("g39", "", "", {"has_attachment": True}, dict(type="clip", error="empty title", error_code="empty_title")),
    # type words are whole words
    ("g40", "Ideas: x", "", {}, dict(type=None, error="no capture type")),
    ("g41", "Taskforce: plan", "", {}, dict(type=None, error="no capture type")),
    ("g42", "Idea-ish: x", "", {}, dict(type=None, error="no capture type")),
    ("g43", "IDEA, BETA: shouting", "", {}, dict(type="idea", scope="BETA", title="shouting", error=None)),
    # tags: start with a letter, never from inside a URL, de-duplicated; a tag before the scope word keeps the scope
    ("g44", "Idea: fix issue #42", "", {}, dict(type="idea", tags=[], title="fix issue #42", error=None)),
    ("g45", "Clip: https://x.y/a-#b", "", {}, dict(type="clip", tags=[], title="https://x.y/a-#b", url="https://x.y/a-#b", error=None)),
    ("g46", "Idea: x #a #a", "", {}, dict(type="idea", tags=["a"], title="x", error=None)),
    ("g47", "Todo, #gtm beta: x", "", {}, dict(type="todo", scope="beta", tags=["gtm"], title="x", error=None)),
    ("g48", "Clip: x", "body text", {"has_attachment": True, "attachment_name": "a.pdf"}, dict(type="clip", body_clip=False, error=None)),
    ("g49", "Idea: zero\u200bwidth", "", {}, dict(type="idea", title="zerowidth", error=None)),
    # iteration 2: a colon needs no space; a comma head without a title is grammar; whitespace is normalised; wikilinks are scopes
    ("g50", "Todo:x", "", {}, dict(type="todo", scope=None, title="x", error=None)),
    ("g51", "Idea,alpha:x", "", {}, dict(type="idea", scope="alpha", title="x", error=None)),
    ("g52", "Idea, alpha", "", {}, dict(type="idea", scope="alpha", error="empty title", error_code="empty_title")),
    ("g53", "Clip, alpha", "https://e.com/a", {}, dict(type="clip", scope="alpha", title="https://e.com/a", url="https://e.com/a", error=None)),
    ("g54", "Biz  idea: x", "", {}, dict(type="bizidea", title="x", error=None)),
    ("g55", "Idea\u00a0alpha: x", "", {}, dict(type="idea", scope="alpha", title="x", error=None)),
    ("g56", "Idea, [[Beta]]: x", "", {}, dict(type="idea", scope="Beta", title="x", error=None)),
    ("g57", "Idea, [[Project - Beta|Beta]]: x", "", {}, dict(type="idea", scope="Project - Beta", title="x", error=None)),
    ("g58", "Idea about Mr. X: do it", "", {}, dict(type="idea", scope="about Mr. X", title="do it", error=None)),
    ("g59", "Todo, beta: meet at 5:30pm", "", {}, dict(type="todo", scope="beta", title="meet at 5:30pm", error=None)),
    ("g60", "Idea, alpha, extra: x", "", {}, dict(type=None, error_code="extra_word")),
    ("g61", "Lesson: x", "", {}, dict(type="lesson", title="x", error=None, error_code=None)),
    # iteration 3: colons and dots inside any URL never separate; common abbreviations do not end the head
    ("g62", "Clip https://example.com:8443/x", "", {}, dict(type="clip", scope=None, title="https://example.com:8443/x", url="https://example.com:8443/x", error=None)),
    ("g63", "Todo read https://x.y/wiki/Talk:Foo", "", {}, dict(type="todo", scope=None, title="read https://x.y/wiki/Talk:Foo", error=None)),
    ("g64", "Todo, beta: read https://x.y:8080/a", "", {}, dict(type="todo", scope="beta", title="read https://x.y:8080/a", url="https://x.y:8080/a", error=None)),
    ("g65", "Todo call Dr. Smith", "", {}, dict(type="todo", scope=None, title="call Dr. Smith", error=None)),
    ("g66", "Idea e.g. caching", "", {}, dict(type="idea", scope=None, title="e.g. caching", error=None)),
    # agy pass 2026-12-01: ellipses, capitalised schemes, prefix-only subjects, untitled clips
    ("g70", "Todo wait... call them", "", {}, dict(type="todo", scope=None, title="wait... call them", error=None)),
    ("g71", "Https://Example.com/A", "", {}, dict(type="clip", url="https://example.com/A", error=None)),
    ("g72", "Fwd: ", "https://example.com/post", {}, dict(type="clip", title="https://example.com/post", url="https://example.com/post", error=None)),
    ("g73", "Clip:", "pasted post text", {}, dict(type="clip", error="empty title")),
    ("g74", "Clip:", "", dict(has_attachment=True, attachment_name="doc.pdf"), dict(type="clip", title="doc.pdf", error=None)),
    ("g75", "", "\u200b\nIdea: from the body", {}, dict(type="idea", title="from the body", error=None)),
    ("g76", "Idea, [[Beta#Overview]]: x", "", {}, dict(type="idea", scope="Beta", title="x", error=None)),
    ("g67", "Todo, beta. call them", "", {}, dict(type="todo", scope="beta", title="call them", error=None)),
    ("g68", "Idea, alpha. ship it", "", {}, dict(type="idea", scope="alpha", title="ship it", error=None)),
]


@pytest.mark.parametrize("gid,subject,body,kw,expect", GRAMMAR, ids=[g[0] for g in GRAMMAR])
def test_grammar_table(gid, subject, body, kw, expect):
    got = P(subject, body, **kw)
    for k, v in expect.items():
        assert getattr(got, k) == v, f"{gid}: {k}={getattr(got, k)!r}, want {v!r}"


def test_g22_share_sheet_non_scope_falls_back_to_clip(cfg):
    r = tr.route("Idea Lab: a newsletter", "https://example.com/n", cfg)
    assert (r.type, r.title, r.url, r.held_reason) == ("clip", "Idea Lab: a newsletter", "https://example.com/n", None)


def test_clean_url_strips_tracking_and_wrapping_and_nothing_else():
    assert tr.clean_url("https://e.com/a?utm_source=x&id=3&fbclid=9>") == "https://e.com/a?id=3"
    assert tr.clean_url("https://e.com/a),") == "https://e.com/a"
    assert tr.clean_url("https://e.com/wiki/Foo_(bar)") == "https://e.com/wiki/Foo_(bar)"
    assert tr.clean_url("**https://e.com/a**") == "**https://e.com/a"   # the leading stars are not part of a URL match anyway
    assert tr.clean_url("https://e.com/a]") == "https://e.com/a"
    # bytes are kept as written when nothing is dropped, and kept in the surviving segments when something is
    assert tr.clean_url("https://e.com/s?q=a%20b+c&flag&x=caf%C3%A9") == "https://e.com/s?q=a%20b+c&flag&x=caf%C3%A9"
    assert tr.clean_url("https://e.com/s?utm_source=x&q=a%20b+c&flag#frag") == "https://e.com/s?q=a%20b+c&flag#frag"
    assert tr.clean_url("https://e.com/s?utm_source=x#frag") == "https://e.com/s#frag"
    for key in ("gclid", "mc_cid", "mc_eid", "utm_campaign"):
        assert tr.clean_url(f"https://e.com/a?{key}=1&k=2") == "https://e.com/a?k=2"


def test_normalise_strips_trailing_dot_from_body_urls_and_signatures():
    assert tr.normalise("Clip: x", "see https://a.b/c.")[2] == ["https://a.b/c"]
    first, body, urls = tr.normalise("x", "https://a.b/c\n-- \nsig https://sig.example/")
    assert urls == ["https://a.b/c"] and "sig" not in body


def test_normalise_orders_urls_and_unwraps():
    first, body, urls = tr.normalise("Fw: Re: Clip: <https://a.b/c>.", "see https://d.e/f?utm_medium=m and <https://a.b/c>")
    assert first == "Clip: https://a.b/c"
    assert urls == ["https://a.b/c", "https://d.e/f"]


def test_custom_alias_from_config(tmp_path):
    _, c = make_vault(tmp_path, triage_section='[triage]\ntype_aliases = { todo = ["Reminder"] }\n')
    cfg = pc.load_config(c)
    assert "reminder" in cfg.triage.type_aliases["todo"]
    assert "todo" in cfg.triage.type_aliases["todo"]   # defaults kept
    assert tr.parse("Reminder, beta: x", "", type_aliases=cfg.triage.type_aliases).type == "todo"


# ------------------------------------------------------------- corrections ----
def test_strip_reply_drops_quote_and_signature():
    body = "beta\n\nOn Mon, Dec 1, 2026 at 9:00 AM Portfolio <q@example.com> wrote:\n> Could not file item 7\n> Received: x\n"
    assert tr.strip_reply(body) == "beta"
    assert tr.strip_reply("drop\n-- \nAlex\nSent from my iPhone") == "drop"
    assert tr.strip_reply("Idea, beta: a better title\n> quoted") == "Idea, beta: a better title"
    assert tr.strip_reply("alpha\n\nOn Mon, Dec 1, 2026 at 9:00 AM Portfolio\n<q@example.com> wrote:\n> q") == "alpha"
    assert tr.strip_reply("beta\n-----Original Message-----\nFrom: x") == "beta"
    assert tr.strip_reply("beta\n\nFrom: P <q@x>\nSent: Mon") == "beta"
    assert tr.strip_reply("beta\n\n________________________________\nFrom: P <q@x>\nSent: Mon\n> q") == "beta"   # Outlook's separator above its From: block
    assert tr.strip_reply("task done\n" + "_" * 20 + "\nmore") == "task done" and tr.strip_reply("a_b\n" + "_" * 19 + "\nkept") == "a_b\n" + "_" * 19 + "\nkept"   # twenty underscores or more; a shorter rule is text
    assert tr.strip_reply("On second thought, beta\nOn Mon, Dec 1, 2026 at 9:00 AM P <q@x> wrote:\n> q") == "On second thought, beta"


CORRECTIONS = [
    ("c1", "beta", ("scope", "beta", None)),
    ("c2", "Idea", ("type", "idea", None)),
    ("c2b", "Idea, beta", ("type", "idea", "beta")),
    ("c2c", "todo beta", ("type", "todo", "beta")),
    ("c3", "drop", ("drop", "drop", None)),
    ("c3b", "Drop.", ("drop", "drop", None)),
    ("c3c", "drop it", ("drop", "drop", None)),
    ("c3c2", "Drop this!", ("drop", "drop", None)),
    ("c3d", "dropbox", ("scope", "dropbox", None)),
    ("c3e", "Drop it in beta instead", ("scope", "Drop it in beta instead", None)),
    ("c2d", "Idea, #t", ("type", "idea", None)),
    ("c2e", "Idea, alpha, extra", ("error", "unexpected word 'extra' before the separator", None)),
    ("c2f", "Todo:x", ("line", "Todo:x", None)),
    ("c2g", "Idea, [[Beta]]", ("type", "idea", "Beta")),
    ("c4", "alpha", ("scope", "alpha", None)),
    ("c5", "Idea, beta: a better title", ("line", "Idea, beta: a better title", None)),
    ("c5b", "To do, beta. call them", ("line", "To do, beta. call them", None)),
    ("c5c", "Idea, beta:", ("error", "empty title", None)),
    ("c5d", "Idea, alpha, extra: x", ("error", "unexpected word 'extra' before the separator", None)),
    ("c13", "work", ("scope", "work", None)),
    ("c-empty", "", ("none", "", None)),
    ("c-quoted", "> only quoted text", ("none", "", None)),
    ("c-pleasantry", "Thanks!", ("scope", "Thanks!", None)),
]


@pytest.mark.parametrize("cid,text,expect", CORRECTIONS, ids=[c[0] for c in CORRECTIONS])
def test_parse_correction(cid, text, expect):
    got = tr.parse_correction(text, ALIASES)
    assert (got.mode, got.value, got.scope) == expect


# ---------------------------------------------------------------- resolver ----
RESOLVE = [
    ("personal", dict(kind="area", area="personal", page=None, error=None)),
    ("alpha", dict(kind="program", page="Program - Alpha", error=None)),
    ("A.X", dict(kind="program", page="Program - Alpha", error=None)),
    ("beta", dict(kind="project", page="Project - Beta", area="personal", error=None)),
    ("Beta", dict(kind="project", page="Project - Beta", error=None)),
    ("gamma & co", dict(kind="project", page="Project - Gamma & Co", error=None)),
    ("Project - Gamma & Co", dict(kind="project", page="Project - Gamma & Co", error=None)),
    ("old thing", dict(kind="none", error="archived target 'Project - Old Thing'")),
    ("cold", dict(kind="project", page="Project - Cold", status="icebox", error=None)),
    ("done", dict(kind="none", error="completed target 'Project - Done'")),
    ("dup", dict(kind="none", error="ambiguous scope 'dup': Project - Dup One, Project - Dup Two")),
    ("tasky", dict(kind="none", error="unknown scope 'tasky'")),
    ("live in arch", dict(kind="none", error="archived target 'Project - Live In Arch'")),
    ("messy", dict(kind="project", page="Project - Messy", error=None)),
    ("project - messy", dict(kind="project", page="Project - Messy", error=None)),
    ("twice", dict(kind="project", page="Project - Twice", error=None)),
    ("orphan", dict(kind="project", page="Project - Orphan", area="personal", error=None)),
    ("  Beta   ", dict(kind="project", page="Project - Beta", error=None)),
    ("docky", dict(kind="none", error="unknown scope 'docky'")),
    ("nope", dict(kind="none", error="unknown scope 'nope'")),
    ("", dict(kind="none", page=None, error=None)),
    (None, dict(kind="none", error=None)),
]


@pytest.mark.parametrize("scope,expect", RESOLVE, ids=[str(r[0]) for r in RESOLVE])
def test_resolve_table(cfg, scope, expect):
    got = tr.resolve(scope, cfg)
    for k, v in expect.items():
        assert getattr(got, k) == v, f"{scope!r}: {k}={getattr(got, k)!r}"


# ------------------------------------------------------------------ router ----
def R(cfg, subject, body="", **kw):
    return tr.route(subject, body, cfg, **kw)


MATRIX = [
    # type, scope word, expected held, expected target_page, expected area
    ("clip", None, None, None, None),
    ("clip", "personal", None, None, "personal"),
    ("clip", "alpha", None, "Program - Alpha", "personal"),
    ("clip", "beta", None, "Project - Beta", "personal"),
    ("idea", None, None, None, None),
    ("idea", "family", None, None, "family"),
    ("idea", "alpha", None, "Program - Alpha", "personal"),
    ("idea", "beta", None, "Project - Beta", "personal"),
    ("todo", None, tr.HELD_TODO, None, None),
    ("todo", "work", tr.HELD_TODO, None, "work"),
    ("todo", "alpha", None, "Program - Alpha", "personal"),
    ("todo", "beta", None, "Project - Beta", "personal"),
    ("lesson", None, None, None, None),
    ("lesson", "work", None, None, "work"),
    ("lesson", "alpha", None, "Program - Alpha", "personal"),
    ("lesson", "beta", None, "Project - Beta", "personal"),
    ("bizidea", None, None, None, None),
    ("bizidea", "work", None, None, "work"),
    ("bizidea", "alpha", None, "Program - Alpha", "personal"),
    ("bizidea", "beta", None, "Project - Beta", "personal"),
]


@pytest.mark.parametrize("ctype,scope,held,target,area", MATRIX, ids=[f"{m[0]}-{m[1]}" for m in MATRIX])
def test_routing_matrix(cfg, ctype, scope, held, target, area):
    subject = f"{ctype}{', ' + scope if scope else ''}: the title"
    body = "https://example.com/x" if ctype == "clip" else "body"
    r = R(cfg, subject, body)
    assert r.type == ctype
    assert r.held_reason == held
    assert r.target_page == target
    assert r.area == area
    if held is None:
        assert r.target_dir == {"todo": "Notes/Projects/Tasks", "idea": "Notes/Projects/Ideas", "lesson": "Notes/Projects/Lessons", "bizidea": "Notes", "clip": None}[ctype]
        assert r.needs_browser == (ctype == "clip")
    else:
        assert r.target_dir is None and r.needs_browser is False and r.target_page is None and r.icebox is False


@pytest.mark.parametrize("subject,body,code", [("Clip, old thing: x", "https://e.com/a", "archived_target"), ("Clip, done: x", "https://e.com/a", "completed_target"), ("Clip, dup: x", "https://e.com/a", "ambiguous_scope"),
                                               ("Idea, old thing: x", "https://e.com/a", "archived_target"), ("Idea, lab: x", "https://e.com/a", "unknown_scope"), ("Todo: x", "", "todo_needs_target"),
                                               ("Hello", "", "no_type"), ("Idea:", "", "empty_title"), ("Clip:", "", "clip_without_content")])
def test_held_route_sets_code_and_no_filing_fields(cfg, subject, body, code):
    r = R(cfg, subject, body)
    assert r.held_reason is not None and r.held_code == code
    assert (r.target_page, r.target_dir, r.needs_browser, r.icebox) == (None, None, False, False)
    assert r.held_code in tr.HELD_CODES


def test_duplicate_basename_is_a_page_fault(tmp_path):
    _, c = make_vault(tmp_path)
    cfg = pc.load_config(c)
    beta = next(cfg.vault.rglob("Project - Beta.md"))
    (beta.parent / "Sub").mkdir()
    (beta.parent / "Sub" / "Project - Beta.md").write_text(beta.read_text())
    r = R(cfg, "Idea, beta: x", "")
    assert r.held_code == "ambiguous_scope" and r.held_reason.count("Project - Beta") == 2   # two pages, one name: the user picks
    (beta.parent / "Project - Broken.md").write_text(page("project", "Project - Broken").replace("status: active", "status:\n  - a\n  - b"))
    r = R(cfg, "Idea, broken: x", "")
    assert r.held_code == "page_fault" and r.held_reason.startswith("unreadable page 'Project - Broken'")


def test_alias_on_one_of_two_same_named_pages_is_a_page_fault(tmp_path):
    _, c = make_vault(tmp_path)
    cfg = pc.load_config(c)
    beta = next(cfg.vault.rglob("Project - Beta.md"))
    (beta.parent / "Sub").mkdir()
    (beta.parent / "Sub" / "Project - Beta.md").write_text(page("project", "Project - Beta").replace("---\n\n#", "aliases:\n  - betty\n---\n\n#", 1))
    r = R(cfg, "Idea, betty: x", "")
    assert (r.held_code, r.target_page) == ("page_fault", None) and r.held_reason.startswith("duplicate on 'Project - Beta'")


@pytest.mark.parametrize("subject,body,att", [(g[1], g[2], g[3]) for g in GRAMMAR] + [("Idea, dup: x", "", {}), ("Todo: x", "", {}), ("Clip, old thing: x", "https://e.com/a", {})])
def test_held_code_invariant(cfg, subject, body, att):
    r = tr.route(subject, body, cfg, has_attachment=att.get("has_attachment", False), attachment_name=att.get("attachment_name"))
    assert (r.held_reason is None) == (r.held_code is None)
    assert r.held_code is None or r.held_code in tr.HELD_CODES


def test_filed_route_has_no_code_and_carries_the_attachment_flag(cfg):
    r = R(cfg, "Idea, beta: x", "")
    assert (r.held_reason, r.held_code, r.has_attachment) == (None, None, False)
    r = tr.route("Idea, beta: x", "", cfg, has_attachment=True, attachment_name="a.pdf")
    assert (r.type, r.has_attachment, r.needs_browser) == ("idea", True, False)
    r = tr.route("Clip: x", "https://e.com/a", cfg, has_attachment=True, attachment_name="a.pdf")
    assert (r.type, r.url, r.has_attachment, r.needs_browser) == ("clip", "https://e.com/a", True, True)


@pytest.mark.parametrize("subject", ["Idea, [[Beta]]x: x", "Idea, ]]evil|[[: x", "Idea, a\tb: x", "Idea, " + "z" * 300 + ": x", "Todo, nope|x: y"])
def test_every_held_reason_round_trips_into_the_log(cfg, subject):
    r = R(cfg, subject, "")
    assert r.held_reason is not None
    line = tr.log(cfg, r.type, None, None, 11, "triage", today=TODAY, held_reason=r.held_reason)
    assert line.startswith("- capture | held | ") and line.endswith(" | item 11 | triage")
    assert "[[" not in line and "]]" not in line and "\t" not in line
    cells = re.split(r"(?<!\\)\|", line)
    assert len(cells) == 6
    assert len(line) < 400


def test_custom_dirs_from_config(tmp_path):
    _, c = make_vault(tmp_path, triage_section='[triage]\ntasks_dir = "Inbox/Tasks"\nlessons_dir = "Inbox/Lessons"\n')
    cfg = pc.load_config(c)
    assert R(cfg, "Todo, beta: x", "").target_dir == "Inbox/Tasks"
    assert R(cfg, "Lesson: x", "").target_dir == "Inbox/Lessons"
    assert R(cfg, "Idea: x", "").target_dir == "Notes/Projects/Ideas"


def test_share_sheet_fallback_only_on_unknown_scope(cfg):
    assert R(cfg, "Idea Lab: a newsletter", "https://e.com/n").type == "clip"
    r = R(cfg, "Idea, old thing: read", "https://e.com/n")
    assert (r.type, r.held_reason) == ("idea", "archived target 'Project - Old Thing'")
    r = R(cfg, "Idea, dup: read", "https://e.com/n")
    assert r.held_reason.startswith("ambiguous scope")


def test_route_held_reasons(cfg):
    assert R(cfg, "Hello there", "just a note").held_reason == "no capture type"
    assert R(cfg, "Idea: ", "").held_reason == "empty title"
    assert R(cfg, "Idea, nope: x", "").held_reason == "unknown scope 'nope'"
    assert R(cfg, "Idea, dup: x", "").held_reason == "ambiguous scope 'dup': Project - Dup One, Project - Dup Two"
    assert R(cfg, "Idea, old thing: x", "").held_reason == "archived target 'Project - Old Thing'"
    assert R(cfg, "Idea, done: x", "").held_reason == "completed target 'Project - Done'"
    assert R(cfg, "Clip: nothing", "").held_reason == "clip without content"


def test_route_icebox_routes_and_flags(cfg):
    r = R(cfg, "Idea, cold: x", "")
    assert (r.held_reason, r.target_page, r.icebox) == (None, "Project - Cold", True)


def test_route_body_clip_and_attachment_clip_need_no_browser(cfg):
    assert R(cfg, "Clip: Post by someone", "pasted text").needs_browser is False
    r = R(cfg, "Report.pdf", "", has_attachment=True, attachment_name="Report.pdf")
    assert (r.type, r.needs_browser, r.title) == ("clip", False, "Report.pdf")


# ------------------------------------------------------------------ logger ----
def test_format_capture_line_shapes_and_validation():
    assert tr.format_capture_line("idea", "Cache the tables", "Project - Beta", 7, "triage") == "- capture | [[Cache the tables]] | idea → [[Project - Beta]] | item 7 | triage"
    assert tr.format_capture_line("lesson", "Ask first", None, 8, "triage") == "- capture | [[Ask first]] | lesson → unassigned | item 8 | triage"
    assert tr.format_capture_line(None, None, None, 9, "triage", held_reason="no capture type") == "- capture | held | ? | no capture type | item 9 | triage"
    assert tr.format_capture_line("clip", None, None, 9, "triage", held_reason="a | b") == "- capture | held | clip | a \\| b | item 9 | triage"
    assert tr.format_capture_line(None, None, None, 9, "triage", held_reason="bad\nreason [[x]]") == "- capture | held | ? | bad reason [x] | item 9 | triage"
    assert tr.format_capture_line(None, None, None, 9, "triage", held_reason="\x00") == "- capture | held | ? | held | item 9 | triage"
    for bad in [dict(kind="idea", note="evil]]\n## Injected", target=None), dict(kind="idea", note="a|b", target=None), dict(kind="idea", note="x", target="[[y]]"),
                dict(kind="bogus", note="x", target=None), dict(kind="clip", note="x", target=None), dict(kind="idea", note=None, target=None)]:
        with pytest.raises(pc.PortfolioError) as e:
            tr.format_capture_line(bad["kind"], bad["note"], bad["target"], 1, "triage")
        assert e.value.code == 2
    with pytest.raises(pc.PortfolioError):
        tr.format_capture_line("idea", "x", None, 0, "triage")
    with pytest.raises(pc.PortfolioError):
        tr.format_capture_line("idea", "x", None, 1, "tri|age")


def test_log_inserts_after_last_item_and_is_idempotent_per_line(cfg):
    line = tr.log(cfg, "idea", "Cache the tables", "Project - Beta", 7, "triage", today=TODAY)
    text = (cfg.vault / "Daily Notes" / f"{TODAY}.md").read_text()
    lines = text.split("\n")
    i = lines.index(line)
    assert lines[i - 1] == "- [[Some note]] | a line the user wrote"
    assert lines[i + 1] == "" and lines[i + 2] == "## Predictions for Today"
    assert tr.log(cfg, "idea", "Cache the tables", "Project - Beta", 7, "triage", today=TODAY) == line
    assert (cfg.vault / "Daily Notes" / f"{TODAY}.md").read_text() == text
    # a different line for the same item (an amend, or held then filed) is appended; item 7 and item 70 are distinct
    held = tr.log(cfg, "todo", None, None, 7, "triage", today=TODAY, held_reason=tr.HELD_TODO)
    other = tr.log(cfg, "idea", "Seventy", None, 70, "triage", today=TODAY)
    body = (cfg.vault / "Daily Notes" / f"{TODAY}.md").read_text()
    assert body.count("| item 7 |") == 2 and held in body and other in body
    idx = body.index
    assert idx(line) < idx(held) < idx(other) < idx("## Predictions for Today")


def test_log_creates_daily_note_from_template(tmp_path):
    _, c = make_vault(tmp_path, daily=False)
    cfg = pc.load_config(c)
    tr.log(cfg, "todo", None, None, 3, "triage", today="2026-12-02", held_reason=tr.HELD_TODO)
    text = (cfg.vault / "Daily Notes" / "2026-12-02.md").read_text()
    assert "date: 2026-12-02" in text and "{{date}}" not in text
    lines = text.split("\n")
    at = lines.index("- capture | held | todo | todo needs a program or project | item 3 | triage")
    assert lines[at - 2:at] == ["![Daily.base](Daily.base)", ""]
    assert lines[at + 1:at + 3] == ["", "---"]


def test_log_template_without_heading_gets_one(tmp_path):
    _, c = make_vault(tmp_path, daily=False)
    cfg = pc.load_config(c)
    (cfg.vault / "Templates/Daily Note Template.md").write_text("---\ntags:\n  - daily\n---\n## Other\n\nx\n")
    tr.log(cfg, "idea", "T", None, 4, "triage", today="2026-12-04")
    text = (cfg.vault / "Daily Notes" / "2026-12-04.md").read_text()
    assert text.index("## Other") < text.index("## Notes") < text.index("| item 4 |")


def test_log_missing_template_exits_4_and_writes_no_skeleton(tmp_path):
    _, c = make_vault(tmp_path, daily=False)
    cfg = pc.load_config(c)
    (cfg.vault / "Templates/Daily Note Template.md").unlink()
    with pytest.raises(pc.PortfolioError) as e:
        tr.log(cfg, "idea", "T", None, 4, "triage", today="2026-12-06")
    assert e.value.code == 4 and "template is missing" in str(e.value)
    assert not (cfg.vault / "Daily Notes" / "2026-12-06.md").exists()


def test_log_fenced_heading_in_template_gets_a_real_one(tmp_path):
    """A heading inside a fence is not a heading: ensure_daily_note appends a real one (the same base the weekly agent writes into), so the line lands."""
    _, c = make_vault(tmp_path, daily=False)
    cfg = pc.load_config(c)
    (cfg.vault / "Templates/Daily Note Template.md").write_text("---\ntags: [daily]\n---\n```\n## Notes\n```\n")
    tr.log(cfg, "idea", "T", None, 4, "triage", today="2026-12-05")
    text = (cfg.vault / "Daily Notes" / "2026-12-05.md").read_text()
    assert text.count("## Notes") == 2 and text.index("```\n## Notes\n```") < text.rindex("## Notes") < text.index("| item 4 |")


def test_log_daily_note_path_that_is_not_a_file_exits_4(tmp_path):
    _, c = make_vault(tmp_path, daily=False)
    cfg = pc.load_config(c)
    (cfg.vault / "Daily Notes" / "2026-12-07.md").mkdir()
    with pytest.raises(pc.PortfolioError) as e:
        tr.log(cfg, "idea", "T", None, 4, "triage", today="2026-12-07")
    assert e.value.code == 4 and "not a regular file" in str(e.value)



@pytest.mark.parametrize("section,msg", [
    ('[triage]\nfoo = 1\n', "unknown keys: foo"),
    ('[triage]\ntasks_dir = "/abs"\n', "triage.tasks_dir must be a relative path"),
    ('[triage]\ntasks_dir = "../x"\n', "triage.tasks_dir must be a relative path"),
    ('[triage]\ntype_aliases = { nope = ["x"] }\n', "unknown type 'nope'"),
    ('[triage]\ntype_aliases = { idea = ["todo"] }\n', "listed under both"),
    ('[triage]\ntype_aliases = { idea = "x" }\n', "must be a list of plain words"),
    ('[triage]\ntype_aliases = { idea = ["a:b"] }\n', "must be a list of plain words"),
    ('[triage]\ntype_aliases = { idea = ["work"] }\n', "is an area name or a reserved word"),
    ('[triage]\ntype_aliases = { idea = ["Drop"] }\n', "is an area name or a reserved word"),
])
def test_bad_triage_config(tmp_path, section, msg):
    _, c = make_vault(tmp_path, triage_section=section)
    with pytest.raises(pc.PortfolioError) as e:
        pc.load_config(c)
    assert e.value.code == 2 and msg in str(e.value)


def test_triage_section_must_be_a_table():
    with pytest.raises(pc.PortfolioError) as e:
        pc.load_triage_section("x")   # type: ignore[arg-type]
    assert e.value.code == 2 and "must be a table" in str(e.value)


def test_alias_dedupe_and_symlink_escape(tmp_path):
    _, c = make_vault(tmp_path, triage_section='[triage]\ntype_aliases = { idea = ["Idea"] }\n')
    assert pc.load_config(c).triage.type_aliases["idea"] == ["idea"]
    vault = tmp_path / "vault"
    outside = tmp_path / "outside"
    outside.mkdir()
    (vault / "Templates").rename(tmp_path / "tpl-moved")
    (vault / "Templates").symlink_to(outside)
    with pytest.raises(pc.PortfolioError) as e:
        pc.load_config(c)
    assert "resolves outside the vault" in str(e.value)


def test_defaults_file_loads(tmp_path):
    """The shipped config-defaults carry a [triage] block that round-trips through load_triage_section."""
    import tomllib
    data = tomllib.loads((Path(__file__).resolve().parents[1] / "config-defaults/config.toml").read_text())
    t = pc.load_triage_section(data["triage"])
    assert t.type_aliases == ALIASES


# --------------------------------------------------------------------- cli ----
def run(*args, stdin: str | None = None):
    return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], capture_output=True, text=True, input=stdin)


ROUTE_KEYS = {"type", "scope", "tags", "title", "url", "body_clip", "kind", "area", "status", "held_reason", "held_code", "target_page", "target_dir", "needs_browser", "icebox", "has_attachment"}
PARSE_KEYS = {"type", "scope", "tags", "title", "url", "body_clip", "error", "error_code", "share_candidate"}


def ok(r):
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_cli_parse_route_resolve_log(tmp_path):
    vault, c = make_vault(tmp_path)
    out = ok(run("--config", str(c), "parse", "--subject", "Idea, beta: x"))
    assert out["scope"] == "beta" and set(out) == PARSE_KEYS
    body = tmp_path / "body.txt"
    body.write_text("https://example.com/n")
    out = ok(run("--config", str(c), "route", "--subject", "Idea Lab: a newsletter", "--body-file", str(body)))
    assert (out["type"], out["needs_browser"]) == ("clip", True) and set(out) == ROUTE_KEYS
    assert ok(run("--config", str(c), "route", "--subject", "", "--attachment", "IMG.jpeg"))["title"] == "IMG.jpeg"
    assert ok(run("--config", str(c), "parse", "--correction", "--body-file", "-", stdin="Idea\n> q")) == {"mode": "type", "value": "idea", "scope": None}
    out = ok(run("--config", str(c), "resolve", "dup"))
    assert out["error"].startswith("ambiguous scope") and set(out) == {"kind", "page", "area", "status", "error", "error_code"}
    r = run("--config", str(c), "log", "--kind", "idea", "--note", "T", "--target", "Project - Beta", "--item", "5", "--today", TODAY)
    assert r.returncode == 0 and json.loads(r.stdout)["date"] == TODAY
    assert "| item 5 |" in (vault / "Daily Notes" / f"{TODAY}.md").read_text()


def test_cli_subject_with_a_lone_surrogate_is_filed_not_crashed(tmp_path):
    _, c = make_vault(tmp_path)
    out = ok(run("--config", str(c), "parse", "--subject", "Idea, beta: cache \udce2 tables"))
    assert out["title"] == "cache \ufffd tables" and out["error"] is None


def test_find_separator_is_linear_on_a_long_line():
    import time as _t
    line = "Idea " + "a.b " * 30000 + "end"
    t = _t.perf_counter()
    tr.find_separator(line)
    assert _t.perf_counter() - t < 1.0


def tr_aliases():
    return pc.load_config(make_vault(Path(tempfile.mkdtemp()))[1]).triage.type_aliases


def test_correction_full_clip_line_is_a_line_correction():
    assert tr.parse_correction("Clip, beta: Post by someone\n> quoted", tr_aliases()) == tr.Correction("line", "Clip, beta: Post by someone")


def test_safe_reason_and_quote_leave_no_live_wikilink_and_escape_pipes():
    assert tr.safe_reason("[[[evil]]]") == "[evil]" and "[[" not in tr.safe_reason("[[[[x]]]]")
    assert tr.safe_reason("a\\|b") == "a\\\\\\|b"
    assert tr._quote("[[[Beta]]]") == "[Beta]"
    assert tr.safe_reason("unknown scope '![x](https://evil/t.png)'") == "unknown scope '! [x] (https://evil/t.png)'"
    assert tr.safe_reason("<img src=x>") == "‹img src=x›"


def test_format_capture_line_rejects_blank_fields():
    with pytest.raises(pc.PortfolioError):
        tr.format_capture_line("idea", "   ", None, 1, "triage")
    with pytest.raises(pc.PortfolioError):
        tr.format_capture_line("idea", "T", None, 1, "")
    assert tr.format_capture_line("idea", "T", "  ", 1, "triage").endswith("| idea → unassigned | item 1 | triage")


def test_cli_cleans_surrogates_in_every_string_argument(tmp_path):
    vault, c = make_vault(tmp_path)
    out = ok(run("--config", str(c), "resolve", "bad\udce2scope"))
    assert out["error"].startswith("unknown scope 'bad\ufffdscope'")
    r = run("--config", str(c), "log", "--kind", "idea", "--note", "bad\udce2", "--item", "1", "--today", TODAY)
    assert r.returncode == 0 and "[[bad\ufffd]]" in json.loads(r.stdout)["line"]


def test_resolve_case_insensitive_prefix_and_page_fault_for_a_malformed_page(tmp_path):
    vault, c = make_vault(tmp_path)
    cfg = pc.load_config(c)
    (cfg.projects / "Project - BadType.md").write_text("---\ntype: [project]\nstatus: active\n---\n")
    r = tr.resolve("badtype", cfg)
    assert r.error_code == "page_fault" and "BadType" in r.error
    assert tr.resolve("BETA", cfg).page == "Project - Beta"


def test_cli_errors(tmp_path):
    vault, c = make_vault(tmp_path)
    assert run("--config", str(c), "log", "--kind", "idea", "--item", "1").returncode == 2
    assert run("--config", str(c), "log", "--kind", "idea", "--note", "x", "--item", "1", "--today", "1/2/26").returncode == 2
    assert run("--config", str(c), "log", "--kind", "idea", "--note", "x", "--item", "1", "--today", "2026-13-45").returncode == 2
    assert not (vault / "Daily Notes" / "2026-13-45.md").exists()
    assert run("--config", str(tmp_path / "missing.toml"), "resolve", "x").returncode == 2
    r = run("--config", str(c), "parse", "--subject", "x", "--body-file", str(tmp_path / "nope.txt"))
    assert r.returncode == 2 and "cannot read --body-file" in r.stderr
    assert run("--config", str(c), "parse", "--correction").returncode == 2
    raw = subprocess.run([sys.executable, "-I", str(Path(tr.__file__)), "--config", str(c), "route", "--subject", "Idea, beta: x", "--body-file", "-"], input=b"caf\xe9", capture_output=True)
    assert raw.returncode == 0 and json.loads(raw.stdout)["type"] == "idea"
    assert run("--config", str(c), "log", "--kind", "clip", "--note", "x", "--item", "1", "--today", TODAY).returncode == 2
    (vault / "Daily Notes" / f"{TODAY}.md").write_text("---\ntags: [daily]\n---\n## Other\n")
    r = run("--config", str(c), "log", "--kind", "idea", "--note", "x", "--item", "1", "--today", TODAY)
    assert (r.returncode, r.stdout) == (4, "") and "## Notes" in r.stderr

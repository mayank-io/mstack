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
    # a colon needs no space; a comma head without a title is grammar; whitespace is normalised; wikilinks are scopes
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
    # colons and dots inside any URL never separate; common abbreviations do not end the head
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


# -------------------------------------------------------- parse_many (M3.5) ----
X1, X2, X3 = "https://x.com/u/status/1", "https://x.com/u/status/2", "https://x.com/u/status/3"
MANY = [
    # id, subject, body, kwargs, [(type, scope, title, url, inherited)], [(point text, child)], error
    ("m1", "Idea, alpha: clipper model", "", {}, [("idea", "alpha", "clipper model", None, False)], [], None),
    ("m2", "Note, beta: add to launch checklist", "first line\nsecond line\nthird line", {}, [("note", "beta", "add to launch checklist", None, False)], [], None),
    ("m3", "Clip: Post by a founder", f"{X1}\n\nthnx, -ab", {}, [("clip", None, "Post by a founder", X1, False)], [], None),
    ("m4", "Idea, alpha: clipper model", "- compare with the deck\n- this contradicts the owner", {}, [("idea", "alpha", "clipper model", None, False)],
     [("compare with the deck", 1), ("this contradicts the owner", 1)], None),
    ("m5", "Todo, beta: send the deck", f"Idea, alpha: clipper model\n{X1}", {},
     [("todo", "beta", "send the deck", None, False), ("idea", "alpha", "clipper model", None, False), ("clip", "beta", X1, X1, True)], [], None),
    ("m6", "Thoughts on the week", f"- Todo, beta: send the deck\n- the pricing page needs work\n- {X2}", {},
     [("todo", "beta", "send the deck", None, False), ("clip", None, X2, X2, False)], [("Thoughts on the week", 1), ("the pricing page needs work", 1)], None),
    ("m7", X3, "", {}, [("clip", None, X3, X3, False)], [], None),
    ("m8", "Clip: deck", "some prose about the deck", dict(has_attachment=True, attachment_name="deck.pdf"), [("clip", None, "deck", None, False)], [], None),
    ("m9", "Lesson: measure age from entry into the state", "moment: the queue review", {}, [("lesson", None, "measure age from entry into the state", None, False)], [], None),
    ("m10", "", "Idea, gamma: tool calls\nIdea, delta: checkpoint import", {}, [("idea", "gamma", "tool calls", None, False), ("idea", "delta", "checkpoint import", None, False)], [], None),
    ("m11", "hello", "nothing parseable here", {}, [], [], "no capture type"),
    ("m13", "Idea, alpha: x", "On Mon, Dec 1, 2026 at 9:00 AM Portfolio <q@example.com> wrote:\n> Could not file item 7\n> Received: x\n\n- one more point", {},
     [("idea", "alpha", "x", None, False)], [("one more point", 1)], None),
    ("m14", "Clip: a", "Clip: b", {}, [("clip", None, "a", None, False), ("clip", None, "b", None, False)], [], None),
    ("m15", "Idea, alpha: x", "From: someone <s@example.com>\nSent: Monday\nIdea, zeta: not mine", {}, [("idea", "alpha", "x", None, False)], [], None),
]


@pytest.mark.parametrize("mid,subject,body,kw,children,points,error", MANY, ids=[m[0] for m in MANY])
def test_parse_many_table(cfg, mid, subject, body, kw, children, points, error):
    got = tr.parse_many(subject, body, cfg=cfg, **kw)
    assert [(c.type, c.scope, c.title, c.url, c.inherited) for c in got.children] == children, mid
    assert [(p.text, p.child) for p in got.points] == points, mid
    assert got.error == error, mid


def test_parse_many_bodies_and_errors(cfg):
    m2 = tr.parse_many("Note, beta: add to launch checklist", "first line\nsecond line\nthird line", cfg=cfg).children[0]
    assert m2.body == "first line\nsecond line\nthird line" and m2.body_clip is True
    m8 = tr.parse_many("Clip: deck", "some prose about the deck", cfg=cfg, has_attachment=True, attachment_name="deck.pdf").children[0]
    assert m8.body == "some prose about the deck" and m8.error is None
    m9 = tr.parse_many("Lesson: measure age from entry into the state", "moment: the queue review", cfg=cfg).children[0]
    assert m9.body == "moment: the queue review"
    m14 = tr.parse_many("Clip: a", "Clip: b", cfg=cfg)
    assert [c.error for c in m14.children] == ["clip without content", "clip without content"] and m14.error is None
    m15 = tr.parse_many("Idea, alpha: x", "From: someone <s@example.com>\nSent: Monday\nIdea, zeta: not mine", cfg=cfg).children[0]
    assert m15.body == "From: someone <s@example.com>\nSent: Monday\nIdea, zeta: not mine"
    held = tr.parse_many("hello", "nothing parseable here", cfg=cfg)
    assert (held.children, held.error_code) == ([], "no_type")
    assert tr.parse("Note, beta: x", "", type_aliases=ALIASES).error is None and tr.parse("Note, beta:", "", type_aliases=ALIASES).error == "empty title"
    assert tr.parse("Notes, Startups: a list", "the text", type_aliases=ALIASES).type == "note"
    assert tr.parse_many("Idea, alpha: x", "Note that the deck is late", cfg=cfg).points == [tr.Point("Note that the deck is late", 1)]   # a type word without its marker is prose


def test_parse_many_caps_points_and_children(cfg):
    body = "\n".join(f"- point {i}" for i in range(1, 61))
    got = tr.parse_many("Idea, alpha: x", body, cfg=cfg)
    assert len(got.children) == 1 and len(got.points) == 20
    assert got.points[18].text == "point 19" and got.points[19].child == 1
    assert got.points[19].text.startswith("point 20 (and 40 more lines: point 21 / point 22 / ") and got.points[19].text.endswith("point 60)")
    got = tr.parse_many("Idea, alpha: x", "\n".join(f"- p{i}" for i in range(1, 22)), cfg=cfg)
    assert len(got.points) == 20 and got.points[19].text == "p20 (and 1 more line: p21)"
    urls = "\n".join(f"https://x.com/u/status/{i}" for i in range(1, 9))
    got = tr.parse_many("Idea, alpha: x", urls, cfg=cfg)
    assert [c.type for c in got.children] == ["idea"] + ["clip"] * 5 and all(c.scope == "alpha" and c.inherited for c in got.children[1:])
    assert [p.text for p in got.points] == [f"https://x.com/u/status/{i}" for i in (6, 7, 8)] and {p.child for p in got.points} == {6}


def test_parse_many_prose_after_a_body_child_and_a_bullet_grammar_child(cfg):
    got = tr.parse_many("Idea, alpha: x", "Clip: pasted\nthe pasted text\nmore of it\n- Todo, beta: call them", cfg=cfg)
    assert [(c.type, c.title) for c in got.children] == [("idea", "x"), ("clip", "pasted"), ("todo", "call them")]
    assert got.children[1].body == "the pasted text\nmore of it" and got.children[1].body_clip is True and got.points == []
    assert got.children[0].body == "" and got.children[2].body == ""
    got = tr.parse_many("Idea, alpha: x", "Idea, beta: y\nsome prose under the second idea", cfg=cfg)
    assert got.points == [tr.Point("some prose under the second idea", 2)]
    got = tr.parse_many("Some page title", "https://example.com/n", cfg=cfg)   # a share sheet stays one clip, never a point plus a child
    assert [(c.type, c.url) for c in got.children] == [("clip", "https://example.com/n")] and got.points == []


def test_parse_many_sign_offs_never_eat_content(cfg):
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "- a\nThanks for the review earlier, compare\n- b", cfg=cfg).points] == ["a", "Thanks for the review earlier, compare", "b"]
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "- a\n- pricing", cfg=cfg).points] == ["a", "pricing"]
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "- a point\nBest idea is to compare with the deck", cfg=cfg).points] == ["a point", "Best idea is to compare with the deck"]
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "- point a\n\nThanks,\nAlex", cfg=cfg).points] == ["point a"]
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "- point a\nCheers\nAlex Smith\nCEO, Example Inc\n+1 555 123 4567\n[image: logo]", cfg=cfg).points] == ["point a"]   # a signature block under a sign-off
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "- p\n\nThanks,\n-Alex", cfg=cfg).points] == ["p"]
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "- p\nThanks\n-ab", cfg=cfg).points] == ["p"]
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "- a\nThanks\nfollow up with legal", cfg=cfg).points] == ["a", "Thanks follow up with legal"]   # lowercase text under a sign-off is content
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "- a\nThanks!\n\nAlso check pricing\nand the deck", cfg=cfg).points] == ["a", "Thanks!", "Also check pricing and the deck"]
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "- a\n[image: chart.png]\n- b", cfg=cfg).points] == ["a", "b"]
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "- point a\nCheers\nAlex Smith", cfg=cfg).points] == ["point a"]
    assert tr.parse_many("Note, beta: launch checklist", "- buy domain\n- write copy\n- ship", cfg=cfg).children[0].body == "- buy domain\n- write copy\n- ship"   # a note's bullets are its text
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "- a\n\n-ab", cfg=cfg).points] == ["a"]


def test_parse_many_quotes_forwards_and_outlook(cfg):
    fwd = "From: the call with the client, two things\n- point a\n- point b"   # the body keeps the bullets as written
    got = tr.parse_many("Idea, alpha: x", fwd, cfg=cfg)   # the user's own "From:" line is prose, not a header
    assert [p.text for p in got.points] == ["From: the call with the client, two things", "point a", "point b"] and got.children[0].body == fwd
    got = tr.parse_many("Idea, alpha: x", "- mine\nBegin forwarded message:\n\nFrom: Someone <s@example.com>\nSubject: hi\n\nIdea, zeta: not mine", cfg=cfg)
    assert [c.scope for c in got.children] == ["alpha"] and [p.text for p in got.points] == ["mine"] and "Idea, zeta: not mine" in got.children[0].body
    got = tr.parse_many("Clip: news", "intro line\nFrom: News <n@example.com>\nDate: Monday\n\nView in browser https://trk.example.com/a", cfg=cfg)
    assert got.children[0].url is None and "trk.example.com" in got.children[0].body   # the forwarded mail's links are text, never the clip's link
    outlook = "RE: ok\r\n- one more\r\n\r\n________________________________\r\nFrom: Portfolio <q@example.com>\r\nSent: Monday\r\nSubject: Idea, alpha: x\r\n\r\nFiled under beta\r\nTodo, beta: their item\r\n"
    got = tr.parse_many("Idea, alpha: x", outlook, cfg=cfg)
    assert [c.type for c in got.children] == ["idea"] and [p.text for p in got.points] == ["RE: ok", "one more"] and "their item" not in got.children[0].body
    unmarked = "- mine\nOn Mon, Dec 1, 2026 at 9:00 AM Portfolio <q@example.com> wrote:\n1. Filed under beta\nIdea, zeta: quoted"
    got = tr.parse_many("Idea, alpha: x", unmarked, cfg=cfg)   # an unmarked quote ends the user's text
    assert [c.scope for c in got.children] == ["alpha"] and [p.text for p in got.points] == ["mine"]
    marked = "- mine\nOn Mon, Dec 1, 2026 at 9:00 AM Portfolio <q@example.com> wrote:\n> Filed under beta\n> Idea, zeta: quoted\n- after the quote"
    assert [p.text for p in tr.parse_many("Idea, alpha: x", marked, cfg=cfg).points] == ["mine", "after the quote"]


def test_parse_many_subject_repeated_in_body_is_one_capture(cfg):
    got = tr.parse_many("Idea, alpha: x", "Idea, alpha: x\n- compare with the deck", cfg=cfg)   # iOS Notes: the first line is the subject and the body's first line
    assert [c.type for c in got.children] == ["idea"] and got.points == [tr.Point("compare with the deck", 1)]
    assert len(tr.parse_many("Todo, beta: send deck", "Todo, beta: send deck", cfg=cfg).children) == 1
    assert len(tr.parse_many("Note, beta: call notes", "Note, beta: call notes\nthe notes", cfg=cfg).children) == 1
    got = tr.parse_many("Todo, beta: send thank-you cards", "Thanks\n- Ravi\n- Priya", cfg=cfg)   # a bulleted name is a bullet, never a signature
    assert [p.text for p in got.points] == ["Thanks", "Ravi", "Priya"]
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "- a\nRegards\nCall Ravi Tomorrow", cfg=cfg).points] == ["a", "Regards Call Ravi Tomorrow"]   # three Title Case words are a sentence, not a name


SHARED = "https://x.example.com/someone/status/123?a=k1&s=43"
PREVIEW = "Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do\neiusmod tempor incididunt ut labore et dolore\nmagna…"
CARD = (f"[image: avatar_400x400.jpg]\n<{SHARED}>\nSample Author (@sample_handle) 1.1K likes · 28 replies\n<{SHARED}>\nx.example.com\n<{SHARED}>\n<{SHARED}>\n")
CARD_MAIL = PREVIEW + "\n" + CARD


@pytest.fixture
def aliases(cfg):
    return cfg.triage.type_aliases


def test_strip_link_cards_drops_only_the_cards_furniture(aliases):
    """The image line, the metadata line, the host line and repeats of the link go; the preview text and every remark stay."""
    assert tr.strip_link_cards(CARD_MAIL, aliases).strip() == f"{PREVIEW}\n<{SHARED}>"
    got = tr.strip_link_cards(f"Worth a test on our site\n\n{CARD_MAIL}\nCompare with the audit we ran", aliases)
    assert got.split("\n") == ["Worth a test on our site", "", *PREVIEW.split("\n"), f"<{SHARED}>", "", "Compare with the audit we ran"]
    assert tr.strip_link_cards(f"{SHARED}\nA page title\nx.example.com\nmy own remark", aliases) == f"{SHARED}\nA page title\nmy own remark"
    assert tr.strip_link_cards(f"read this\n{SHARED}\nwww.x.example.com", aliases) == f"read this\n{SHARED}"
    for body in (f"{SHARED}\nA page title", f"{SHARED}\nA page title\nother.example.org", f"{SHARED}\nx.example.com is slow today",
                 f"x.example.com\n{SHARED}", f"[image: a.png]\n{SHARED}"):
        assert tr.strip_link_cards(body, aliases) == body


def test_strip_link_cards_binds_the_host_line_to_the_nearest_link_only(aliases):
    a, b = "https://x.com/a/status/1", "https://x.com/b/status/2"
    body = f"{a}\ncheck pricing\n<{b}>\nSample Author (@sample_handle) 3 likes · 1 reply\nx.com"
    assert tr.strip_link_cards(body, aliases) == f"{a}\ncheck pricing\n<{b}>"   # the remark between two same-host links stays
    yt = "https://youtube.com/watch?v=abc"
    body = f"{yt}\nPreview of a talk\n[image: a.jpg]\n<{b}>\nSample Author (@sample_handle) 3 likes · 1 reply\nx.com"
    assert tr.strip_link_cards(body, aliases) == f"{yt}\nPreview of a talk\n<{b}>"   # the other link above the image card stays
    body = f"Todo, beta: try it\n[image: a.jpg]\n<{b}>\nx.com"
    assert tr.strip_link_cards(body, aliases) == f"Todo, beta: try it\n<{b}>"   # a capture above an image card stays
    body = f"<{b}>\nTodo, beta: try it\nx.com"
    assert tr.strip_link_cards(body, aliases) == body   # a capture line between: no card
    short = "https://youtu.be/abc?si=k"
    assert tr.strip_link_cards(f"[image: thumb.jpg]\n<{short}>\nA talk on caching\nwww.youtube.com", aliases) == f"<{short}>\nA talk on caching"
    assert tr.strip_link_cards(f"<https://mobile.twitter.com/a/status/1>\nx.com", aliases) == "<https://mobile.twitter.com/a/status/1>"


def test_strip_link_cards_survives_a_malformed_link(aliases, cfg):
    body = "https://[bad\nx.com"
    assert tr.strip_link_cards(body, aliases) == body
    assert tr.parse_many("Idea, alpha: x", body, cfg=cfg).children[0].type == "idea"


def test_parse_many_share_sheet_card_leaves_only_the_preview_text(cfg):
    """The card's metadata line and host are never points; its preview text is (the receipt hides it when it is the page's own text)."""
    flat = " ".join(PREVIEW.split("\n"))
    got = tr.parse_many("Some page title", CARD_MAIL, cfg=cfg)
    assert [p.text for p in got.points] == [flat] and [(c.type, c.url) for c in got.children] == [("clip", SHARED)]
    got = tr.parse_many("Clip: use the model for SEO", f"{SHARED}\n{CARD}", cfg=cfg)
    assert got.points == [] and len(got.children) == 1 and got.children[0].url == SHARED
    got = tr.parse_many("Clip: use the model for SEO", f"{CARD_MAIL}\ntry it on the blog first", cfg=cfg)
    assert [p.text for p in got.points] == [flat, "try it on the blog first"]


def test_parse_many_signoffs_are_no_points_but_bullets_are(cfg):
    for body in (f"{SHARED}\nthnx,\n-sam", f"{SHARED}\n\n\nthnx,\n-sam\n\n", f"{SHARED}\nThanks\n-alex", f"{SHARED}\nthnx, -sam", f"{SHARED}\nthnx,\nsam"):
        got = tr.parse_many("Clip: a post about a lunch", body, cfg=cfg)
        assert got.points == [], body
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "- a\n-beta", cfg=cfg).points] == ["a", "-beta"]   # no sign-off above: content
    got = tr.parse_many("Idea, alpha: x", "- compare with the deck\nthnx, -sam", cfg=cfg)   # one line joined: still a sign-off
    assert [p.text for p in got.points] == ["compare with the deck"]
    got = tr.parse_many("Todo, beta: CLI flags", "- add dry-run\n- -v", cfg=cfg)   # a bullet is never a sign-off
    assert [p.text for p in got.points] == ["add dry-run", "-v"]
    got = tr.parse_many("Idea, alpha: x", "- a\nthnx,\nsam", cfg=cfg)   # a wrapped prose sign-off, read as one line
    assert [p.text for p in got.points] == ["a"]


def test_parse_many_extra_word_captures_are_held_children_not_points(cfg):
    got = tr.parse_many("Todo, beta, gamma: call the clerk", "Idea, alpha: x", cfg=cfg)
    assert [(c.type, c.error_code) for c in got.children] == [("todo", "extra_word"), ("idea", None)] and got.points == []
    got = tr.parse_many("Idea, alpha: x", "Todo, beta, gamma: call the clerk", cfg=cfg)
    assert [(c.type, c.error_code) for c in got.children] == [("idea", None), ("todo", "extra_word")]
    assert tr.parse_many("Todo, beta, gamma: call the clerk", "", cfg=cfg).children[0].error_code == "extra_word"
    got = tr.parse_many("Idea, alpha: x", "- a\n\nBest\nTodo, Beta: Call Bob", cfg=cfg)   # a capture under a sign-off is still a capture
    assert [c.type for c in got.children] == ["idea", "todo"] and [p.text for p in got.points] == ["a", "Best"]
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "Thanks\n- Follow Up Monday", cfg=cfg).points] == ["Thanks", "Follow Up Monday"]


def test_parse_many_external_review_round(cfg, tmp_path):
    on = "On second thought, check the deck\nOn Mon, Dec 1, 2026 at 9:00 AM P <q@x> wrote:\n> quoted"
    assert [p.text for p in tr.parse_many("Idea, alpha: x", on, cfg=cfg).points] == ["On second thought, check the deck"]   # a user line starting with "On " above a real header
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "On Monday\n> On Tue, Dec 1 wrote:\n> q", cfg=cfg).points] == ["On Monday"]
    fwd = "---------- Forwarded message ---------\nFrom: Alice <a@example.com>\nDate: Mon\nSubject: Re: Plan\n\nSounds good!\nSent from my iPhone\n\nOn Mon Bob <b@example.com> wrote:\n> Crucial launch plan details"
    assert "Crucial launch plan details" in tr.parse_many("Fwd: Clip: launch thread", fwd, cfg=cfg).children[0].body   # a forwarded thread is not cut at its own signature
    assert "Full article text here" in tr.parse_many("Fwd: Clip: weekly", "---------- Forwarded message ---------\nFrom: News <n@example.com>\nSubject: Weekly\n\n--\nFull article text here", cfg=cfg).children[0].body
    got = tr.parse_many("Clip: pasted post", "The pasted text here.\nTodo, beta: call Bob\nhttps://x.com/u/status/1", cfg=cfg)   # a link after another capture is its own child
    assert [(c.type, c.url, c.body_clip) for c in got.children] == [("clip", None, True), ("todo", None, False), ("clip", "https://x.com/u/status/1", False)]
    got = tr.parse_many("Clip: a", "Clip: b\nhttps://x.com/u/status/1", cfg=cfg)
    assert [(c.title, c.url, c.error) for c in got.children] == [("a", None, "clip without content"), ("b", None, "clip without content"), ("https://x.com/u/status/1", "https://x.com/u/status/1", None)]
    got = tr.parse_many("Clip, alpha, extra: title", "https://x.com/u/status/1", cfg=cfg)   # a held subject never swallows the link
    assert [(c.error_code, c.url) for c in got.children] == [("extra_word", None), (None, "https://x.com/u/status/1")]
    got = tr.parse_many("Todo, beta, gamma: call the clerk", "https://x.com/u/status/1", cfg=cfg)
    assert [(c.type, c.error_code) for c in got.children] == [("todo", "extra_word"), ("clip", None)]
    got = tr.parse_many("Fwd: Interesting Article", "https://example.com/article\n\n---------- Forwarded message ---------\nFrom: Alice <a@example.com>\nSubject: Article\n\nCheck this out", cfg=cfg)
    assert [(c.type, c.title, c.url) for c in got.children] == [("clip", "Interesting Article", "https://example.com/article")] and got.children[0].body.endswith("Check this out")
    got = tr.parse_many("", "[image: logo.png]\nIdea, alpha: x", cfg=cfg)   # a blank subject takes the first real line
    assert [c.type for c in got.children] == ["idea"] and got.points == []
    assert tr.parse_many("", "Sent from my iPhone\nAlex\n\nIdea, alpha: x", cfg=cfg).points == []
    got = tr.parse_many("", "On Mon, Dec 1, 2026 at 9:00 AM Alice <a@example.com> wrote:\nIdea, zeta: quoted", cfg=cfg)
    assert got.children == [] and got.error_code == "no_type"
    c = tr.parse_many("Fwd: Clip:", "---------- Forwarded message ---------\nFrom: N <n@example.com>\nSubject: S\n\nRead https://trk.example.com/a", cfg=cfg).children[0]
    assert (c.title, c.url, c.error_code) == ("", None, "empty_title")   # a tracking link is never a title
    c = tr.parse_many("Fwd: Clip: deck", "---------- Forwarded message ---------\nFrom: N <n@example.com>\nSubject: S\n\nRead https://trk.example.com/a", cfg=cfg, has_attachment=True, attachment_name="deck.pdf").children[0]
    assert (c.url, c.body_clip, c.error) == (None, False, None)
    got = tr.parse_many("Todo, beta, #gtm: send the deck", "Clip: https://example.com/other\nhttps://example.com/bare", cfg=cfg)   # only a bare link inherits
    assert [(c.scope, c.inherited) for c in got.children[1:]] == [(None, False), ("beta", True)]
    (tmp_path / "second").mkdir()
    _, c2 = make_vault(tmp_path / "second")
    c2.write_text(c2.read_text() + "\n[capture]\nmax_children = 2\n")
    got = tr.parse_many("Idea, alpha: x", "Note: I will be away\nTodo, beta: call Bob", cfg=pc.load_config(c2))   # a remark never takes a child slot
    assert [c.type for c in got.children] == ["idea", "todo"] and got.points == [tr.Point("Note: I will be away", 1)]
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "- first\n- second\nNote: third", cfg=cfg).points] == ["first", "second", "Note: third"]
    got = tr.parse_many("Idea: build cache", "https://a.com https://b.com", cfg=cfg)   # two links on one prose line are prose, not a share sheet
    assert [c.type for c in got.children] == ["idea"] and got.points == [tr.Point("https://a.com https://b.com", 1)]
    import time
    t0 = time.perf_counter(); tr.parse_many("Idea, alpha: x", "From: " + "a" * 100_000, cfg=cfg); assert time.perf_counter() - t0 < 1.0
    t0 = time.perf_counter(); tr.parse_corrections("signed in" + "!" * 100_000 + "x", cfg); assert time.perf_counter() - t0 < 1.0


def test_parse_many_forwards_become_child_one_text(cfg):
    gmail = "---------- Forwarded message ---------\nFrom: A <a@example.com>\nDate: Mon\nSubject: news\nTo: me\n\nLong article text here. https://example.com/a"
    for subject in ("Fwd: Clip: article", "Fwd: Note, beta: article", "Fwd: Lesson: measure age"):
        c = tr.parse_many(subject, gmail, cfg=cfg).children[0]
        assert (c.error, c.url) == (None, None) and "Long article text here" in c.body, subject
        assert c.body_clip is (c.type in ("clip", "note")), subject
    ios = "my comment\n\nSent from my iPhone\n\nBegin forwarded message:\n\nFrom: A <a@example.com>\nSubject: news\n\nimportant forwarded text"
    c = tr.parse_many("Fwd: Clip: article", ios, cfg=cfg).children[0]
    assert c.error is None and c.body.startswith("my comment") and c.body.endswith("important forwarded text") and c.body_clip
    c = tr.parse_many("Idea, alpha: x", "mine\n-- \nAlex\n\n---------- Forwarded message ---------\nFrom: A <a@example.com>\nDate: Mon\n\nforwarded", cfg=cfg).children[0]
    assert c.body == "mine\n\n---------- Forwarded message ---------\nFrom: A <a@example.com>\nDate: Mon\n\nforwarded"
    got = tr.parse_many("Idea, alpha: x", "From: someone\nSent: Monday, December 1, 2026\nIdea, zeta: not mine", cfg=cfg)   # row 15 with a header block and no address
    assert [c.scope for c in got.children] == ["alpha"] and got.children[0].body.startswith("From: someone")
    outlook_fwd = "Worth reading.\r\n\r\n________________________________\r\nFrom: News <n@example.com>\r\nSent: Monday\r\nTo: me\r\nSubject: Weekly\r\n\r\nLong article text here."
    c = tr.parse_many("FW: Note, beta: newsletter", outlook_fwd, cfg=cfg).children[0]   # a FW: subject makes the Outlook separator a forward
    assert c.error is None and c.body.startswith("Worth reading.") and c.body.endswith("Long article text here.") and "________" not in c.body
    c = tr.parse_many("FW: Clip: newsletter", outlook_fwd.split("\r\n", 2)[2], cfg=cfg).children[0]
    assert c.error is None and c.body_clip


def test_parse_many_subject_shapes(cfg):
    got = tr.parse_many("", "- Idea, beta: x\n- Todo, beta: y", cfg=cfg)   # an empty subject: the first body line's bullet is not part of it
    assert [(c.type, c.title) for c in got.children] == [("idea", "x"), ("todo", "y")] and got.points == []
    assert tr.parse_many("", "1) Idea, gamma & co: a\n2) point", cfg=cfg).points == [tr.Point("point", 1)]
    for subject in ("Idea: how X works", "Lesson: why startups fail"):   # legacy g21: a page title that starts with a type word, over its link, is one clip
        got = tr.parse_many(subject, "https://example.com/n", cfg=cfg)
        assert [(c.type, c.title, c.url) for c in got.children] == [("clip", subject, "https://example.com/n")] and got.children[0].share_candidate and got.points == [], subject
    got = tr.parse_many("Idea Lab: a newsletter", "https://example.com/n", cfg=cfg)   # legacy g22: one capture with share_candidate, which route turns into a clip
    assert [(c.type, c.scope, c.share_candidate) for c in got.children] == [("idea", "Lab", True)] and got.points == []
    got = tr.parse_many("Some Page Title", "https://example.com/n\nhttps://example.com/amp/n", cfg=cfg)   # legacy: a page title over its links is one clip
    assert [(c.type, c.title, c.url) for c in got.children] == [("clip", "Some Page Title", "https://example.com/n")] and got.points == []
    got = tr.parse_many("Clip: thread", "https://x.com/u/status/1\nhttps://x.com/u/status/2", cfg=cfg)   # the first link is the clip's, the next a child
    assert [(c.title, c.url, c.error) for c in got.children] == [("thread", "https://x.com/u/status/1", None), ("https://x.com/u/status/2", "https://x.com/u/status/2", None)]
    got = tr.parse_many("Page Title", "https://example.com/n\n- my thought", cfg=cfg)   # a shared page with one remark keeps its title
    assert [(c.type, c.title) for c in got.children] == [("clip", "Page Title")] and got.points == [tr.Point("my thought", 1)]
    got = tr.parse_many("Idea, alpha: x", "Task, which is hard, is due\n- b", cfg=cfg)   # a type word that does not parse to a type is prose
    assert [c.type for c in got.children] == ["idea"] and [p.text for p in got.points] == ["Task, which is hard, is due", "b"]
    got = tr.parse_many("Idea, alpha: x", "Note: I'll be away next week\nIdea, beta: y", cfg=cfg)   # a body-line note with nothing under it is a remark
    assert [c.type for c in got.children] == ["idea", "idea"] and got.points == [tr.Point("Note: I'll be away next week", 1)]
    assert tr.parse("Notes", "", has_attachment=True, attachment_name="deck.pdf", type_aliases=ALIASES).type == "clip"   # legacy: a file under a one-word subject
    assert tr.parse("Notes, Startups: a list", "", type_aliases=ALIASES).error is None   # a one-line note is its title


def test_parse_many_urls_tags_and_paragraphs(cfg):
    got = tr.parse_many("Idea, #gtm: x", "https://x.com/u/status/1\nhttps://x.com/u/status/2", cfg=cfg)
    assert [(c.tags, c.inherited) for c in got.children[1:]] == [(["gtm"], True), (["gtm"], True)]
    got = tr.parse_many("Idea, alpha: x", "https://x.com/u/status/1\nhttps://x.com/u/status/1?utm_source=a", cfg=cfg)   # the same link once
    assert len(got.children) == 2
    got = tr.parse_many("Clip: deck", "- https://x.com/u/status/1", cfg=cfg)   # a bulleted link under a URL-less clip is its link
    assert [(c.title, c.url, c.error) for c in got.children] == [("deck", "https://x.com/u/status/1", None)]
    got = tr.parse_many("Clip, alpha: deck", "intro\nhttps://x.com/u/status/1", cfg=cfg)
    assert [(c.title, c.url, c.body) for c in got.children] == [("deck", "https://x.com/u/status/1", "https://x.com/u/status/1\nintro")] and got.points == [tr.Point("intro", 1)]   # a remark about a link is a point
    got = tr.parse_many("Todo, beta: x", "some prose\nhttps://x.com/u/status/1\nmore prose", cfg=cfg)
    assert [(p.text, p.child) for p in got.points] == [("some prose", 1), ("more prose", 2)] and got.children[1].body == "more prose"
    wrapped = "a long description that\nwraps over three lines\nof plain text\n\n- compare with the deck and\n  the earlier numbers"
    got = tr.parse_many("Idea, alpha: x", wrapped, cfg=cfg)
    assert [p.text for p in got.points] == ["a long description that wraps over three lines of plain text", "compare with the deck and the earlier numbers"]
    assert got.children[0].body == "a long description that\nwraps over three lines\nof plain text\n- compare with the deck and the earlier numbers"
    assert [p.text for p in tr.parse_many("Idea, alpha: x", "\u2022 one\r\n\u2022 two\r\n", cfg=cfg).points] == ["one", "two"]


def test_parse_many_caps_from_config(tmp_path):
    _, c = make_vault(tmp_path)
    c.write_text(c.read_text() + "\n[capture]\nmax_children = 2\nmax_points = 3\n")
    cfg2 = pc.load_config(c)
    body = "https://x.com/u/status/1\nhttps://x.com/u/status/2\n- a b\n- c d\n- e f\n- g h"
    got = tr.parse_many("Idea, alpha: x", body, cfg=cfg2)
    assert [c.type for c in got.children] == ["idea", "clip"]
    assert [(p.text, p.child) for p in got.points] == [("https://x.com/u/status/2 / a b / c d / e f / g h", 2)]   # lines under an overflowed capture stay with it
    got = tr.parse_many("Idea, alpha: x", "- a b\n- c d\n- e f\n- g h\nhttps://x.com/u/status/1\nhttps://x.com/u/status/2", cfg=cfg2)
    assert [(p.text, p.child) for p in got.points] == [("https://x.com/u/status/2", 2), ("a b", 1), ("c d", 1), ("e f (and 1 more line: g h)", 1)]   # overflow first, exempt from the cap
    got = tr.parse_many("Idea, beta: y", "- about y\nTodo, beta: z\nClip: w\n- about w\nmore about w", cfg=cfg2)
    assert [(p.text, p.child) for p in got.points] == [("Clip: w / about w / more about w", 2), ("about y", 1)] and got.children[1].body == ""
    got = tr.parse_many("Idea, alpha: x", "\n".join(f"https://x.com/u/status/{i}" for i in range(1, 30)), cfg=cfg2)   # the overflow list has its own cap
    assert len(got.children) == 2 and len(got.points) == 3 and got.points[2].text.startswith("https://x.com/u/status/4 (and 25 more lines: https://x.com/u/status/5 / ")


MANY_CORRECTIONS = [
    ("mc1", "signed in", [("resume", "signed in", None, None)]),
    ("mc1b", "Logged in!", [("resume", "signed in", None, None)]),
    ("mc2", "drop", [("drop", "drop", None, None)]),
    ("mc3", "drop 2", [("drop", "drop", None, 2)]),
    ("mc4", "beta", [("scope", "beta", None, None)]),
    ("mc5", "2 beta", [("scope", "beta", None, 2)]),
    ("mc6", "2 todo", [("type", "todo", None, 2)]),
    ("mc6b", "2 Idea, beta", [("type", "idea", "beta", 2)]),
    ("mc6c", "2 Idea, beta: retitled", [("line", "Idea, beta: retitled", None, 2)]),
    ("mc7", "Idea, alpha: one more", [("add", "Idea, alpha: one more", None, None)]),
    ("mc8", "compare it with last year", [("point", "compare it with last year", None, None)]),
    ("mc9", "thanks", [("none", "", None, None)]),
    ("mc10", "signed in\n2 drop", [("resume", "signed in", None, None), ("drop", "drop", None, 2)]),
    ("mc11", "1. compare with the deck", [("point", "1. compare with the deck", None, 1)]),
    ("mc12", "2 more ideas tomorrow", [("point", "2 more ideas tomorrow", None, 2)]),   # the worker treats it as a remark on item 1 when there is no item 2
    ("mc12b", "2 compare with the deck", [("point", "2 compare with the deck", None, 2)]),
    ("mc12c", "2. compare with the deck", [("point", "2. compare with the deck", None, 2)]),
    ("mc12d", "1 thing I disagree with: the TAM", [("point", "1 thing I disagree with: the TAM", None, 1)]),
    ("mc13", "beta\n> quoted\nthanks", [("scope", "beta", None, None)]),
    ("mc14", "Idea, beta:", [("error", "empty title", None, None)]),
    ("mc15", "", [("none", "", None, None)]),
    ("mc16", "2. drop", [("drop", "drop", None, 2)]),
    ("mc16b", "2) Idea, beta: retitled", [("line", "Idea, beta: retitled", None, 2)]),
    ("mc17", "drop 0", [("error", "there is no child 0", None, None)]),
    ("mc17b", "0 beta", [("error", "there is no child 0", None, None)]),
    ("mc17c", "2 drop 3", [("error", "two child numbers in '2 drop 3'", None, None)]),
    ("mc18", "2 Idea, beta:", [("error", "empty title", None, 2)]),
    ("mc19", "dup", [("scope", "dup", None, None)]),
    ("mc20", "Signed in, thanks", [("resume", "signed in", None, None)]),
    ("mc20b", "I have signed in now", [("resume", "signed in", None, None)]),
    ("mc21", "https://x.com/u/status/9", [("add", "https://x.com/u/status/9", None, None)]),
    ("mc21b", "2 https://x.com/u/status/9", [("line", "https://x.com/u/status/9", None, 2)]),
    ("mc22", "[[Beta]]", [("scope", "Beta", None, None)]),
    ("mc22b", "2 [[Project - Beta|Beta]]", [("scope", "Project - Beta", None, 2)]),
    ("mc23", "todo beta", [("type", "todo", "beta", None)]),
    ("mc24", "- 2 beta\n- drop 2", [("scope", "beta", None, 2), ("drop", "drop", None, 2)]),
    ("mc25", "beta\n> quoted\n2 drop", [("scope", "beta", None, None), ("drop", "drop", None, 2)]),
    ("mc26", "beta\nBest regards\nSam Example", [("scope", "beta", None, None)]),
    ("mc27", "Thanks! Put it in beta", [("point", "Thanks! Put it in beta", None, None)]),
    ("mc28", "Clip: deck", [("error", "clip without content", None, None)]),
    ("mc29", "note that the deck slipped", [("point", "note that the deck slipped", None, None)]),
    ("mc29b", "task is done", [("point", "task is done", None, None)]),
    ("mc29c", "Notes are in the doc", [("point", "Notes are in the doc", None, None)]),
    ("mc29d", "Idea looks good, compare with the deck", [("point", "Idea looks good, compare with the deck", None, None)]),
    ("mc29e", "2 note that it is late", [("point", "2 note that it is late", None, 2)]),
    ("mc29f", "Idea", [("type", "idea", None, None)]),
    ("mc30", "drop 2, 3", [("drop", "drop", None, 2), ("drop", "drop", None, 3)]),
    ("mc30b", "drop 2 and 3", [("drop", "drop", None, 2), ("drop", "drop", None, 3)]),
    ("mc31", "ok signed in", [("resume", "signed in", None, None)]),
    ("mc31b", "done, signed in", [("resume", "signed in", None, None)]),
    ("mc32", "ok", [("none", "", None, None)]),
    ("mc32b", "Sounds good!\n2 beta", [("scope", "beta", None, 2)]),
    ("mc32c", "\U0001F44D", [("none", "", None, None)]),
    ("mc33", "Thanks!\ndrop it", [("drop", "drop", None, None)]),
    ("mc33b", "Cheers\nsigned in", [("resume", "signed in", None, None)]),
    ("mc33c", "thanks\n\nbeta", [("scope", "beta", None, None)]),
    ("mc33d", "Thanks.\nPut it in beta", [("point", "Put it in beta", None, None)]),
    ("mc34", "beta\n\nThanks!\nAlex Smith\nCEO, Example Inc\n+1 555 123 4567", [("scope", "beta", None, None)]),
    ("mc35", "beta\n\n---------- Forwarded message ---------\nFrom: A <a@example.com>\nDate: Mon\n\nIdea, zeta: not mine", [("scope", "beta", None, None)]),
    ("mc36", "9" * 5000 + " beta", [("point", "9" * 5000 + " beta", None, None)]),
    ("mc36b", "drop " + "9" * 5000, [("point", "drop " + "9" * 5000, None, None)]),
    ("mc37", "thanks, beta", [("scope", "beta", None, None)]),
    ("mc37b", "Thanks, drop", [("drop", "drop", None, None)]),
    ("mc37c", "Thanks, Alex", [("none", "", None, None)]),
    ("mc38", "On second thought, beta\nOn Mon, Dec 1, 2026 at 9:00 AM Portfolio <q@example.com> wrote:\n> Could not file item 7", [("point", "On second thought, beta", None, None)]),
    ("mc39", "Thanks!\nBeta", [("scope", "Beta", None, None)]),
    ("mc39b", "Thanks!\n\nDrop", [("drop", "drop", None, None)]),
    ("mc39c", "Thanks!\nSigned In", [("resume", "signed in", None, None)]),
    ("mc39d", "Thanks!\nTodo Beta", [("type", "todo", "Beta", None)]),
    ("mc39e", "Thanks!\nAlex", [("none", "", None, None)]),
    ("mc40", "Note that the deck slipped. We should tell Alice.", [("point", "Note that the deck slipped. We should tell Alice", None, None)]),
    ("mc40b", "Task is done: check the email", [("point", "Task is done: check the email", None, None)]),
    ("mc40c", "2 Note that the deck slipped. Tell Alice.", [("point", "2 Note that the deck slipped. Tell Alice", None, 2)]),
    ("mc41", "2 drop 2, 3", [("error", "two child numbers in '2 drop 2, 3'", None, None)]),
    ("mc41b", "2 drop 2", [("drop", "drop", None, 2)]),
    ("mc42", "2 Clip, beta: Post by someone", [("line", "Clip, beta: Post by someone", None, 2)]),
    ("mc43", "2 old thing", [("scope", "old thing", None, 2)]),
    ("mc43b", "done", [("scope", "done", None, None)]),
    ("mc44", "0 more ideas tomorrow", [("point", "0 more ideas tomorrow", None, None)]),
]


@pytest.mark.parametrize("cid,text,expect", MANY_CORRECTIONS, ids=[c[0] for c in MANY_CORRECTIONS])
def test_parse_corrections(cfg, cid, text, expect):
    got = tr.parse_corrections(text, cfg)
    assert [(c.mode, c.value, c.scope, c.child) for c in got] == expect
    adds = [c for c in got if c.mode == "add"]
    assert all(c.capture["type"] in ("idea", "clip") and c.capture["error"] is None for c in adds)
    assert all(c.capture is None for c in got if c.mode != "add") and all(c.value.startswith(str(c.child)) for c in got if c.mode == "point" and c.child)


def test_note_type_routes_to_clippings_and_logs_like_a_clip(cfg):
    r = tr.route("Notes, beta: launch list", "the text", cfg)
    assert (r.type, r.target_page, r.target_dir, r.needs_browser, r.body_clip) == ("note", "Project - Beta", "Clippings", False, True)
    with pytest.raises(pc.PortfolioError, match="ingest line"):
        tr.format_capture_line("note", "N", None, 1, "triage")
    assert tr.format_capture_line("note", None, None, 1, "triage", held_reason="empty title").startswith("- capture | held | note |")
    assert tr.parse_correction("drop 2", ALIASES).mode == "scope"   # the M2 reader is unchanged: a number is asked about, never a drop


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
PARSE_KEYS = {"type", "scope", "tags", "title", "url", "body_clip", "error", "error_code", "share_candidate", "body", "inherited"}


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
    assert ok(run("--config", str(c), "parse", "--correction", "--body-file", "-", stdin="Idea\n> q")) == {"mode": "type", "value": "idea", "scope": None}   # the M2 shape stays
    assert ok(run("--config", str(c), "parse-corrections", "--body-file", "-", stdin="Idea\n> q")) == [{"mode": "type", "value": "idea", "scope": None, "child": None, "capture": None}]
    assert ok(run("--config", str(c), "parse-corrections", "--body-file", "-", stdin="")) == [{"mode": "none", "value": "", "scope": None, "child": None, "capture": None}]
    assert run("--config", str(c), "parse-corrections").returncode == 2
    body.write_text("Idea, alpha: clipper model\nhttps://x.com/u/status/1\n")
    out = ok(run("--config", str(c), "parse-many", "--subject", "Todo, beta: send the deck", "--body-file", str(body)))
    assert [ch["type"] for ch in out["children"]] == ["todo", "idea", "clip"] and out["children"][2]["inherited"] is True and out["points"] == [] and out["error"] is None
    out = ok(run("--config", str(c), "parse-many", "--subject", "Clip: deck", "--attachment", "deck.pdf"))
    assert out["children"][0]["error"] is None and out["children"][0]["title"] == "deck" and set(out) == {"children", "points", "error", "error_code"}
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

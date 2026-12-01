#!/usr/bin/env python3
"""Deterministic capture triage for the project portfolio: grammar, resolver, router and daily-line logger.

A capture is one mail (or message) whose first line names a type and, optionally, a scope and tags::

    Idea, alpha: cache the tables
    Todo, beta, #gtm: call the clerk.
    Clip: https://example.com/post

``parse`` turns the first line and body into ``{type, scope, tags, title, url, body_clip, error}`` with no I/O.
``resolve`` maps a scope word to an area, a program page or a project page of the configured vault, by basename
(with or without its prefix) and by ``aliases``; only ``type: project|program`` pages count. ``route`` combines the
two with the routing matrix (plan §4.2): what is filed, what is held and why, where the note goes, and whether the
clip needs the user's browser. ``log`` writes the capture's line into the day's daily note, creating the note from the
vault's template when the day has not started yet. ``parse --correction`` reads the first unquoted line of a reply.

Everything vault-specific comes from ``~/.mstack/project-portfolio/config.toml`` (``--config`` overrides); the
optional ``[triage]`` table adds type aliases and target directories. stdlib only, Python >= 3.11. JSON on stdout.

Exit codes: 0 done; 2 bad arguments or config; 4 the daily note could not be written (no heading block, no template); 9 unexpected failure.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import traceback
from dataclasses import asdict, dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # sibling modules, also under python -I / -P

from portfolio_core import (  # noqa: E402
    CAPTURE_TYPES, DEFAULT_CONFIG, Change, Config, PortfolioError, insert_daily_line, load_config, parse_link_target, read_exact,
    reject_control_chars, resolve_daily_note_path, write_changes,
)
from portfolio_report import collect_pages  # noqa: E402

DROP_WORD = "drop"
HELD_TODO = "todo needs a program or project"
URL_RX = re.compile(r"https?://[^\s<>\"']+", re.I)   # phones capitalise the scheme: Https://
TRACKING_KEYS_RX = re.compile(r"^(utm_[a-z0-9_]*|fbclid|gclid|mc_cid|mc_eid)$", re.I)
PREFIX_RX = re.compile(r"^\s*(?:fwd?|re)\s*:\s*", re.I)
HASHTAG_WORD_RX = re.compile(r"\bhashtag\s+(?=[A-Za-z])", re.I)
TAG_RX = re.compile(r"(?<![\w/#])#([A-Za-z][\w/-]*)")
INVISIBLE_RX = re.compile(r"[​-‍﻿]")
WIKILINK_RX = re.compile(r"^\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]$")     # a scope typed as a link: [[Beta]], [[Project - Beta|Beta]] or [[Beta#Overview]]
DROP_RX = re.compile(r"^drop(?:\s+(?:it|this))?[.!]*$", re.I)
REASON_LIMIT = 80

# held codes: what the worker branches on; the matching text is for the user
NO_TYPE, EMPTY_TITLE, EXTRA_WORD, CLIP_EMPTY = "no_type", "empty_title", "extra_word", "clip_without_content"
UNKNOWN_SCOPE, AMBIGUOUS_SCOPE, ARCHIVED, COMPLETED, PAGE_FAULT, TODO_TARGET = "unknown_scope", "ambiguous_scope", "archived_target", "completed_target", "page_fault", "todo_needs_target"
HELD_CODES = (NO_TYPE, EMPTY_TITLE, EXTRA_WORD, CLIP_EMPTY, UNKNOWN_SCOPE, AMBIGUOUS_SCOPE, ARCHIVED, COMPLETED, PAGE_FAULT, TODO_TARGET)
QUOTE_HEADER_RX = re.compile(r"^(On .{0,200}wrote:|-{2,}\s*Original Message\s*-{2,}|From:\s.+)$", re.I)
SIGNATURE_RX = re.compile(r"^(-- ?|Sent from my .+)$")
FIELD_FORBIDDEN_RX = re.compile(r"\||\[\[|\]\]")


# ---------------------------------------------------------------- grammar ----
@dataclass
class ParsedCapture:
    type: str | None = None
    scope: str | None = None
    tags: list[str] = field(default_factory=list)
    title: str = ""
    url: str | None = None
    body_clip: bool = False
    error: str | None = None
    error_code: str | None = None
    # the body was a URL and nothing else (a share sheet); the router may turn an unresolved scope into a clip
    share_candidate: bool = False


def clean_url(url: str) -> str:
    """Strip the punctuation mail wraps a link in and the tracking query keys; every other byte is kept as written."""
    url = url.rstrip(">,.;:!?'\"*]")
    while url.endswith(")") and url.count("(") < url.count(")"):   # a wrapping paren, not one that belongs to the path
        url = url[:-1].rstrip(">,.;:!?'\"*]")
    scheme, sep, rest = url.partition("://")
    host, slash, path = rest.partition("/")
    url = scheme.lower() + sep + host.lower() + slash + path   # phones capitalise the scheme; the path keeps its case
    head, qmark, query = url.partition("?")
    if not qmark:
        return url
    query, hash_, fragment = query.partition("#")
    parts = query.split("&")
    kept = [p for p in parts if not TRACKING_KEYS_RX.match(p.partition("=")[0])]
    if len(kept) == len(parts):
        return url
    rebuilt = head + ("?" + "&".join(kept) if kept else "")
    return rebuilt + (hash_ + fragment if hash_ else "")


def strip_signature(body: str) -> str:
    """Drop a mail signature block (``-- `` or ``Sent from my …``) and everything after it."""
    lines = body.split("\n")
    for i, ln in enumerate(lines):
        if SIGNATURE_RX.match(ln.strip()):
            return "\n".join(lines[:i])
    return body


ABBREVIATION_RX = re.compile(r"(?:^|\s)(?:[A-Za-z]|Dr|Mr|Mrs|Ms|Prof|St|Mt|vs|etc|eg|ie|e\.g|i\.e|approx|no|vol|fig|inc|ltd|co|corp)$", re.I)


def _url_mask(text: str) -> bytearray:
    """One byte per character: 1 inside a URL. Built once, so every later position test is O(1) on a URL-dense line."""
    mask = bytearray(len(text))
    for m in URL_RX.finditer(text):
        a, b = m.span()
        mask[a:b] = b"\x01" * (b - a)
    return mask


def find_separator(first: str) -> re.Match[str] | None:
    """The first ':' that is not inside a URL and not between two digits (10:30), or the first '.' that ends a word (never 5.30, node.js, a.x, an ellipsis, nor a common abbreviation such as Dr. or e.g.). Whichever comes first wins."""
    mask = _url_mask(first)
    for m in re.finditer(r"[:.]", first):
        i = m.start()
        if mask[i]:
            continue
        if first[i] == ":":
            if i > 0 and first[i - 1].isdigit() and first[i + 1:i + 2].isdigit():
                continue
            return m
        if i == 0 or not (first[i - 1].isalnum() or first[i - 1] in ")\"'"):   # "wait..." or " . ": not the end of a word
            continue
        # the longest abbreviation is six letters: a 12-character window keeps the scan linear on a pasted 100 KB line
        if (i + 1 == len(first) or first[i + 1].isspace()) and not ABBREVIATION_RX.search(first[max(0, i - 12):i]):
            return m
    return None


def normalise(first_line: str, body: str) -> tuple[str, str, list[str]]:
    """Plan §4.1: straight quotes, forward and reply prefixes gone, dictated hashtags, unwrapped links, clean URLs in order; signatures dropped from the body."""
    def straight(s: str) -> str:
        s = INVISIBLE_RX.sub("", s)
        return s.replace("‘", "'").replace("’", "'").replace("“", '"').replace("”", '"')
    first = re.sub(r"\s+", " ", straight(first_line or "")).strip()   # doubled, tab and non-breaking spaces from dictation and phones
    while True:
        stripped = PREFIX_RX.sub("", first, count=1)
        if stripped == first:
            break
        first = stripped.strip()
    first = re.sub(r"<(https?://[^>\s]+)>", r"\1", first)
    first = HASHTAG_WORD_RX.sub("#", first)
    first = first.strip() if URL_RX.fullmatch(first.strip()) else first.rstrip(" .").strip()
    text = strip_signature(straight((body or "").replace("\r\n", "\n")))
    text = re.sub(r"<(https?://[^>\s]+)>", r"\1", text)
    text = HASHTAG_WORD_RX.sub("#", text)
    urls: list[str] = []
    for m in URL_RX.finditer(first + "\n" + text):
        u = clean_url(m.group(0))
        if u and u not in urls:
            urls.append(u)
    return first, text, urls


def _blank(line: str) -> bool:
    """Empty once invisible characters and a bare forward or reply prefix are gone: "Fwd: " and a zero-width space are no first line."""
    return not PREFIX_RX.sub("", INVISIBLE_RX.sub("", line)).strip()


def _select_first_line(subject: str, body: str) -> tuple[str, str]:
    """The subject, or the first non-blank body line (then removed from the body) when the subject is blank."""
    if not _blank(subject):
        return subject, body
    lines = body.split("\n")
    for i, ln in enumerate(lines):
        if not _blank(ln) and not SIGNATURE_RX.match(ln.strip()):
            return ln.strip(), "\n".join(lines[i + 1:])
    return "", body


def _match_type(head: str, type_aliases: dict[str, list[str]]) -> tuple[str | None, str]:
    """The capture type whose alias starts ``head`` as a whole word (longest alias wins) and the text after it."""
    low = head.lower()   # lower(), not casefold(): the slice below must keep the alias length ("ß" would casefold to two characters)
    best: tuple[int, str] | None = None
    for ctype, words in type_aliases.items():
        for w in words:
            if low.startswith(w) and (len(low) == len(w) or low[len(w)] in " \t,:."):
                if best is None or len(w) > best[0]:
                    best = (len(w), ctype)
    if best is None:
        return None, head
    return best[1], head[best[0]:]


def _pull_tags(text: str) -> tuple[str, list[str]]:
    """Hashtags out of ``text`` (never from inside a URL), de-duplicated in order; the text without them."""
    mask = _url_mask(text)
    tags: list[str] = []
    out: list[str] = []
    at = 0
    for m in TAG_RX.finditer(text):
        if mask[m.start()]:
            continue
        out.append(text[at:m.start()])
        at = m.end()
        if m.group(1) not in tags:
            tags.append(m.group(1))
    out.append(text[at:])
    return re.sub(r"\s+", " ", "".join(out)).strip(), tags


def _split_head(remainder: str) -> tuple[str | None, list[str], str | None]:
    """Scope word and tags from the text between the type and the separator. One scope at most."""
    scope: str | None = None
    tags: list[str] = []
    rest = remainder.strip().lstrip(",").strip()
    for word in (w.strip() for w in rest.split(",")):
        plain, found = _pull_tags(word)
        for t in found:
            if t not in tags:
                tags.append(t)
        link = WIKILINK_RX.match(plain)
        if link:
            plain = link.group(1).strip()
        if not plain:
            continue
        if scope is not None:
            return scope, tags, f"unexpected word '{plain}' before the separator"
        scope = plain
    return scope, tags, None


def _clip(title: str, url: str | None, *, scope: str | None = None, tags: list[str] | None = None, share: bool = False) -> ParsedCapture:
    return ParsedCapture(type="clip", scope=scope, tags=tags or [], title=title, url=url, share_candidate=share)


def parse(first_line: str, body: str, *, has_attachment: bool = False, attachment_name: str | None = None,
          type_aliases: dict[str, list[str]]) -> ParsedCapture:
    """Plan §4.1. The subject is the first line, or the first non-empty body line when the subject is empty."""
    subject_in, body_in = _select_first_line(first_line or "", body or "")
    first, text, urls = normalise(subject_in, body_in)
    body_text = URL_RX.sub("", text).strip()
    body_is_only_url = bool(URL_RX.search(text)) and not body_text
    if URL_RX.fullmatch(first):   # a bare URL as the whole first line, checked before any separator
        url = clean_url(first)
        return _clip(url, url)
    if has_attachment and attachment_name and first.casefold() == attachment_name.casefold():   # the mail app put the file name in the subject
        return _clip(first, urls[0] if urls else None)
    sep = find_separator(first)
    head, title = (first[:sep.start()], first[sep.end():].strip()) if sep else (first, "")
    ctype, remainder = _match_type(head.strip(), type_aliases)
    if ctype is None and sep and first[sep.start()] == ".":   # the '.' was a sentence end, not a separator: the whole line is the head
        ctype, remainder = _match_type(first.strip(), type_aliases)
        if ctype is not None:
            title = ""
    if ctype is None:
        if body_is_only_url:
            return _clip(first or urls[0], urls[0], share=True)
        if has_attachment:
            title = first or (attachment_name or "")
            return _clip(title, urls[0] if urls else None) if title else ParsedCapture(type="clip", error="empty title", error_code=EMPTY_TITLE)
        return ParsedCapture(error="no capture type", error_code=NO_TYPE)
    bare_head = not remainder.lstrip().startswith(",")   # "Idea Lab:" reads as a page title; "Idea, lab:" is grammar
    if sep is None and bare_head:   # no separator, no comma: whatever follows the type word is the title (plan g24)
        title, tags = _pull_tags(remainder.strip())
        scope = None
    else:   # "Idea, alpha" with no title is still grammar: the comma is the scope marker, never a title
        scope, tags, err = _split_head(remainder)
        if err:
            return ParsedCapture(error=err, error_code=EXTRA_WORD)
        title, more = _pull_tags(title)
        tags = tags + [t for t in more if t not in tags]
    if ctype != "clip" and body_is_only_url and scope is None:   # share sheet: the page title happened to start with a type word (g21)
        return _clip(first, urls[0], share=True)
    url = urls[0] if urls else None
    if ctype == "clip":
        if title and URL_RX.fullmatch(title):
            title = clean_url(title)
        if not title and url:
            title = url
        if not url and not body_text and not has_attachment:
            return ParsedCapture(type="clip", scope=scope, tags=tags, title=title, error="clip without content", error_code=CLIP_EMPTY)
        if not title and has_attachment and attachment_name:
            title = attachment_name
        if not title:   # "Clip:" over pasted text: a clipping needs a name
            return ParsedCapture(type="clip", scope=scope, tags=tags, error="empty title", error_code=EMPTY_TITLE)
        return ParsedCapture(type="clip", scope=scope, tags=tags, title=title, url=url, body_clip=url is None and not has_attachment and bool(body_text),
                             share_candidate=body_is_only_url and scope is not None and bare_head)
    if not title:
        return ParsedCapture(type=ctype, scope=scope, tags=tags, error="empty title", error_code=EMPTY_TITLE)
    return ParsedCapture(type=ctype, scope=scope, tags=tags, title=title, url=url, share_candidate=body_is_only_url and scope is not None and bare_head)


# ------------------------------------------------------------ corrections ----
def strip_reply(body: str) -> str:
    """The first unquoted block of a reply: everything above the quote header, the ``>`` lines and the signature."""
    lines = (body or "").replace("\r\n", "\n").split("\n")
    kept: list[str] = []
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith(">") or QUOTE_HEADER_RX.match(s) or SIGNATURE_RX.match(s):
            break
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if s.startswith("On ") and nxt and not QUOTE_HEADER_RX.match(nxt) and QUOTE_HEADER_RX.match(f"{s} {nxt}"):   # a wrapped "On ... wrote:"
            break
        kept.append(ln)
    return "\n".join(kept).strip()


@dataclass
class Correction:
    mode: str                  # 'none' | 'drop' | 'type' | 'scope' | 'line' | 'error'
    value: str
    scope: str | None = None   # with mode 'type': "Idea, beta" names the type and the scope at once


def parse_correction(text: str, type_aliases: dict[str, list[str]]) -> Correction:
    """Plan §4.3: a reply's first unquoted line is ``drop``, a type word (with an optional scope), a full grammar line, or a scope word."""
    first = next((ln.strip() for ln in strip_reply(text).split("\n") if ln.strip()), "")
    first, _, _ = normalise(first, "")
    if not first:
        return Correction("none", "")
    if DROP_RX.match(first):   # exactly "drop", "drop it" or "drop this": a longer sentence is read as a scope and asked about, never dropped
        return Correction("drop", DROP_WORD)
    ctype, remainder = _match_type(first, type_aliases)
    if ctype is not None:
        if find_separator(first):
            p = parse(first, "", has_attachment=True, type_aliases=type_aliases)   # the content is the original capture's; only the line is checked here
            return Correction("line", first) if p.error is None else Correction("error", p.error)
        scope, _tags, err = _split_head(remainder)   # the one head grammar: "Idea, beta", "todo beta", "Idea, #t"
        return Correction("error", err) if err else Correction("type", ctype, scope=scope)
    return Correction("scope", first)


# --------------------------------------------------------------- resolver ----
@dataclass
class Resolution:
    kind: str = "none"            # 'area' | 'program' | 'project' | 'none'
    page: str | None = None       # basename of the page
    area: str | None = None
    status: str | None = None
    error: str | None = None
    error_code: str | None = None


def _quote(scope: str) -> str:
    """A scope word as it appears in a held reason: one line, no wikilink brackets, cut to REASON_LIMIT characters."""
    s = _unlink(" ".join(scope.split())).replace("|", "/")
    return s if len(s) <= REASON_LIMIT else s[:REASON_LIMIT - 1] + "…"


def _unlink(s: str) -> str:
    """Quoted capture text is rendered inert: no run of two brackets ("[[[evil]]]" would keep a live wikilink), no image or link
    syntax ("![x](url)" would load a remote image when the daily note is opened), no HTML tags."""
    s = re.sub(r"\[{2,}", "[", s)
    s = re.sub(r"\]{2,}", "]", s)
    s = s.replace("](", "] (").replace("![", "! [")
    return s.replace("<", "‹").replace(">", "›")


def _norm(s: str) -> str:
    return " ".join(s.casefold().split())


def resolve(scope: str | None, cfg: Config) -> Resolution:
    """Plan §4.2. Areas win over pages; a page matches by basename, basename without its prefix, or any alias (case-insensitive)."""
    if scope is None or not scope.strip():
        return Resolution()
    key = _norm(scope)
    if key in (_norm(a) for a in cfg.areas):
        return Resolution(kind="area", area=next(a for a in cfg.areas if _norm(a) == key))
    pages, findings = collect_pages(cfg)
    hits = []
    for page in pages:
        names = {_norm(page.basename)}
        for prefix in (cfg.project_prefix, cfg.program_prefix):
            if _norm(page.basename).startswith(_norm(prefix)):
                names.add(_norm(page.basename)[len(_norm(prefix)):].strip())
        try:
            names.update(_norm(a) for a in page.get_list("aliases"))
        except PortfolioError:
            pass   # a malformed aliases key is lint's business; the page still matches by name
        if key in names:
            hits.append(page)
    if not hits:
        for f in findings:   # a page that could not be read is not "unknown": the user named it, the file is the problem
            stem = _norm(f.page)
            bare = {stem} | {stem[len(_norm(p)):].strip() for p in (cfg.project_prefix, cfg.program_prefix) if stem.startswith(_norm(p))}
            if key in bare:
                return Resolution(error=f"{f.check} on '{f.page}': {f.message}", error_code=PAGE_FAULT)
        return Resolution(error=f"unknown scope '{_quote(scope)}'", error_code=UNKNOWN_SCOPE)
    if len(hits) > 1:
        return Resolution(error=f"ambiguous scope '{_quote(scope)}': " + ", ".join(sorted(p.basename for p in hits)), error_code=AMBIGUOUS_SCOPE)
    page = hits[0]
    for f in findings:
        if f.page == page.basename:
            return Resolution(error=f"{f.check} on '{page.basename}': {f.message}", error_code=PAGE_FAULT)
    try:
        ptype = page.get("type")
        status = page.get("status") if ptype == "project" else None
        area = page.get("area")
        if not area and ptype == "project":
            program = page.get("program")
            if program:
                parent = next((p for p in pages if p.basename == parse_link_target(program)), None)
                area = parent.get("area") if parent else None
    except PortfolioError as e:
        return Resolution(error=f"unreadable page '{page.basename}': {e}", error_code=PAGE_FAULT)
    if status == "archived" or page.path.resolve().is_relative_to(cfg.archived.resolve()):
        return Resolution(error=f"archived target '{page.basename}'", error_code=ARCHIVED)
    if status == "completed":
        return Resolution(error=f"completed target '{page.basename}'", error_code=COMPLETED)
    return Resolution(kind=ptype or "project", page=page.basename, area=area, status=status)


# ----------------------------------------------------------------- router ----
TARGET_DIRS = {"todo": "tasks_dir", "idea": "ideas_dir", "lesson": "lessons_dir", "bizidea": "biz_ideas_dir"}


def target_dir_for(cfg: Config, capture_type: str | None) -> str | None:
    """Where a filed note of this type goes; clips have none (``notes:clip`` decides)."""
    key = TARGET_DIRS.get(capture_type or "")
    return getattr(cfg.triage, key) if key else None


@dataclass
class Route:
    type: str | None
    scope: str | None
    tags: list[str]
    title: str
    url: str | None
    body_clip: bool
    kind: str
    area: str | None
    status: str | None
    held_reason: str | None
    held_code: str | None          # one of HELD_CODES when held_reason is set
    target_page: str | None
    target_dir: str | None
    needs_browser: bool
    icebox: bool
    has_attachment: bool           # the worker attaches the file whatever the type


def route(subject: str, body: str, cfg: Config, *, has_attachment: bool = False, attachment_name: str | None = None) -> Route:
    """Parse, resolve, then the matrix of plan §4.2: what is filed where, or why it is held."""
    p = parse(subject, body, has_attachment=has_attachment, attachment_name=attachment_name, type_aliases=cfg.triage.type_aliases)
    r = resolve(p.scope, cfg) if p.error is None else Resolution()
    if p.share_candidate and r.error_code == UNKNOWN_SCOPE:   # share sheet whose page title starts with "<Type> <word>:" (g22)
        first, _, urls = normalise(*_select_first_line(subject or "", body or ""))
        p, r = _clip(first, urls[0]), Resolution()
    held, code = (p.error, p.error_code) if p.error else (r.error, r.error_code)
    if held is None and p.type == "todo" and r.kind in ("none", "area"):
        held, code = HELD_TODO, TODO_TARGET
    filed = held is None
    return Route(
        type=p.type, scope=p.scope, tags=p.tags, title=p.title, url=p.url, body_clip=p.body_clip,
        kind=r.kind, area=r.area, status=r.status, held_reason=held, held_code=code,
        target_page=r.page if filed and r.kind in ("program", "project") else None,
        target_dir=target_dir_for(cfg, p.type) if filed else None,
        needs_browser=filed and p.type == "clip" and p.url is not None,   # every web page goes through the user's browser (plan §2)
        icebox=filed and r.status == "icebox",
        has_attachment=has_attachment,
    )


# ------------------------------------------------------------------ logger ----
def _check_field(name: str, value: str) -> str:
    reject_control_chars(name, value)
    if FIELD_FORBIDDEN_RX.search(value):
        raise PortfolioError(2, f"{name} may not contain '|', '[[' or ']]': {value!r}")
    return value.strip()


def safe_reason(reason: str) -> str:
    """A held reason is free text quoting the capture, so it is made safe for the table cell rather than rejected: control characters become spaces, wikilink brackets lose their pairing, '|' is escaped."""
    s = "".join(" " if (ord(c) < 32 or c == "\x7f") else c for c in reason)
    s = _unlink(" ".join(s.split())).replace("\\", "\\\\").replace("|", "\\|")
    return s or "held"


def format_capture_line(kind: str | None, note: str | None, target: str | None, item_id: int, by: str, held_reason: str | None = None) -> str:
    """Plan §5.4: ``- capture | [[note]] | <type> → [[target]] | item <id> | <by>``, or ``- capture | held | <type or ?> | <reason> | item <id> | <by>``."""
    if not isinstance(item_id, int) or item_id < 1:
        raise PortfolioError(2, f"item id must be a positive integer, got {item_id!r}")
    if kind is not None and kind not in CAPTURE_TYPES:
        raise PortfolioError(2, f"kind must be one of {', '.join(CAPTURE_TYPES)}, got {kind!r}")
    by = _check_field("by", by)
    if not by:
        raise PortfolioError(2, "by may not be empty")
    if held_reason is not None:
        return f"- capture | held | {kind or '?'} | {safe_reason(held_reason)} | item {item_id} | {by}"
    if kind is None or not note:
        raise PortfolioError(2, "a filed capture needs a kind and a note")
    if kind == "clip":
        raise PortfolioError(2, "clips are logged by their ingest line; log takes clip only with --held")
    note = _check_field("note", note)
    if not note:
        raise PortfolioError(2, "note may not be blank")
    target = _check_field("target", target) if target else None
    tgt = f"[[{target}]]" if target else "unassigned"
    return f"- capture | [[{note}]] | {kind} → {tgt} | item {item_id} | {by}"


def log(cfg: Config, kind: str | None, note: str | None, target: str | None, item_id: int, by: str, *, today: str,
        held_reason: str | None = None) -> str:
    """Write the capture line under the daily note's configured heading; create the note from the template when missing.

    Idempotent on the exact line within the day: the same line twice is written once. A different line for the same item
    (held, then filed; an amend) is appended. One atomic write, so a failure leaves no half-made note.
    """
    path = resolve_daily_note_path(cfg, today)
    line = format_capture_line(kind, note, target, item_id, by, held_reason)
    if path.exists():
        before = read_exact(path)
        if any(ln.rstrip("\r") == line for ln in before.split("\n")):
            return line
    else:
        template = cfg.vault / cfg.triage.daily_template
        if not template.is_file():   # never a made-up note: a skeleton would silently replace the day's sections
            raise PortfolioError(4, f"daily note {path.name} does not exist and the template is missing: {template} (triage.daily_template)")
        before = read_exact(template).lstrip("\ufeff").replace("{{date}}", today)
        if cfg.daily_notes_heading not in (ln.rstrip("\r") for ln in before.split("\n")):
            before = before.rstrip("\n") + f"\n\n{cfg.daily_notes_heading}\n"
    after = insert_daily_line(before, cfg.daily_notes_heading, line)
    write_changes([Change(path, before if path.exists() else "", after)])
    return line


# -------------------------------------------------------------------- cli ----
def _clean_surrogates(s: str) -> str:
    """A lone surrogate (half a code point, from a JSON escape or an undecodable argv byte) cannot be written as UTF-8: U+FFFD."""
    return s.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _read_body(args: argparse.Namespace) -> str:
    if args.body_file is None:
        return ""
    if args.body_file == "-":
        return sys.stdin.buffer.read().decode("utf-8", errors="replace")   # the same tolerance as the file path
    try:
        return Path(args.body_file).read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        raise PortfolioError(2, f"cannot read --body-file: {e}")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="triage.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help=f"config file (default {DEFAULT_CONFIG})")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("parse", "route"):
        sp = sub.add_parser(name)
        sp.add_argument("--subject", default="")
        sp.add_argument("--body-file", help="file with the body; '-' for stdin")
        sp.add_argument("--attachment", nargs="?", const="", default=None, metavar="NAME", help="an attachment is present (optionally its file name)")
        if name == "parse":
            sp.add_argument("--correction", action="store_true", help="read the body as a reply and print {mode, value, scope}")
    sp = sub.add_parser("resolve")
    sp.add_argument("scope")
    sp = sub.add_parser("log")
    sp.add_argument("--kind")
    sp.add_argument("--note")
    sp.add_argument("--target")
    sp.add_argument("--item", type=int, required=True)
    sp.add_argument("--by", default="triage")
    sp.add_argument("--held", help="held reason: writes the held shape instead")
    sp.add_argument("--today", help="YYYY-MM-DD (default: the local date)")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    for k, v in vars(args).items():   # every string argument: a lone surrogate must never reach a UTF-8 write
        if isinstance(v, str):
            setattr(args, k, _clean_surrogates(v))
    try:
        cfg = load_config(args.config)
        if args.cmd == "parse":
            if args.correction and args.body_file is None:
                raise PortfolioError(2, "--correction needs --body-file (the reply text)")
            body = _read_body(args)
            if args.correction:
                out = asdict(parse_correction(body, cfg.triage.type_aliases))
            else:
                out = asdict(parse(args.subject, body, has_attachment=args.attachment is not None, attachment_name=args.attachment or None, type_aliases=cfg.triage.type_aliases))
        elif args.cmd == "route":
            out = asdict(route(args.subject, _read_body(args), cfg, has_attachment=args.attachment is not None, attachment_name=args.attachment or None))
        elif args.cmd == "resolve":
            out = asdict(resolve(args.scope, cfg))
        else:
            today = args.today or dt.date.today().isoformat()
            try:
                dt.date.fromisoformat(today)
            except ValueError:
                raise PortfolioError(2, f"--today must be a real YYYY-MM-DD date, got {today!r}")
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", today):
                raise PortfolioError(2, f"--today must be YYYY-MM-DD, got {today!r}")
            out = {"line": log(cfg, args.kind, args.note, args.target, args.item, args.by, today=today, held_reason=args.held), "date": today}
        json.dump(out, sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
        return 0
    except PortfolioError as e:
        print(f"triage: {e}", file=sys.stderr)
        return e.code
    except Exception:   # noqa: BLE001
        traceback.print_exc()
        return 9


if __name__ == "__main__":
    sys.exit(main())

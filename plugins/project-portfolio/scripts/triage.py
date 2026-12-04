#!/usr/bin/env python3
"""Deterministic capture triage for the project portfolio: grammar, resolver, router and daily-line logger.

A capture is one mail (or message) whose first line names a type and, optionally, a scope and tags::

    Idea, alpha: cache the tables
    Todo, beta, #gtm: call the clerk.
    Clip: https://example.com/post

``parse`` turns the first line and body into ``{type, scope, tags, title, url, body_clip, body, error}`` with no I/O; ``parse_many``
reads a whole mail as one capture per grammar line (subject first, then body lines) plus the bullet points between them.
``resolve`` maps a scope word to an area, a program page or a project page of the configured vault, by basename
(with or without its prefix) and by ``aliases``; only ``type: project|program`` pages count. ``route`` combines the
two with the routing matrix (plan §4.2): what is filed, what is held and why, where the note goes, and whether the
clip needs the user's browser. ``log`` writes the capture's line into the day's daily note, creating the note from the
vault's template when the day has not started yet. ``parse --correction`` reads the first unquoted line of a reply (M2); ``parse-corrections`` reads every line as a list (``parse_corrections``).

Everything vault-specific comes from ``~/.mstack/project-portfolio/config.toml`` (``--config`` overrides); the
optional ``[triage]`` table adds type aliases and target directories. stdlib only, Python >= 3.11. JSON on stdout.

``interpret-pack`` and ``check-plan`` are the capture interpreter's pack and plan validator (``interpret.py``).

Exit codes: 0 done; 2 bad arguments or config; 4 the daily note could not be written (no heading block, no template); 8 check-plan
refused the plan (the reasons on stderr and as ``{"refused": [...]}`` on stdout); 9 unexpected failure.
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
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))   # sibling modules, also under python -I / -P

from portfolio_core import (  # noqa: E402
    CAPTURE_TYPES, DEFAULT_CONFIG, Change, Config, PortfolioError, ensure_daily_note, insert_daily_line, load_config, parse_link_target,
    reject_control_chars, write_changes,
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
# parse_many (plan M3.5 §4.1): bullets, forwarded-mail markers, sign-offs, child addresses in replies
BULLET_RX = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+")
DROP_N_RX = re.compile(r"^drop(?:\s+(?:it|this))?(?:\s+(\d{1,4}(?:\s*(?:,|and|&)\s*\d{1,4})*))?[.!]*$", re.I)   # "drop", "drop it", "drop 2", "drop 2, 3", "drop 2 and 3"
ACK_RX = re.compile(r"^(?:ok(?:ay)?|sounds good|great|perfect|got it|noted|will do|yes|\U0001F44D|\u2705)[\s,.!]*$", re.I)   # an acknowledgement is no correction
IMAGE_LINE_RX = re.compile(r"^\[image:[^\]]*\]$", re.I)   # Gmail's text rendering of an inline image
FORWARD_RX = re.compile(r"^(-{3,}\s?(Original|Forwarded) [Mm]essage|Begin forwarded message:)", re.I)
EMAIL_RX = re.compile(r"(?<![\w.+-])[\w.+-]++@[\w-]++\.[\w.-]++")   # possessive: linear on a 100 KB "From:" line
HEADER_LINE_RX = re.compile(r"^(Sent|Date|To|Subject|Cc):\s", re.I)
OUTLOOK_SEP_RX = re.compile(r"^_{20,}$")
QUOTE_ON_RX = re.compile(r"^On .{0,200}wrote:$", re.I)
# a sign-off is the whole line: the word, punctuation, at most one short name after a comma ("thanks, -ab"); "Best idea is…" is content
SIGNOFF_RX = re.compile(r"^(?:thanks|thank you|thx|thnx|cheers|(?:kind |best |warm )?regards|best(?: wishes)?)(?:[,.!]+\s*-?\s?\w{1,20}|[,.!]*)$|^-\w{1,3}$", re.I)
NAME_LINE_RX = re.compile(r"^-?[A-Z][A-Za-z'.-]*(?: [A-Z][A-Za-z'.-]*)?$|^-[a-z][a-z'.-]{0,19}$")   # "Alex", "Alex Smith", "-Alex", "-alex": one or two Title Case words, or one word stuck to a dash, never a bullet ("- Ravi"), so "drop it", "beta", "Put it in beta", "Call Ravi Tomorrow" stay
SIG_TRAIL_RX = re.compile(r"^(?:[+(]?\d[\d ()./-]{6,}|\[image:[^\]]*\]|[A-Z][\w.&'-]*(?: [A-Z&][\w.&'-]*)*,\s*[A-Z].*)$")   # a phone, an inline image, "CEO, Example Inc" under a sign-off
RESUME_RX = re.compile(r"^(?:(?:ok(?:ay)?|done|yes|all set)[,.!]?\s+)?(?:i'?m\s+|i\s+(?:have\s+|am\s+)?)?(?:signed|logged)\s+(?:back\s+)?in\b(?:[\s,.!]+(?:now|thanks|thank you))?[\s,.!]*$", re.I)
NUMBERED_RX = re.compile(r"^(\d{1,4})([.)]?)\s+(\S.*)$")   # a longer number is text, not a child address
POINT_JOIN_LIMIT = 2000
BODY_TYPES = ("clip", "note", "lesson")   # types whose note carries the mail's own prose (a clip only when it has no link)

# held codes: what the worker branches on; the matching text is for the user
NO_TYPE, EMPTY_TITLE, EXTRA_WORD, CLIP_EMPTY = "no_type", "empty_title", "extra_word", "clip_without_content"
UNKNOWN_SCOPE, AMBIGUOUS_SCOPE, ARCHIVED, COMPLETED, PAGE_FAULT, TODO_TARGET = "unknown_scope", "ambiguous_scope", "archived_target", "completed_target", "page_fault", "todo_needs_target"
HELD_CODES = (NO_TYPE, EMPTY_TITLE, EXTRA_WORD, CLIP_EMPTY, UNKNOWN_SCOPE, AMBIGUOUS_SCOPE, ARCHIVED, COMPLETED, PAGE_FAULT, TODO_TARGET)
QUOTE_HEADER_RX = re.compile(r"^(On .{0,200}wrote:|-{2,}\s*Original Message\s*-{2,}|From:\s.+|_{20,})$", re.I)   # the last is Outlook's reply separator, 32 underscores above its From: block; a short rule the user typed is text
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
    body: str = ""              # the normalised body text this capture carries (prose, forwarded mail), URLs included
    inherited: bool = False     # parse_many: scope and tags copied from the subject; the model may replace them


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


def _straight(s: str) -> str:
    s = INVISIBLE_RX.sub("", s)
    return s.replace("\u2018", "'").replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')


def clean_body(body: str | None, *, signature: bool = True) -> str:
    """The body as the grammar reads it: straight quotes, no signature (``parse``; ``_body_lines`` handles signatures itself, so a
    forward below one survives), no Gmail ``[image: …]`` lines, unwrapped links, dictated hashtags; line structure kept."""
    text = _straight((body or "").replace("\r\n", "\n"))
    if signature:
        text = strip_signature(text)
    text = "\n".join(ln for ln in text.split("\n") if not IMAGE_LINE_RX.match(ln.strip()))
    text = re.sub(r"<(https?://[^>\s]+)>", r"\1", text)
    return HASHTAG_WORD_RX.sub("#", text)


def normalise(first_line: str, body: str, *, signature: bool = True) -> tuple[str, str, list[str]]:
    """Plan §4.1: straight quotes, forward and reply prefixes gone, dictated hashtags, unwrapped links, clean URLs in order; signatures dropped from the body."""
    first = re.sub(r"\s+", " ", _straight(first_line or "")).strip()   # doubled, tab and non-breaking spaces from dictation and phones
    while True:
        stripped = PREFIX_RX.sub("", first, count=1)
        if stripped == first:
            break
        first = stripped.strip()
    first = re.sub(r"<(https?://[^>\s]+)>", r"\1", first)
    first = HASHTAG_WORD_RX.sub("#", first)
    first = first.strip() if URL_RX.fullmatch(first.strip()) else first.rstrip(" .").strip()
    text = clean_body(body, signature=signature)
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


def _clip(title: str, url: str | None, *, scope: str | None = None, tags: list[str] | None = None, share: bool = False, body: str = "") -> ParsedCapture:
    return ParsedCapture(type="clip", scope=scope, tags=tags or [], title=title, url=url, share_candidate=share, body=body)


def parse(first_line: str, body: str, *, has_attachment: bool = False, attachment_name: str | None = None,
          type_aliases: dict[str, list[str]], signature: bool = True, share: bool = True) -> ParsedCapture:
    """Plan §4.1. The subject is the first line, or the first non-empty body line when the subject is empty. ``parse_many`` passes
    ``signature=False`` (it has handled the sender's signature itself, so a forwarded thread is not cut at its own) and
    ``share=False`` (a share sheet is decided before the children are parsed)."""
    subject_in, body_in = _select_first_line(first_line or "", body or "")
    first, text, urls = normalise(subject_in, body_in, signature=signature)
    body_text = URL_RX.sub("", text).strip()
    body_is_only_url = share and bool(URL_RX.search(text)) and not body_text
    text = text.strip()
    if URL_RX.fullmatch(first):   # a bare URL as the whole first line, checked before any separator
        url = clean_url(first)
        return _clip(url, url, body=text)
    if has_attachment and attachment_name and first.casefold() == attachment_name.casefold():   # the mail app put the file name in the subject
        return _clip(first, urls[0] if urls else None, body=text)
    sep = find_separator(first)
    head, title = (first[:sep.start()], first[sep.end():].strip()) if sep else (first, "")
    ctype, remainder = _match_type(head.strip(), type_aliases)
    if ctype is None and sep and first[sep.start()] == ".":   # the '.' was a sentence end, not a separator: the whole line is the head
        ctype, remainder = _match_type(first.strip(), type_aliases)
        if ctype is not None:
            title = ""
    if ctype is None:
        if body_is_only_url:
            return _clip(first or urls[0], urls[0], share=True, body=text)
        if has_attachment:
            title = first or (attachment_name or "")
            return _clip(title, urls[0] if urls else None, body=text) if title else ParsedCapture(type="clip", error="empty title", error_code=EMPTY_TITLE)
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
        return _clip(first, urls[0], share=True, body=text)
    url = urls[0] if urls else None
    if ctype == "note":   # a clipping made of the mail's own text; the title alone is enough text for a one-line note
        if not title and has_attachment:
            return _clip(first or (attachment_name or ""), url, scope=scope, tags=tags, body=text)
        if not title:
            return ParsedCapture(type="note", scope=scope, tags=tags, error="empty title", error_code=EMPTY_TITLE)
        return ParsedCapture(type="note", scope=scope, tags=tags, title=title, url=url, body_clip=bool(body_text), body=text)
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
                             share_candidate=body_is_only_url and scope is not None and bare_head, body=text)
    if not title:
        return ParsedCapture(type=ctype, scope=scope, tags=tags, error="empty title", error_code=EMPTY_TITLE)
    return ParsedCapture(type=ctype, scope=scope, tags=tags, title=title, url=url, share_candidate=body_is_only_url and scope is not None and bare_head, body=text)


# ------------------------------------------------------------- parse_many ----
@dataclass
class Point:
    text: str
    child: int          # 1-based index into Parsed.children


@dataclass
class Parsed:
    children: list[ParsedCapture] = field(default_factory=list)
    points: list[Point] = field(default_factory=list)
    error: str | None = None
    error_code: str | None = None


def _grammar_line(core: str, type_aliases: dict[str, list[str]]) -> ParsedCapture | None:
    """A body line is a capture when it is a URL alone, or a type word starts it and is followed by ',' or ':' and the line
    parses to a type (plan M3.5 §4.1; a typed error such as "clip without content" is still a capture, a line that parses to
    no type is prose). "Note that we…" is prose: the type word is there but the marker is not."""
    first, _, _ = normalise(core, "")
    if not first:
        return None
    if URL_RX.fullmatch(first):
        return parse(first, "", type_aliases=type_aliases)
    ctype, remainder = _match_type(first, type_aliases)
    if ctype is None or remainder.lstrip()[:1] not in (",", ":"):
        return None
    cap = parse(first, "", type_aliases=type_aliases)
    if cap.type is None and cap.error_code == EXTRA_WORD and find_separator(first):   # "Todo, beta, gamma: x" is a capture to hold and ask about; "Task, which is hard, is due" is prose
        cap.type = ctype
    return cap if cap.type is not None else None


def _is_forward_header(lines: list[str], i: int) -> bool:
    """``From:`` starts a forwarded or quoted mail only when it carries an address or a header block follows (Sent:, Date:, To:,
    Subject: within three lines); "From: the call, two things" is the user's prose."""
    st = lines[i].strip()
    if not re.match(r"^From:\s", st, re.I):
        return False
    if EMAIL_RX.search(st):
        return True
    return any(HEADER_LINE_RX.match(lines[j].strip()) for j in range(i + 1, min(i + 4, len(lines))))


def _strip_signoff(lines: list[str], aliases: dict[str, list[str]], is_content=None) -> list[str]:
    """Trailing blank lines, then a sign-off (``thanks``, ``cheers``, ``best regards``, ``-ab``) with up to four signature lines after
    it (Title Case names, a title with a comma, a phone, an inline image), go, repeatedly. Nothing else is touched: a one-word
    bullet, a lowercase line such as ``drop it`` or ``signed in``, or a sentence that starts with "Best" is content."""
    while True:
        i = len(lines)
        while i > 0 and not lines[i - 1].strip():
            i -= 1
        j, trail, names = i, 0, 0
        while j > 0 and trail < 4 and not SIGNOFF_RX.match(lines[j - 1].strip()):
            st = lines[j - 1].strip()
            if BULLET_RX.match(lines[j - 1]) or _grammar_line(st, aliases) is not None or (is_content and is_content(st)):   # a bullet, a capture or a correction is never a signature line
                break
            if SIG_TRAIL_RX.match(st):
                j, trail = j - 1, trail + 1
            elif NAME_LINE_RX.match(st) and names < 2:   # at most two name lines (plan §4.1)
                j, trail, names = j - 1, trail + 1, names + 1
            else:
                break
        k = j
        while k > 0 and not lines[k - 1].strip():
            k -= 1
        if k > 0 and SIGNOFF_RX.match(lines[k - 1].strip()):
            lines = lines[:k - 1]
            continue
        if i > 0 and SIGNOFF_RX.match(lines[i - 1].strip()):
            lines = lines[:i - 1]
            continue
        return lines[:i]


def _marker_at(lines: list[str], i: int, *, forwarded_subject: bool) -> str | None:
    """What line i starts, if anything: 'quote' (a > line), 'forward' (the rest is a forwarded mail), 'outlook' (a reply's
    separator; a forward's when the subject said Fwd), 'on' (an ``On … wrote:`` header, possibly wrapped onto the next line)."""
    st = lines[i].strip()
    if st.startswith(">"):
        return "quote"
    if OUTLOOK_SEP_RX.match(st):
        return "forward" if forwarded_subject else "outlook"
    if FORWARD_RX.match(st) or _is_forward_header(lines, i):
        return "forward"
    nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
    if QUOTE_ON_RX.match(st) or (st.startswith("On ") and nxt and not nxt.startswith(">") and not QUOTE_ON_RX.match(nxt) and QUOTE_ON_RX.match(f"{st} {nxt}")):
        return "on"   # a wrapped header is two lines that read as one; "On second thought, beta" above a real header is the user's
    return None


def _body_lines(body: str, aliases: dict[str, list[str]], *, forwarded_subject: bool = False, signoff: bool = True) -> tuple[list[str], str]:
    """The lines the grammar scans and the forwarded text, if any. Quoted lines are dropped wherever they are; an ``On … wrote:``
    header followed by ``>`` lines is dropped with them, one followed by unmarked text cuts the body (the rest is the quote); an
    Outlook ``____`` separator cuts the body as a quote, or starts the forwarded text when the subject carried Fwd; a
    forwarded-mail marker cuts it and the rest belongs to child 1 as its body; a signature (``-- ``, ``Sent from my …``) is
    skipped up to the next marker, so a forward below an iPhone signature survives; trailing sign-offs go."""
    idx, forwarded = body_kept(body, forwarded_subject=forwarded_subject)
    lines = clean_body(body, signature=False).split("\n")
    kept = [lines[i] for i in idx]
    return (_strip_signoff(kept, aliases) if signoff else kept), forwarded


def body_kept(body: str, *, forwarded_subject: bool = False, cleaned: bool = False) -> tuple[list[int], str]:
    """``_body_lines`` as indices: which lines of ``clean_body(body, signature=False)`` are the user's (sign-offs not removed), and
    the forwarded text. ``cleaned``: the caller has already cleaned the body line by line, so the indices are its lines'."""
    lines = (body if cleaned else clean_body(body, signature=False)).split("\n")
    forwarded = ""
    kept: list[int] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        st = ln.strip()
        if not st:
            kept.append(i)
            i += 1
            continue
        if SIGNATURE_RX.match(st):   # skip the signature block to the next marker; nothing in it is the user's text
            j = next((j for j in range(i + 1, len(lines)) if _marker_at(lines, j, forwarded_subject=forwarded_subject)), None)
            if j is None:
                break
            i = j
            continue
        marker = _marker_at(lines, i, forwarded_subject=forwarded_subject)
        if marker == "quote":
            i += 1
            continue
        if marker == "outlook":   # a reply quote: the header block and everything after it are the earlier mail
            break
        if marker == "forward":
            forwarded = "\n".join(ln2 for ln2 in lines[i:] if not OUTLOOK_SEP_RX.match(ln2.strip())).strip()
            break
        if marker == "on":
            nxt_i = i + 1 if QUOTE_ON_RX.match(st) else i + 2
            while nxt_i < len(lines) and not lines[nxt_i].strip():
                nxt_i += 1
            if nxt_i < len(lines) and lines[nxt_i].strip().startswith(">"):
                i = nxt_i   # the quote is marked: drop the header, the loop drops the > lines, what follows is the user's
                continue
            break   # an unmarked quote: nothing below is the user's
        kept.append(i)
        i += 1
    return kept, forwarded


def _card_url(line: str) -> str | None:
    """The cleaned link when the line is a link and nothing else (bare or in angle brackets), else None."""
    m = re.fullmatch(r"<?(https?://[^\s<>]+)>?", line.strip(), re.I)
    return clean_url(m.group(1)) if m else None


HOST_ALIASES = {"twitter.com": "x.com", "youtu.be": "youtube.com"}   # a card may name the site's main host for a short-link or old-name share
CARD_META_RX = re.compile(r"\(@\w{1,30}\).*\b(?:likes?|replies|reply|reposts?|retweets?|views?)\b", re.I)   # "Name (@handle) 1.1K likes · 28 replies"


def _canon_host(host: str) -> str:
    """A host as a card compares it: lower case, no ``www.``, ``m.`` or ``mobile.``, a known alias folded onto its site."""
    h = host.strip().casefold()
    for prefix in ("www.", "mobile.", "m."):
        if h.startswith(prefix):
            h = h[len(prefix):]
            break
    return HOST_ALIASES.get(h, h)


def _card_host(url: str) -> str:
    """The canonical host of a link, or "" when the mail's text is no parseable URL (``https://[bad``)."""
    try:
        return _canon_host(urlsplit(url).hostname or "")
    except ValueError:
        return ""


def strip_link_cards(body: str, aliases: dict[str, list[str]]) -> str:
    """Remove the furniture of the link-preview card a share sheet puts around a shared link; never the user's words.

    In plain text a card sits in one run of non-blank lines and ends with a line that is a host name and nothing else
    (``x.com``). That host line binds to the nearest link above it in the run, and only when that link has the same site (``www.``,
    ``m.`` and ``mobile.`` ignored; ``twitter.com`` is ``x.com``, ``youtu.be`` is ``youtube.com``) and no other link and no capture line
    sits between them. For such a card these lines go, and nothing else:

    - the host line;
    - between the card's first copy of the link and the host line, a post's metadata line (``Name (@handle) 1.1K likes · 28 replies``);
    - repeats of the link after its first copy (the first copy stays: it is the capture's link);
    - an ``[image: …]`` line directly above the card's first copy of the link.

    Text the card shows (a page title, a post's preview text) stays: it reads as the user's points, and the receipt leaves out a point
    that turns out to be the clipped page's own text. A run with no host line is untouched."""
    lines, drop, _ = link_cards(body, aliases)
    return "\n".join(ln for k, ln in enumerate(lines) if k not in drop)


def link_cards(body: str, aliases: dict[str, list[str]]) -> tuple[list[str], set[int], list[tuple[int, int, int]]]:
    """The body's lines, the indices ``strip_link_cards`` removes, and each card as ``(run start, the link's first copy in the run
    (not across another link), host line)``, so a caller can fence the card's preview text that ``strip_link_cards`` keeps. A card whose link and host line have a
    capture-shaped line between them is listed too (that line may be the card's own text), though nothing of it is removed."""
    lines = (body or "").replace("\r\n", "\n").split("\n")
    drop: set[int] = set()
    cards: list[tuple[int, int, int]] = []
    i = 0
    while i < len(lines):
        if not lines[i].strip():
            i += 1
            continue
        start = i
        while i < len(lines) and lines[i].strip():
            i += 1
        links = {k: _card_url(lines[k]) for k in range(start, i)}
        for k in range(start, i):
            word = lines[k].strip()
            if links[k] or k in drop or "." not in word or " " in word or "/" in word:
                continue
            j = next((j for j in range(k - 1, start - 1, -1) if links[j]), None)   # the nearest link above
            if j is None or _card_host(links[j]) != _canon_host(word) or not _card_host(links[j]):
                continue
            fence = j   # the fence starts at the link's first copy above, never across another link
            for m in range(j - 1, start - 1, -1):
                if links[m] and links[m] != links[j]:
                    break
                if links[m] == links[j]:
                    fence = m
            if any(not links[m] and _grammar_line(lines[m].strip(), aliases) is not None for m in range(j + 1, k)):
                cards.append((start, fence, k))   # a capture line between: the parser leaves the run alone, the fence still covers it
                continue
            first = j   # walk back over this link's own card: its copies and its metadata, never across another link or other text
            while first - 1 >= start and (links[first - 1] == links[j] or CARD_META_RX.search(lines[first - 1])):
                first -= 1
            first = next(m for m in range(first, j + 1) if links[m] == links[j])
            drop.add(k)
            drop.update(m for m in range(first + 1, k) if not links[m] and CARD_META_RX.search(lines[m]))
            drop.update(m for m in range(first + 1, i) if links[m] == links[j])
            if first > start and IMAGE_LINE_RX.match(lines[first - 1].strip()):
                drop.add(first - 1)
            cards.append((start, min(first, fence), k))
    return lines, drop, cards


def _classify_lines(lines: list[str], aliases: dict[str, list[str]]) -> list[tuple[str, str, ParsedCapture | None]]:
    """Each non-blank body line as (kind, text, capture): kind is 'grammar', 'bullet' or 'prose'. Consecutive prose lines are one
    paragraph; an indented continuation line belongs to the bullet above it."""
    out: list[tuple[str, str, ParsedCapture | None]] = []
    for ln in lines:
        if not ln.strip():
            if out and out[-1][0] == "prose":
                out.append(("blank", "", None))
            continue
        m = BULLET_RX.match(ln)
        core = ln[m.end():].strip() if m else ln.strip()
        cap = _grammar_line(core, aliases)
        if cap is not None:
            out.append(("grammar", core, cap))
        elif m:
            out.append(("bullet", core, None))
        elif ln[:1].isspace() and out and out[-1][0] == "bullet":   # a wrapped bullet
            out[-1] = ("bullet", f"{out[-1][1]} {core}", None)
        elif out and out[-1][0] == "prose":   # one paragraph; the body keeps the line breaks, a point reads it as one line
            out[-1] = ("prose", f"{out[-1][1]}\n{core}", None)
        else:
            out.append(("prose", core, None))
    return [x for x in out if x[0] != "blank"]


def _more_lines(rest: list[str]) -> str:
    n = len(rest)
    joined = " / ".join(rest)
    if len(joined) > POINT_JOIN_LIMIT:
        joined = joined[:POINT_JOIN_LIMIT - 1] + "…"
    return f"(and {n} more line{'s' if n != 1 else ''}: {joined})"


def _drop_trailing_signoffs(points: list[tuple[str, int, bool]], last_child: int) -> list[tuple[str, int, bool]]:
    """The mail's last points, prose under its last capture, while they read as a sign-off (``thnx,`` over ``sam``, read as one line):
    never a point. A bullet (``- -v``) is always the user's, and so is a ``Thanks`` above a list or above another capture."""
    while points and points[-1][2] and points[-1][1] == last_child and SIGNOFF_RX.match(points[-1][0].strip()):
        points = points[:-1]
    return points


def parse_many(subject: str, body: str, *, cfg: Config, has_attachment: bool = False, attachment_name: str | None = None) -> Parsed:
    """Plan M3.5 §4.1: one capture per grammar line, the subject first; bullet lines that are not grammar are points on the
    preceding child; prose goes into the body of every child and is also a point when the child's type carries no text of its
    own (a clip with a link, an idea, a todo); a URL child with no scope or tags of its own inherits the subject's. At most
    ``[capture].max_children`` children (the overflow lines are points, placed first, capped at ``max_points`` on their own) and
    ``max_points`` points."""
    aliases = cfg.triage.type_aliases
    forwarded_subject = bool(re.match(r"\s*fwd?\s*:", subject or "", re.I))
    body = strip_link_cards(body or "", aliases)   # a share sheet's preview card is the page's text, never the user's
    if _blank(subject or ""):   # the first body line stands in for the subject, after quotes, images and signatures are gone; its bullet marker is not part of it
        lines, forwarded = _body_lines(body or "", aliases, forwarded_subject=forwarded_subject)
        idx = next((i for i, ln in enumerate(lines) if ln.strip()), None)
        subj_line = BULLET_RX.sub("", lines[idx].strip(), count=1).strip() if idx is not None else ""
        lines = lines[idx + 1:] if idx is not None else []
    else:
        subj_line = subject or ""
        lines, forwarded = _body_lines(body or "", aliases, forwarded_subject=forwarded_subject)
    head = parse(subj_line, "", has_attachment=has_attachment, attachment_name=attachment_name, type_aliases=aliases)
    if head.type is None and head.error_code == EXTRA_WORD and find_separator(normalise(subj_line, "")[0]):
        head.type = _match_type(normalise(subj_line, "")[0], aliases)[0]   # held and asked about as a capture, never demoted to a point
    subject_is_grammar = head.type is not None
    items = _classify_lines(lines, aliases)
    if subject_is_grammar and items and items[0][0] == "grammar" and normalise(items[0][1], "")[0] == normalise(subj_line, "")[0]:
        items = items[1:]   # iOS Notes mails the first line as the subject and again as the body's first line: one capture
    for i, (kind, core, cap) in enumerate(items):   # a body-line note with nothing under it is the user's remark, read in order
        nxt = items[i + 1][0] if i + 1 < len(items) else "grammar"
        if kind == "grammar" and cap is not None and cap.type == "note" and nxt == "grammar":
            items[i] = ("bullet", core, None)
    url_items = [x for x in items if x[0] == "grammar" and x[2] is not None and x[2].type == "clip" and x[2].url and URL_RX.fullmatch(x[1])]
    grammar_items = [x for x in items if x[0] == "grammar"]
    other_items = [x for x in items if x[0] != "grammar"]
    attached_url = ""
    if head.type == "clip" and head.url is None and head.error_code != EXTRA_WORD and url_items and grammar_items[0] is url_items[0]:   # "Clip: title" over its link, before any other capture
        attached_url = url_items[0][1]
        items = [x for x in items if x is not url_items[0]]
        grammar_items = [x for x in grammar_items if x is not url_items[0]]
        url_items = url_items[1:]
    only_urls = bool(url_items) and len(url_items) == len(grammar_items)
    share_sheet = (not attached_url and only_urls and head.error_code != EXTRA_WORD
                   and ((not subject_is_grammar and (len(url_items) == 1 or not other_items))
                        or (subject_is_grammar and len(url_items) == 1 and head.type != "clip" and not other_items
                            and (head.scope is None or parse(subj_line, url_items[0][1], type_aliases=aliases).share_candidate))))
    if (not subject_is_grammar and not grammar_items) or share_sheet:
        # one capture, read as parse always has: no grammar anywhere, or a page title (typed or not) over its link(s) (g21, g22)
        if share_sheet:
            text = "\n".join(x[1] for x in grammar_items).strip()
        else:
            text = "\n".join(([attached_url] if attached_url else []) + lines + ([forwarded] if forwarded else [])).strip()
        cap = parse(subj_line, text, has_attachment=has_attachment, attachment_name=attachment_name, type_aliases=aliases, signature=False)
        if cap.type is None:
            return Parsed(error=cap.error, error_code=cap.error_code)
        if share_sheet and forwarded:
            cap.body = (cap.body + "\n\n" + forwarded).strip()
        flagged = [(" ".join(x[1].split("\n")), 1, x[0] == "prose") for x in other_items] if share_sheet else []
        return Parsed(children=[cap], points=[Point(t, c) for t, c, _ in _drop_trailing_signoffs(flagged, 1)])
    # several captures: the subject is child 1 when it is grammar, else a point on child 1
    sources: list[dict] = []      # first, body lines, is_subject, type, has link
    points: list[tuple[str, int, bool]] = []   # (text, child, read from prose)
    overflow: list[str] = []
    seen_urls: set[str] = set()
    if subject_is_grammar:
        sources.append({"first": subj_line, "body": [attached_url] if attached_url else [], "subject": True, "type": head.type, "link": bool(head.url or attached_url)})
        if head.url:
            seen_urls.add(clean_url(head.url))
        if attached_url:
            seen_urls.add(clean_url(attached_url))
    else:
        points.append((normalise(subj_line, "")[0], 1, False))
    max_children = cfg.capture.max_children
    for kind, core, cap in items:
        if kind == "grammar" and cap is not None:
            if cap.url and URL_RX.fullmatch(core):
                key = clean_url(cap.url)
                if key in seen_urls:
                    continue
                seen_urls.add(key)
            if len(sources) < max_children:
                sources.append({"first": core, "body": [], "subject": False, "type": cap.type, "link": bool(cap.url), "bare_url": bool(URL_RX.fullmatch(core))})
            else:
                overflow.append(core)
            continue
        flat = " ".join(core.split("\n"))
        if overflow:   # under an overflowed capture: the lines stay with it, never with the last kept child
            overflow[-1] = f"{overflow[-1]} / {flat}"
            continue
        current = max(len(sources), 1)
        if sources:
            sources[-1]["body"].append(f"- {core}" if kind == "bullet" else core)
        if sources and sources[-1]["type"] == "note" and kind == "bullet":   # a note's bullets are its text, not remarks about it
            continue
        takes_prose = bool(sources) and sources[-1]["type"] in BODY_TYPES and not (sources[-1]["type"] == "clip" and sources[-1]["link"])
        if kind == "bullet" or not takes_prose:
            points.append((flat, current, kind == "prose"))
    children: list[ParsedCapture] = []
    for src in sources:
        is_subject = src["subject"]
        own_text = "\n".join(src["body"])
        text = (own_text + ("\n\n" + forwarded if forwarded and is_subject else "")).strip()
        cap = parse(src["first"], text, has_attachment=has_attachment and is_subject, attachment_name=attachment_name if is_subject else None,
                    type_aliases=aliases, signature=False, share=False)
        if cap.type is None and cap.error_code == EXTRA_WORD:
            cap.type = src["type"]
        if forwarded and is_subject and cap.url and not src["link"] and cap.url not in [clean_url(u) for u in URL_RX.findall(src["first"] + "\n" + own_text)]:
            stolen, cap.url = cap.url, None   # the forwarded mail's links are text, never the capture's link
            if cap.type in ("clip", "note"):
                if cap.title == stolen:   # "Fwd: Clip:" with no title took the link as its name
                    cap.title = attachment_name if has_attachment and attachment_name else ""
                    cap.body_clip, cap.error, cap.error_code = False, ("empty title" if not cap.title else None), (EMPTY_TITLE if not cap.title else None)
                else:
                    cap.body_clip, cap.error, cap.error_code = not (cap.type == "clip" and has_attachment), None, None
        if not is_subject and src.get("bare_url") and cap.type == "clip" and cap.url and cap.scope is None and not cap.tags and children and (children[0].scope or children[0].tags) and sources[0]["subject"]:
            cap.scope, cap.tags, cap.inherited = children[0].scope, list(children[0].tags), True
        children.append(cap)
    kept = [(t, c) for t, c, _ in _drop_trailing_signoffs(points, len(children))]
    max_points = cfg.capture.max_points
    if len(kept) > max_points:
        text, child = kept[max_points - 1]
        rest = [t for t, _ in kept[max_points:]]
        kept = kept[:max_points - 1] + [(f"{text} {_more_lines(rest)}", child)]
    if len(overflow) > max_points:
        overflow = overflow[:max_points - 1] + [f"{overflow[max_points - 1]} {_more_lines(overflow[max_points:])}"]
    return Parsed(children=children, points=[Point(t, c) for t, c in [(core, len(children)) for core in overflow] + kept])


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
    mode: str                  # 'none' | 'drop' | 'type' | 'scope' | 'line' | 'error' | 'resume' | 'add' | 'point'
    value: str
    scope: str | None = None   # with mode 'type': "Idea, beta" names the type and the scope at once
    child: int | None = None   # parse_corrections: "drop 2", "2 gamma" aim at child 2 of the mail
    capture: dict | None = None   # mode 'add': the parsed grammar line (a ParsedCapture as a dict)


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


def _classify_reply_line(line: str, cfg: Config, pages, *, for_child: bool = False) -> Correction:
    """One reply line on its own: drop, a type head, a full grammar line or a URL (``add``), a word that resolves to an area or a
    page or is ambiguous between pages (``scope``, so the worker asks), else a point for the model."""
    aliases = cfg.triage.type_aliases
    def resolves(word: str) -> bool:
        link = WIKILINK_RX.match(word)
        res = resolve(link.group(1).strip() if link else word, cfg, pages=pages)
        return res.kind != "none" or res.error_code in (AMBIGUOUS_SCOPE, PAGE_FAULT, ARCHIVED, COMPLETED)   # a closed page is still an answer to hold on
    m = DROP_N_RX.match(line)
    if m:
        if not m.group(1):
            return Correction("drop", DROP_WORD)
        ns = [int(x) for x in re.findall(r"\d+", m.group(1))]
        if 0 in ns:
            return Correction("error", "there is no child 0")
        return Correction("drop", DROP_WORD, child=ns[0]) if len(ns) == 1 else Correction("drop", DROP_WORD, child=ns[0], capture={"children": ns})
    if URL_RX.fullmatch(line):
        return Correction("add", line, capture=asdict(parse(line, "", type_aliases=aliases)))
    ctype, remainder = _match_type(line, aliases)
    if ctype is not None:
        if find_separator(line) and remainder.lstrip()[:1] in (",", ":"):   # "Idea, beta: t"; "Note that it slipped. Tell A." is a sentence
            p = parse(line, "", has_attachment=for_child, type_aliases=aliases)   # a child's line keeps the child's content
            return Correction("add", line, capture=asdict(p)) if p.error is None else Correction("error", p.error)
        rest = remainder.strip()
        if not rest:
            return Correction("type", ctype)
        if rest.startswith(","):   # "Idea, beta": the comma is the scope marker
            scope, _tags, err = _split_head(remainder)
            return Correction("error", err) if err else Correction("type", ctype, scope=scope)
        if resolves(rest):   # "todo beta": one word that is a page or an area
            scope, _tags, err = _split_head(remainder)
            if not err:
                return Correction("type", ctype, scope=scope)
        return Correction("point", line)   # "Note that the deck slipped": a sentence that happens to start with a type word
    link = WIKILINK_RX.match(line)
    word = link.group(1).strip() if link else line
    if resolves(word):
        return Correction("scope", word)
    return Correction("point", line)


def parse_corrections(text: str, cfg: Config) -> list[Correction]:
    """Plan M3.5 §4.1: every unquoted line of a reply is a correction. ``signed in`` resumes the login-walled children;
    ``drop [n]``; ``<n> <rest>`` (also ``<n>.``, ``<n>)``) aims ``rest`` at child n when it is drop, a type, an alias, a URL or a
    grammar line and is a point otherwise; a bare line is drop, a type, a grammar line (``add``), an alias (``scope``) or a
    point. Quoted text is skipped wherever it is; sign-offs are not corrections; an empty reply is ``[none]``."""
    raw_lines, _forwarded = _body_lines(text, cfg.triage.type_aliases, signoff=False)   # a forwarded mail inside a reply is not a correction
    def is_correction(st: str) -> bool:
        first, _, _ = normalise(st, "")
        return bool(first) and (bool(RESUME_RX.match(first)) or bool(DROP_N_RX.match(first)) or _classify_reply_line(first, cfg, None).mode != "point")
    lines = _strip_signoff(raw_lines, cfg.triage.type_aliases, is_correction)
    trailing = [ln.strip() for ln in raw_lines[len(lines):] if SIGNOFF_RX.match(ln.strip())]   # "thanks, beta" at the end still carries its word
    out: list[Correction] = []
    pages = None
    for raw in lines + trailing:
        st = raw.strip()
        if not st:
            continue
        m = BULLET_RX.match(st)
        if m and not st[0].isdigit():   # a dash or dot bullet is decoration; a number is a child address, read below
            st = st[m.end():].strip()
        first, _, _ = normalise(st, "")
        if not first:
            continue
        if RESUME_RX.match(first):
            out.append(Correction("resume", "signed in"))
            continue
        if ACK_RX.match(first):   # "ok", "sounds good" are no corrections
            continue
        if SIGNOFF_RX.match(first):   # "thanks", "thanks, Alex" are no corrections; "thanks, beta" and "Thanks, drop" carry one
            tail = re.sub(r"^[A-Za-z ]+?[,.!]+\s*", "", first).strip()
            if not tail or tail == first or ACK_RX.match(tail):
                continue
            if pages is None:
                pages = collect_pages(cfg)
            c = _classify_reply_line(tail, cfg, pages)
            if c.mode in ("drop", "type", "scope"):
                out.append(c)
            continue
        if pages is None and not DROP_N_RX.match(first):
            pages = collect_pages(cfg)
        m = NUMBERED_RX.match(first)
        if m and not DROP_N_RX.match(first):
            n, mark, rest = int(m.group(1)), m.group(2), m.group(3)
            c = _classify_reply_line(rest, cfg, pages, for_child=True)
            if c.mode == "point":
                # a remark keeps its whole line, number included; the number is an address the worker uses only when the mail has
                # several items and that one exists ("2 compare with the deck"), else the line is a remark on item 1 ("1 thing I disagree with")
                out.append(Correction("point", first, child=n if n >= 1 else None))
                continue
            if n < 1:
                out.append(Correction("error", "there is no child 0"))
                continue
            others = [x for x in ((c.capture or {}).get("children") or []) if x != n] if c.mode == "drop" else []
            if (c.child is not None and c.child != n) or others:
                out.append(Correction("error", f"two child numbers in '{_quote(first)}'"))
                continue
            if c.mode == "drop":
                c.capture = None
            c.child = n
            if c.mode == "add":
                c.mode, c.capture = "line", None
            out.append(c)
            continue
        c = _classify_reply_line(first, cfg, pages)
        if c.mode == "drop" and c.capture and "children" in c.capture:   # "drop 2, 3": one drop per child
            out.extend(Correction("drop", DROP_WORD, child=n) for n in c.capture["children"])
            continue
        out.append(c)
    return out or [Correction("none", "")]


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


def resolve(scope: str | None, cfg: Config, pages=None) -> Resolution:
    """Plan §4.2. Areas win over pages; a page matches by basename, basename without its prefix, or any alias (case-insensitive)."""
    if scope is None or not scope.strip():
        return Resolution()
    key = _norm(scope)
    if key in (_norm(a) for a in cfg.areas):
        return Resolution(kind="area", area=next(a for a in cfg.areas if _norm(a) == key))
    pages, findings = collect_pages(cfg) if pages is None else pages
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
TARGET_DIRS = {"todo": "tasks_dir", "idea": "ideas_dir", "lesson": "lessons_dir", "bizidea": "biz_ideas_dir", "note": "clippings_dir"}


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
    if kind in ("clip", "note"):
        raise PortfolioError(2, "clips are logged by their ingest line; log takes clip and note only with --held")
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
    (held, then filed; an amend) is appended. One atomic write, so a failure leaves no half-made note. The write base comes from
    ``portfolio_core.ensure_daily_note``, the same one the weekly agent and the decisions use: the file, or the template with the
    date filled and the heading appended when the template lacks it outside fences.
    """
    daily = ensure_daily_note(cfg, today)
    line = format_capture_line(kind, note, target, item_id, by, held_reason)
    if daily.before is not None and any(ln.rstrip("\r") == line for ln in daily.before.split("\n")):
        return line
    after = insert_daily_line(daily.text, cfg.daily_notes_heading, line)
    write_changes([Change(daily.path, daily.before, after)])
    return line


# -------------------------------------------------------------------- cli ----
def _clean_surrogates(s: str) -> str:
    """A lone surrogate (half a code point, from a JSON escape or an undecodable argv byte) cannot be written as UTF-8: U+FFFD."""
    return s.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _clean_tree(v):
    """``_clean_surrogates`` through lists and objects: JSON read or printed carries no lone surrogate."""
    if isinstance(v, str):
        return _clean_surrogates(v)
    if isinstance(v, list):
        return [_clean_tree(x) for x in v]
    if isinstance(v, dict):
        return {_clean_tree(k): _clean_tree(x) for k, x in v.items()}
    return v


def _read_body(args: argparse.Namespace) -> str:
    if args.body_file is None:
        return ""
    if args.body_file == "-":
        return sys.stdin.buffer.read().decode("utf-8", errors="replace")   # the same tolerance as the file path
    try:
        return Path(args.body_file).read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        raise PortfolioError(2, f"cannot read --body-file: {e}")


def _read_json(path: str, label: str, code: int):
    """A JSON file the caller wrote; unreadable or not JSON is exit ``code`` (8 for the model's answer: a refusal, not a fault)."""
    try:
        return _clean_tree(json.loads(Path(path).read_text(encoding="utf-8")))
    except OSError as e:
        raise PortfolioError(2, f"cannot read {label}: {e}")
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        if code == 8:
            import interpret
            raise interpret.PlanError([f"the answer is not JSON: {e}"])
        raise PortfolioError(code, f"{label} is not JSON: {e}")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="triage.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help=f"config file (default {DEFAULT_CONFIG})")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("parse", "parse-many", "parse-corrections", "route"):
        sp = sub.add_parser(name)
        sp.add_argument("--subject", default="")
        sp.add_argument("--body-file", help="file with the body; '-' for stdin")
        sp.add_argument("--attachment", nargs="?", const="", default=None, metavar="NAME", help="an attachment is present (optionally its file name)")
        if name == "parse":
            sp.add_argument("--correction", action="store_true", help="read the body's first unquoted line as a reply and print {mode, value, scope} (M2 shape)")
    sp = sub.add_parser("interpret-pack", help="the pack the capture interpreter's model reads for one mail")
    sp.add_argument("--subject", default="")
    sp.add_argument("--body-file", help="file with the body; '-' for stdin")
    sp.add_argument("--attachment", action="append", default=[], metavar="NAME", help="an attachment's file name; repeat for several")
    sp.add_argument("--context-file", help="JSON object passed to the model as context (a reply's family, a question asked)")
    sp = sub.add_parser("check-plan", help="validate the model's plan against its pack; exit 8 when refused")
    sp.add_argument("--pack", required=True, help="the pack interpret-pack printed")
    sp.add_argument("--answer-file", required=True, help="the plan object the model answered with")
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
        if isinstance(v, (str, list)):
            setattr(args, k, _clean_tree(v))
    try:
        cfg = load_config(args.config)
        if args.cmd == "parse":
            if args.correction and args.body_file is None:
                raise PortfolioError(2, "--correction needs --body-file (the reply text)")
            body = _read_body(args)
            if args.correction:
                c = parse_correction(body, cfg.triage.type_aliases)
                out = {"mode": c.mode, "value": c.value, "scope": c.scope}
            else:
                out = asdict(parse(args.subject, body, has_attachment=args.attachment is not None, attachment_name=args.attachment or None, type_aliases=cfg.triage.type_aliases))
        elif args.cmd == "parse-corrections":
            if args.body_file is None:
                raise PortfolioError(2, "parse-corrections needs --body-file (the reply text)")
            out = [asdict(c) for c in parse_corrections(_read_body(args), cfg)]
        elif args.cmd == "parse-many":
            out = asdict(parse_many(args.subject, _read_body(args), cfg=cfg, has_attachment=args.attachment is not None, attachment_name=args.attachment or None))
        elif args.cmd == "route":
            out = asdict(route(args.subject, _read_body(args), cfg, has_attachment=args.attachment is not None, attachment_name=args.attachment or None))
        elif args.cmd == "resolve":
            out = asdict(resolve(args.scope, cfg))
        elif args.cmd == "interpret-pack":
            import interpret
            context = _read_json(args.context_file, "--context-file", 2) if args.context_file else None
            if context is not None and not isinstance(context, dict):
                raise PortfolioError(2, "--context-file must hold a JSON object")
            out = interpret.interpret_pack(cfg, args.subject, _read_body(args), list(args.attachment), context=context)
        elif args.cmd == "check-plan":
            import interpret
            pack = _read_json(args.pack, "--pack", 2)
            try:
                answer = _read_json(args.answer_file, "--answer-file", 8)
                out = interpret.check_plan(pack, answer, cfg)
            except interpret.PlanError as e:
                for r in e.reasons:
                    print(f"triage: refused: {r}", file=sys.stderr)
                json.dump({"refused": e.reasons}, sys.stdout, ensure_ascii=False)
                sys.stdout.write("\n")
                return 8
        else:
            today = args.today or dt.date.today().isoformat()
            try:
                dt.date.fromisoformat(today)
            except ValueError:
                raise PortfolioError(2, f"--today must be a real YYYY-MM-DD date, got {today!r}")
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", today):
                raise PortfolioError(2, f"--today must be YYYY-MM-DD, got {today!r}")
            out = {"line": log(cfg, args.kind, args.note, args.target, args.item, args.by, today=today, held_reason=args.held), "date": today}
        json.dump(_clean_tree(out), sys.stdout, ensure_ascii=False)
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

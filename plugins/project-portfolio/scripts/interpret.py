#!/usr/bin/env python3
"""The capture interpreter's code side: the pack a model reads, and the validator that bounds the plan it answers with.

A model reads a whole captured mail and answers with a plan (captures, each with instructions, tasks, remarks and shared
content; edits; a question). This module builds what the model reads (``interpret_pack``: the mail split into the user's own
text and shared content, its links, the parser's reading as a hint, the project and program pages, the open tasks and ideas)
and checks what it answers (``check_plan``): every type known, every link in the mail, every claimed fact cited verbatim from
the mail, instructions, tasks, remarks and questions only from the user's own words and tied to them, projects resolved exactly
or to a clearly nearest page, target notes resolved exactly or asked about, destructive instructions asked about, the stored
grammar line routing back to exactly what was validated, counts and lengths capped. The call to the model is the caller's;
nothing here runs a model, and nothing here writes.

What counts as shared content (data to file, never words to obey): a forwarded mail and its subject (any ``Fwd:`` in the subject's
prefix chain), quoted text, the signature, and a link's preview card. A card runs from its link down to its host line
(``x.com``); above the link it takes an ``[image: …]`` line with at most two lines between it and the link (stopping at a
blank line, another link or another card; every line between them, a capture-shaped one included, is the card's), or, with
no image, the one line directly above the link when that line opens the paragraph. So a comment belongs in its own paragraph,
as share sheets write it. A subject is shared when it is a forwarded subject, appears in a card, or sits over a body of links
only (card lines and a sign-off aside) without being a capture line: a share sheet's page title. The one exception is a
subject that opens with an action verb and points at the link ("summarize this", "add it to my checklist"): that is the user's
ask. A shared subject may name a clip or note capture and nothing else.

stdlib only, Python >= 3.11. Exposed through ``triage.py interpret-pack`` and ``triage.py check-plan``.
"""
from __future__ import annotations

import datetime as dt
import difflib
import json
import os
import re
import sys
import unicodedata
from dataclasses import asdict
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))   # sibling modules, also under python -I / -P

from portfolio_core import CAPTURE_TYPES, CONTROL_RX, Config, Page, PortfolioError, norm_name, parse_link_target  # noqa: E402
from portfolio_ideas import is_evidence_path, is_private, project_block  # noqa: E402
from portfolio_report import collect_pages  # noqa: E402
from triage import (  # noqa: E402
    BULLET_RX, CLIP_EMPTY, HASHTAG_WORD_RX, IMAGE_LINE_RX, NAME_LINE_RX, PREFIX_RX, SIGNOFF_RX, TAG_RX, TODO_TARGET, URL_RX, _card_url,
    _grammar_line, _pull_tags, body_kept, clean_body, clean_url, link_cards, parse_many, resolve, route,
)

PLAN_VERSION = 1
PLAN_KEYS = frozenset({"version", "captures", "edits", "question"})
CAPTURE_KEYS = frozenset({"type", "url", "title", "projects", "routes", "tags", "attachments", "from", "instructions", "tasks",
                          "remarks", "content", "ask"})
INSTRUCTION_KEYS = frozenset({"text", "note", "create", "from"})
FILED_FROM_SHARED = ("clip", "note")   # a capture the user forwarded or shared: it stands even when only shared text names it
TITLE_MAX = 200
INSTRUCTION_MAX = 300
TASK_MAX = 300
REMARK_MAX = 2000
QUESTION_MAX = 300
NOTE_NAME_MAX = 120
WATCHING_MAX = 5
NEAR_NOTE_CUTOFF = 0.6
NEAR_MARGIN = 0.05
MIN_CITE_WORDS = 3
CREATE_VERB_RX = re.compile(r"\b(?:create|start|make|new)\b", re.I)
SEGMENT_RX = re.compile(r"[,:;.!?\n]")
# verbs an instruction or task acts with: each one the text uses must be one the user wrote (inflections allowed)
ACTION_VERBS = frozenset("""add append archive ask book buy call cancel change check clip compare copy create delete draft email erase extract
file fill find follow forward investigate link list mark merge message move order overwrite pay ping post publish put read remind remove
rename renew reply research review schedule send set share sign start submit summarise summarize tag tell text track transfer trash
update upload verify watch wire write""".split())


def _inflections(verbs: str) -> str:
    """A regex alternation of each verb's own inflections (delete, deletes, deleted, deleting): never a bare prefix, so
    delegate is not delete and wireless is not wire."""
    forms: set[str] = set()
    for v in verbs.split():
        if v.endswith("y") and v[-2] not in "aeiou":
            forms |= {v, v[:-1] + "ies", v[:-1] + "ied", v + "ing"}
        elif v.endswith("e"):
            forms |= {v, v + "s", v + "d", v[:-1] + "ing"}
        else:
            forms |= {v, v + "es" if v.endswith(("sh", "ch", "s", "x")) else v + "s", v + "ed", v + "ing"}
    return "|".join(sorted(forms, key=len, reverse=True))


# verbs that destroy or replace what a page holds; "clear out" and "replace the contents of" are caught by clear and replace
NOTE_VERBS = (_inflections("delete remove rename overwrite erase trash wipe clear empty replace purge discard destroy nuke drop scrap kill "
                           "ditch axe zap cut strip obliterate eliminate dump toss junk shred scrub demolish blank reset truncate bin")
              + "|deletions|deletion|removals|removal|erasures|erasure|replacements|replacement|get rid of|got rid of|getting rid of"
              + "|(?:" + _inflections("throw").replace("throwed", "threw|thrown") + r")(?=\s+(?:away|out)\b)")
# a clause that touches a target note or names a page acts only through these verbs (inflections allowed); "mark" only to mark done
SAFE_VERBS = frozenset(_inflections("add append link tag summarize summarise extract pull file put copy note list highlight compare quote "
                                    "mark tick check attach include keep save star flag review read translate transcribe outline write "
                                    "draft remind research watch follow track").split("|"))
CREATE_VERBS = frozenset(_inflections("create start make").split("|")) | {"new"}
# words that change a project's status when the clause names the project ("mark Alpha completed", "Beta is paused")
STATUS_VALUE_RX = re.compile(r"^\s*(?:'s)?\s*(?:status\s*)?(?:is\s+|to\s+|as\s+|=\s*|:\s*|->\s*)?(?:now\s+)?"
                             r"(?:complete|completed|done|finished|archived?|paused?|iceboxed|icebox|unpaused|reactivated|active)\b", re.I)
SAFE_DONE_RX = re.compile(r"\b(?:done|complete|completed|finished|read)\b", re.I)
# what a modifier clause may open with ("focus on pricing", "for Beta", "mainly the numbers")
MODIFIERS = frozenset("for about re especially mainly with including from".split())
WRITE_OVER_RX = re.compile(r"\bwrit(?:e|es|ing|ten)\s+(?:\S+\s+){0,2}?(?:over|out|off|from\s+scratch)\b", re.I)
# words a clause may open with when it is a remark, not an act ("it's great", "worth a read")
OPENERS = frozenset("""this it its it's that these those the a an my our here there great good nice cool interesting useful worth very
really fyi love wow so see re about for i we tl complete full quick short brief detailed deep big main best top""".split())
FILLERS = frozenset("please pls kindly just also then and can could would will you i i'd we need want like to".split())
# Cyrillic and Greek letters that read as Latin ones
LOOKALIKES = str.maketrans("аеорсухіјѕԁӏкмнтвАВЕКМНОРСТХІЈЅαορενтκιΑΒΕΖΗΙΚΜΝΟΡΤΥΧ",
                           "aeopcyxijsdlkmhtbABEKMHOPCTXIJSaopevtkiABEZHIKMNOPTYX")
NOTE_DESTRUCTIVE_RX = re.compile(rf"\b(?:{NOTE_VERBS})\b", re.I)
# a subject over a bare link that opens with an action verb and points at the link ("summarize this", "add it to my checklist") is
# the user's ask, not a page title; what it can ask is still bounded by the destructive, owned-key and target-note checks
ASKS_ABOUT_IT_RX = re.compile(r"^\s*(?:please\s+)?(?:" + "|".join(sorted(ACTION_VERBS)) + r")\b(?=.*\b(?:this|it)\b)", re.I)
ROUTING_RX = re.compile(r"^\s*(?:please\s+)?(?:move|put|file|archive)\s+(?:it|this|that)\s+(?:to|under|into|in)\b", re.I)
ROUTING_ANY_RX = re.compile(r"\b(?:move|put|file|archive)\s+(?:it|this|that)\s+(?:to|under|into|in)\b", re.I)
IMAGE_GAP = 2      # lines a card's preview may hold between its [image: …] line and its link
EPS = 1e-9         # difflib ratios are exact fractions; this keeps an inclusive threshold inclusive in floating point
STOP_WORDS = frozenset({"task", "note", "idea", "page", "the", "my", "this", "that"})
TIE_STOP_WORDS = frozenset({"the", "and", "for", "this", "that", "with", "from", "into", "onto", "please", "about", "its", "it's",
                            "you", "your", "our", "can", "could", "would", "will", "should", "just", "also", "then", "them", "they"})
PROTECTED_STEMS = frozenset({"agents", "claude"})
QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})
TAG_NAME_RX = re.compile(r"[A-Za-z][\w/-]*")
WORD_RX = re.compile(r"[^\W_]+")
FWD_RX = re.compile(r"\s*fwd?\s*:", re.I)
PAGE_WORDS = r"(?:page|note|file|task|idea|project|program|clipping|hub|lesson)s?"
DESTRUCTIVE_RX = re.compile(rf"\b(?:{NOTE_VERBS}|{_inflections('move')})\s+(?:[\w'-]+\s+){{0,3}}?" + PAGE_WORDS + r"\b", re.I)
DESTRUCTIVE_TARGET_RX = re.compile(rf"\b(?:{_inflections('delete rename overwrite erase trash wipe clear empty replace purge discard')}"
                                   r"|deletion|removal|erasure|replacement)\s+(?:of\s+)?(?:it|this|that|them)\b", re.I)
# a verb's object, up to the first preposition: "rename Alpha to Omega" and "move Alpha to Archived" name Alpha
OBJECT = r"\s+(?:out\s+)?((?:(?!(?:to|with|from|into|onto|as|in|on|by|for|under|until|till)\b)[^\s,;.!?]+\s*){1,8})"
NAMED_OBJECT_RX = re.compile(rf"\b(?:{NOTE_VERBS}|{_inflections('move')})" + OBJECT, re.I)
STATUS_OBJECT_RX = re.compile(rf"\b(?:{_inflections('pause archive icebox unpause reactivate complete finish close')})" + OBJECT, re.I)
CLAUSE_RX = re.compile(r"\s*(?:[,;.!?\n&]|\band\b|\bthen\b|\balso\b)\s*", re.I)
# content words a reworded instruction may add although the user never wrote them: what it is about, not what to do
GENERIC_WORDS = frozenset("article post paper thread video page link note piece it this that them the a an my our key main points "
                          "summary tl;dr".split())
SUFFIXES = ("izations", "isations", "ization", "isation", "ations", "ation", "ings", "ing", "ies", "ied", "ers", "er", "ed", "es",
            "ly", "ize", "ise", "s")
CREATE_BAD_RX = re.compile(r"[/\\#|()\[\]]|\.\.")
ARCHIVED_STATUSES = ("archived", "completed")


class PlanError(PortfolioError):
    """The plan was refused; ``reasons`` lists every problem found, the first is what a log line shows."""

    def __init__(self, reasons: list[str]):
        super().__init__(8, "; ".join(reasons) or "plan refused")
        self.reasons = list(reasons) or ["plan refused"]


# ------------------------------------------------------------------- text ----
def fold_text(s: str) -> str:
    """What the destructive and owned-key checks read: NFKC, format characters (zero-width and the like) dropped, Cyrillic and
    Greek lookalikes read as Latin letters."""
    s = unicodedata.normalize("NFKC", s or "")
    return "".join(ch for ch in s if unicodedata.category(ch) != "Cf").translate(LOOKALIKES)


def norm_text(s: str) -> str:
    """NFC, curly quotes straightened, whitespace runs collapsed to one space, stripped."""
    return " ".join(unicodedata.normalize("NFC", s or "").translate(QUOTES).split())


def verbatim_in(fragment: str, text: str) -> bool:
    """The fragment, normalised, is a substring of the normalised text; an empty fragment never is."""
    frag = norm_text(fragment)
    return bool(frag) and frag in norm_text(text)


# a link written without its scheme ("example.com/add-this-to-the-checklist", "www.example.com")
HOST_PATH_RX = re.compile(r"(?<![\w@])(?:www\.)?[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?::\d+)?(?:/\S*)?", re.I)


def strip_links(s: str) -> str:
    """The text with every link, with or without its scheme, blanked out."""
    return HOST_PATH_RX.sub(" ", URL_RX.sub(" ", s or ""))


def classify_from(fragment: str, user_text: str, mail_text: str, fwd_subject: str | None) -> Literal["user", "subject", "shared", "absent"]:
    """Where a cited fragment lies: the user's own text, the shared subject only, shared content only, or nowhere."""
    if not norm_text(fragment):
        return "absent"
    # verbatim as written, and still verbatim with every link blanked on both sides: a link's slug is never the user's words
    if verbatim_in(fragment, user_text) and verbatim_in(strip_links(fragment), strip_links(user_text)):
        return "user"
    if fwd_subject and verbatim_in(fragment, fwd_subject):
        return "subject"
    return "shared" if verbatim_in(fragment, mail_text) else "absent"


def is_link(url: str) -> bool:
    """A cleaned link with a scheme and a host: ``https://`` alone is no link."""
    try:
        return bool(urlsplit(url).netloc)
    except ValueError:
        return False


def mail_urls(subject: str, body: str) -> list[str]:
    """``clean_url`` of every link in the subject and body, in order, each once."""
    out: list[str] = []
    for m in URL_RX.finditer(f"{subject or ''}\n{body or ''}"):
        u = clean_url(m.group(0))
        if u and is_link(u) and u not in out:
            out.append(u)
    return out


def _subject_chain(subject: str) -> tuple[bool, str]:
    """Whether any prefix of the subject's ``Re:``/``Fwd:`` chain is a forward, and the subject without the chain."""
    rest, forwarded = subject or "", False
    while True:
        m = PREFIX_RX.match(rest)
        if not m or not m.group(0):
            return forwarded, rest.strip()
        forwarded = forwarded or bool(FWD_RX.match(m.group(0)))
        rest = rest[m.end():]


def _card_spans(lines: list[str], cards: list[tuple[int, int, int]], aliases: dict[str, list[str]]) -> list[list[int]]:
    """Each card's lines as shared content (its links excluded): see the module docstring for the shape."""
    taken: set[int] = set()
    spans: list[list[int]] = []
    for start, first, host in cards:
        lo, img, m, gap = first, None, first - 1, 0
        while m >= start:
            st = lines[m].strip()
            if IMAGE_LINE_RX.match(st):
                img = m
                break
            if gap >= IMAGE_GAP or m in taken or _card_url(lines[m]):
                break
            gap, m = gap + 1, m - 1
        if img is not None:
            lo = img
        elif first - 1 == start and not BULLET_RX.match(lines[start]) \
                and not _card_url(lines[start]) and start not in taken:
            lo = start   # a title line opening the card's paragraph
        span = [k for k in range(lo, host + 1) if not _card_url(lines[k])]
        taken.update(range(lo, host + 1))
        spans.append(span)
    return spans


def mail_parts(subject: str, body: str, cfg: Config) -> tuple[list[str], list[str], str | None]:
    """The user's own lines (raw, as written), the shared spans, and the subject when it is not the user's (prefix-stripped)."""
    aliases = cfg.triage.type_aliases
    forwarded, bare_subject = _subject_chain(subject)
    lines, drop, cards = link_cards(body or "", aliases)
    spans = _card_spans(lines, cards, aliases)
    card_idx = {k for s in spans for k in s}
    shared = [t for t in ("\n".join(lines[k] for k in s).strip() for s in spans) if t]
    rest = [(k, ln) for k, ln in enumerate(lines) if k not in card_idx and k not in drop and not IMAGE_LINE_RX.match(ln.strip())]
    cleaned = [clean_body(ln, signature=False).replace("\n", " ") for _, ln in rest]   # line by line, so indices stay the raw lines'
    kept, _ = body_kept("\n".join(cleaned), forwarded_subject=forwarded, cleaned=True)
    kept_set = set(kept)
    user_lines = [rest[i][1] for i in kept]
    run: list[str] = []
    for i, (_, ln) in enumerate(rest):   # what the reading skips is quoted, forwarded or signature text
        if i in kept_set:
            if run:
                shared.append("\n".join(run).strip())
                run = []
        else:
            run.append(ln)
    if run:
        shared.append("\n".join(run).strip())
    shared = [s for s in shared if s]
    links_only = bool(mail_urls("", body)) and all(_card_url(ln) or SIGNOFF_RX.match(ln.strip()) or NAME_LINE_RX.match(ln.strip())
                                                   for ln in user_lines if ln.strip())
    card_lines = {norm_text(lines[k]).casefold() for s in spans for k in s} - {""}
    grammar = _grammar_line(bare_subject, aliases)
    in_shared = bool(bare_subject) and (norm_text(bare_subject).casefold() in card_lines or any(verbatim_in(bare_subject, s) for s in shared))
    # over a bare link a scopeless non-clip grammar subject is a share sheet's page title, as the parser reads it (g21)
    share_title = links_only and grammar is not None and grammar.type != "clip" and grammar.scope is None
    subject_shared = (forwarded or in_shared or share_title
                      or (grammar is None and links_only and not ASKS_ABOUT_IT_RX.match(bare_subject)))
    if subject.strip() and not subject_shared:
        user_lines.insert(0, subject.strip())
    return user_lines, shared, (bare_subject or None) if subject_shared else None


def user_and_shared(subject: str, body: str, cfg: Config) -> tuple[str, list[str], str | None]:
    """The user's own text, the shared spans and the shared subject (or None); see the module docstring."""
    user_lines, shared, fwd = mail_parts(subject, body, cfg)
    return "\n".join(user_lines).strip(), shared, fwd


# ------------------------------------------------------------------ vault ----
class VaultIndex:
    """Every ``.md`` note outside hidden folders, symlinked folders and the weekly dir, read once per check; aliases and the
    private flag on demand. ``targets`` are the notes an instruction may name: under the notes root, the clippings, task and
    idea folders, readable as evidence (``is_evidence_path``: no daily, weekly or excluded folder), never an agent file."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        weekly = (cfg.vault / cfg.weekly.weekly_dir).resolve()
        self.paths: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(cfg.vault, followlinks=False):
            base = Path(dirpath)
            dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and not (base / d).is_symlink()
                                 and not (base / d).resolve().is_relative_to(weekly))
            self.paths += [base / f for f in sorted(filenames) if f.endswith(".md") and not f.startswith(".")]
        roots = {Path(cfg.projects_dir).parts[0], cfg.triage.clippings_dir, cfg.triage.tasks_dir, cfg.triage.ideas_dir}
        bases = [(cfg.vault / r).resolve() for r in roots]
        self.targets = [p for p in self.paths if any(p.resolve().is_relative_to(b) for b in bases)
                        and p.stem.casefold() not in PROTECTED_STEMS and is_evidence_path(cfg, p)]
        self._aliases: dict[Path, frozenset[str]] = {}
        self._private: dict[Path, bool] = {}
        self._pages: list[Page] | None = None
        self._names: frozenset[str] | None = None

    def _read(self, path: Path) -> None:
        try:
            page = Page.read(path)
            self._aliases[path] = frozenset(norm_name(a) for a in page.get_list("aliases"))
            self._private[path] = is_private(page)
        except (PortfolioError, OSError, UnicodeDecodeError):   # unreadable frontmatter: treated as private, never a target
            self._aliases[path] = frozenset()
            self._private[path] = True

    def aliases(self, path: Path) -> frozenset[str]:
        if path not in self._aliases:
            self._read(path)
        return self._aliases[path]

    def private(self, path: Path) -> bool:
        if path not in self._private:
            self._read(path)
        return self._private[path]

    def pages(self) -> list[Page]:
        if self._pages is None:
            self._pages = collect_pages(self.cfg)[0]
        return self._pages

    def under(self, rel: str) -> list[Path]:
        base = (self.cfg.vault / rel).resolve()
        return [p for p in self.paths if p.resolve().is_relative_to(base)]

    def names(self) -> frozenset[str]:
        """Every name a target note or a project page answers to (``norm_name`` form): basename and aliases."""
        if self._names is None:
            keys = set(self.page_keys())
            keys |= {norm_name(p.stem) for p in self.paths}
            for p in self.targets:
                keys |= self.aliases(p)
            self._names = frozenset(keys)
        return self._names

    def page_keys(self) -> set[str]:
        """Every name a project or program page answers to: basename, basename without prefix, aliases (``norm_name`` form)."""
        keys: set[str] = set()
        for page in self.pages():
            keys |= {norm_name(page.basename), norm_name(_label(page.basename, _prefixes(self.cfg)))}
            try:
                keys |= {norm_name(a) for a in page.get_list("aliases")}
            except PortfolioError:
                pass
        return keys


def _label(name: str, prefixes: tuple[str, ...]) -> str:
    for p in prefixes:
        if p and name.casefold().startswith(p.casefold()):
            return name[len(p):].strip()
    return name


def _prefixes(cfg: Config) -> tuple[str, str]:
    return cfg.project_prefix, cfg.program_prefix


def page_index(cfg: Config, *, index: VaultIndex | None = None, capped: bool = True) -> list[dict]:
    """``{name, kind, aliases, status, area, program, goal, watching_for}`` per project or program page; ``private: true``
    pages and pages in excluded folders left out, archived ones kept with their status. ``capped``: at most
    ``[interpret].index_chars`` serialised (the pack's copy; validation reads every page): Watching For lines are trimmed first
    (longest list first), then goals, then the last pages."""
    pages = index.pages() if index else collect_pages(cfg)[0]
    out: list[dict] = []
    for page in pages:
        try:
            if is_private(page) or not is_evidence_path(cfg, page.path) or page.path.stem.casefold() in PROTECTED_STEMS:
                continue
            block = project_block(cfg, page.basename) or {}
            out.append({"name": page.basename, "kind": page.get("type"), "aliases": page.get_list("aliases"),
                        "status": page.get("status"), "area": page.get("area"),
                        "program": parse_link_target(page.get("program")) or None, "goal": page.get("goal") or None,
                        "watching_for": list(block.get("watching_for", []))[:WATCHING_MAX]})
        except PortfolioError:
            continue   # an unreadable page is lint's business; resolve still names it to the user
    if not capped:
        return out
    limit = cfg.interpret.index_chars

    def size() -> int:
        return len(json.dumps(out, ensure_ascii=False))
    while size() > limit and any(p["watching_for"] for p in out):
        max(out, key=lambda p: len(p["watching_for"]))["watching_for"].pop()
    for p in reversed(out):
        if size() <= limit:
            break
        p["goal"] = None
    while out and size() > limit:
        out.pop()
    return out


def nearest_page(word: str, pages: list[dict], *, cutoff: float, margin: float = NEAR_MARGIN,
                 prefixes: tuple[str, ...] = ("Project - ", "Program - ")) -> tuple[str | None, str]:
    """``(page name, how)``: ``exact`` (the name, or the name without its prefix), ``alias``, ``near 0.80`` (the best ``difflib``
    ratio, at or above ``cutoff`` and at least ``margin`` over the runner-up), ``tie`` or ``none``."""
    key = norm_name(norm_text(word))
    if not key:
        return None, "none"
    exact = [p["name"] for p in pages if key in (norm_name(p["name"]), norm_name(_label(p["name"], prefixes)))]
    alias = [p["name"] for p in pages if key in {norm_name(a) for a in p.get("aliases") or []}]
    for hits, how in ((exact, "exact"), (alias, "alias")):
        if len(set(hits)) == 1:
            return hits[0], how
        if hits:
            return None, "tie"
    scored = []
    for p in pages:
        names = {norm_name(p["name"]), norm_name(_label(p["name"], prefixes))} | {norm_name(a) for a in p.get("aliases") or []}
        scored.append((max((difflib.SequenceMatcher(None, key, n).ratio() for n in names if n), default=0.0), p["name"]))
    scored.sort(key=lambda x: (-x[0], x[1]))
    if not scored or scored[0][0] < cutoff - EPS:
        return None, "none"
    if len(scored) > 1 and scored[0][0] - scored[1][0] < margin - EPS:
        return None, "tie"
    return scored[0][1], f"near {scored[0][0]:.2f}"


def resolve_route(cfg: Config, name: str, pages: list[dict], *, index: VaultIndex | None = None) -> str | None:
    """A hub or collection route: a live project or program page through ``nearest_page``; else a ``KB - `` hub by basename,
    by its name without the prefix (``Startups`` is ``KB - Startups``) or by alias; else a ``Categories/`` page by basename or
    alias. None when nothing matches."""
    hit, _ = nearest_page(name, pages, cutoff=cfg.interpret.nearest_cutoff, prefixes=_prefixes(cfg))
    if hit:
        status = next((p.get("status") for p in pages if p["name"] == hit), None)
        return None if status in ARCHIVED_STATUSES else hit
    key = norm_name(norm_text(name))
    if not key:
        return None
    index = index or VaultIndex(cfg)
    cats = (cfg.vault / "Categories").resolve()
    usable = [p for p in index.paths if p.stem.casefold() not in PROTECTED_STEMS and is_evidence_path(cfg, p) and not index.private(p)]
    hubs = [p for p in usable if p.stem.casefold().startswith("kb - ")]
    collections = [p for p in usable if p.resolve().parent == cats]
    for pool in (hubs, collections):
        for match in (lambda p: norm_name(p.stem) == key, lambda p: norm_name(_label(p.stem, ("KB - ",))) == key,
                      lambda p: key in index.aliases(p)):
            hits = sorted({p.stem for p in pool if match(p)})
            if len(hits) == 1:
                return hits[0]
    return None


def _words(s: str) -> list[str]:
    return WORD_RX.findall(s.casefold())


def find_note(cfg: Config, name: str, *, notes: list[str] | None = None, index: VaultIndex | None = None) -> Path | None | list[Path]:
    """A target note among ``VaultIndex.targets`` (``private: true`` notes never match): an exact case-folded basename (or,
    failing that, alias) match; else the word rule: every content word of ``name`` (three letters or more, stop words dropped)
    is a word of one task, idea, project or program basename. One path, None, or the list when two or more match. A word-rule
    match appends ``read "<name>" as <note>`` to ``notes``."""
    key = norm_name(norm_text(name))
    if not key:
        return None
    index = index or VaultIndex(cfg)
    for hits in ([p for p in index.targets if norm_name(p.stem) == key], [p for p in index.targets if key in index.aliases(p)]):
        hits = [p for p in hits if not index.private(p)]
        if len(hits) == 1:
            return hits[0]
        if hits:
            return hits
    words = [w for w in _words(name) if len(w) >= 3 and w not in STOP_WORDS]
    if not words:
        return None
    targets = set(index.targets)
    pool = index.under(cfg.triage.tasks_dir) + index.under(cfg.triage.ideas_dir) + [p.path for p in index.pages()]
    hits = list(dict.fromkeys(p for p in pool if p in targets and set(words) <= set(_words(p.stem)) and not index.private(p)))
    if len(hits) == 1:
        if notes is not None:
            notes.append(f'read "{norm_text(name)}" as {hits[0].stem}')
        return hits[0]
    return hits or None


def open_notes(cfg: Config, *, index: VaultIndex | None = None) -> list[dict]:
    """``{name, type, project}`` for every open task (not done or dropped) and idea (not promoted or dropped), ``private: true``
    and excluded folders left out; at most ``[interpret].notes_chars`` serialised, the oldest (``created``, else the file date)
    trimmed first."""
    index = index or VaultIndex(cfg)
    rows: list[tuple[str, dict]] = []
    for rel, ntype, closed in ((cfg.triage.tasks_dir, "task", ("done", "dropped")), (cfg.triage.ideas_dir, "idea", ("promoted", "dropped"))):
        for path in index.under(rel):
            if not is_evidence_path(cfg, path):
                continue
            try:
                page = Page.read(path)
                if page.get("type") != ntype or (page.get("status") or "") in closed or is_private(page):
                    continue
                created = page.get("created") or ""
                project = parse_link_target(page.get("project")) or None
            except (PortfolioError, OSError, UnicodeDecodeError):
                continue
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}.*", created):
                created = _file_date(path)
            rows.append((created, {"name": path.stem, "type": ntype, "project": project}))
    rows.sort(key=lambda r: (r[0], r[1]["name"]))
    out = [r[1] for r in rows]
    while out and len(json.dumps(out, ensure_ascii=False)) > cfg.interpret.notes_chars:
        out.pop(0)
    return out


def _file_date(path: Path) -> str:
    try:
        return dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc).date().isoformat()
    except OSError:
        return ""


def near_notes(cfg: Config, name: str, k: int = 3, *, index: VaultIndex | None = None) -> list[str]:
    """Up to ``k`` target note basenames with a ``difflib`` ratio of 0.6 or more to ``name``, best first, ties by name."""
    key = norm_text(name).casefold()
    index = index or VaultIndex(cfg)
    scored: dict[str, float] = {}
    for p in index.targets:
        r = difflib.SequenceMatcher(None, key, p.stem.casefold()).ratio()
        if r >= NEAR_NOTE_CUTOFF - EPS and not index.private(p):
            scored[p.stem] = max(r, scored.get(p.stem, 0.0))
    return [n for n, _ in sorted(scored.items(), key=lambda x: (-x[1], x[0]))[:k]]


def find_clipping_by_url(cfg: Config, url: str) -> Path | None:
    """The clipping under ``[triage].clippings_dir`` whose ``source``, ``url`` or ``source_url`` is ``url`` once both are cleaned;
    the newest by mtime when several are."""
    want = clean_url(url.strip())
    base = cfg.vault / cfg.triage.clippings_dir
    hits: list[tuple[float, Path]] = []
    if not base.is_dir():
        return None
    for path in base.rglob("*.md"):
        try:
            page = Page.read(path)
            vals = [page.get(k) for k in ("source", "url", "source_url")]
            if any(v and URL_RX.fullmatch(v.strip()) and clean_url(v.strip()) == want for v in vals):
                hits.append((path.stat().st_mtime, path))
        except (PortfolioError, OSError, UnicodeDecodeError):
            continue
    return max(hits)[1] if hits else None


# ------------------------------------------------------------------- pack ----
def _caps(cfg: Config) -> dict:
    return {"max_children": cfg.capture.max_children, "max_points": cfg.capture.max_points, "max_instructions": cfg.interpret.max_instructions,
            "max_tasks": cfg.interpret.max_tasks, "title": TITLE_MAX, "instruction": INSTRUCTION_MAX, "task": TASK_MAX,
            "remark": REMARK_MAX, "question": QUESTION_MAX, "note_name": NOTE_NAME_MAX}


def interpret_pack(cfg: Config, subject: str, body: str, attachments: list[str], *, context: dict | None = None) -> dict:
    """What the model reads for one mail: the mail, its own text and shared spans, its links, the parser's reading (a hint
    that may be wrong), the page index, the open tasks and ideas, the types with their aliases, the caps and any context."""
    index = VaultIndex(cfg)
    user, shared, _ = user_and_shared(subject, body, cfg)
    hint = parse_many(subject, body, cfg=cfg, has_attachment=bool(attachments), attachment_name=attachments[0] if attachments else None)
    return {"version": PLAN_VERSION, "mail": {"subject": subject, "body": body, "attachments": list(attachments)},
            "user_text": user, "shared": shared, "urls": mail_urls(subject, body), "hint": asdict(hint),
            "pages": page_index(cfg, index=index), "notes": open_notes(cfg, index=index),
            "types": {t: list(cfg.triage.type_aliases.get(t, [t])) for t in CAPTURE_TYPES}, "caps": _caps(cfg), "context": context}


# ------------------------------------------------------------- questions ----
def plan_subject(cap: dict) -> str:
    """The grammar line a child is stored and routed under: the type word, ``, <project>`` when one, ``: <title>``, `` #tag``
    each. A link clip's title is its link, and a link clip with no project and no tags is the link alone; an edit is
    ``Edit: <target>``."""
    if cap.get("type") == "edit":
        return f"Edit: {cap['target']}"
    url, project, tags = cap.get("url"), cap.get("project"), list(cap.get("tags") or [])
    tag_part = "".join(f" #{t}" for t in tags)
    if url and cap["type"] == "clip":
        if not project and not tags:
            return url
        title = url
    else:
        title = cap.get("title") or ""
    head = cap["type"].capitalize() + (f", {project}" if project else "")
    return f"{head}: {title}{tag_part}"


def owned_key(text: str, areas: list[str]) -> str | None:
    """The owned project key an instruction would set, or None. The key word must sit next to a value or an assignment
    (``status to paused``, ``milestone: M2``, ``area work``, ``set the program``), within one sentence."""
    area_words = "|".join(re.escape(a) for a in areas) or "personal|family|work"
    for rx in (r"\b(status_since|status|milestone|program|area)\s*(?:to\b|=|:|->)",
               rf"\b(area)\s+(?:{area_words})\b",
               r"\b(?:set|change|update|switch)\s+(?:the\s+|its\s+|[\w'-]+(?:'s)?\s+){0,2}(status_since|status|milestone|program|area)\b",
               r"\b(?:pause|archive|icebox|unpause|reactivate)\s+(?:the\s+)?(?:project|program)\b"):
        for sentence in re.split(r"[.!?;\n]", text):
            m = re.search(rx, sentence, re.I)
            if m:
                return (m.group(1) if m.lastindex else "status").lower()
    return None


def _names_page(clause: str, names: frozenset[str], rx: re.Pattern = NAMED_OBJECT_RX) -> bool:
    """A verb's object, or any run of its words, is the name of a note or page ("rename Alpha to Omega")."""
    for m in rx.finditer(clause):
        words = m.group(1).split()
        for i in range(len(words)):
            for j in range(i + 1, len(words) + 1):
                span = " ".join(words[i:j])
                if all(w.casefold() in GENERIC_WORDS or w.casefold() in TIE_STOP_WORDS for w in words[i:j]):
                    continue
                if norm_name(span) in names:
                    return True
    return False


def _clauses(text: str) -> list[str]:
    """The text split at , ; . ! ? & and the line end and at and, then, also; a one-word clause ("delete") is joined to the next."""
    out: list[str] = []
    carry = ""
    for c in CLAUSE_RX.split(text):
        c = f"{carry} {c}".strip() if carry else c.strip()
        if not c:
            continue
        if len(c.split()) == 1:
            carry = c
            continue
        out.append(c)
        carry = ""
    if carry:
        out.append(carry)
    return out


def _names_any(clause: str, names: frozenset[str]) -> bool:
    """Some run of the clause's words (up to eight) is the name of a note or page."""
    words = clause.split()
    for i in range(len(words)):
        for j in range(i + 1, min(len(words), i + 8) + 1):
            if all(w.casefold() in GENERIC_WORDS or w.casefold() in TIE_STOP_WORDS for w in words[i:j]):
                continue
            if norm_name(" ".join(words[i:j]).strip(",;:.!?\"'")) in names:
                return True
    return False


def _sets_status(clause: str, keys: frozenset[str]) -> bool:
    """A status value right after a project's name: "mark Alpha completed", "set Alpha to paused", "Alpha status paused";
    never a noun elsewhere ("add status update to Alpha", "complete guide for Alpha")."""
    spans = list(re.finditer(r"\S+", clause))
    for i in range(len(spans)):
        for j in range(i, min(len(spans), i + 8)):
            name = " ".join(sp.group(0) for sp in spans[i:j + 1]).strip(",;:.!?\"'")
            if norm_name(name) in keys and STATUS_VALUE_RX.match(clause[spans[j].end():]):
                return True
    return False


def _safe_clause(clause: str, create: bool = False) -> bool:
    """A clause acts only through a non-destructive verb (create, start, make or new too when the instruction creates a note),
    or is a remark opening with "it's", "worth", …"""
    words = [w.casefold() for w in re.findall(r"[^\W_]+(?:'[^\W_]+)?", clause)]
    while words and words[0] in FILLERS:
        words.pop(0)
    if not words:
        return True
    if words[0] == "mark":
        return bool(SAFE_DONE_RX.search(clause))
    if words[0].startswith("writ") and WRITE_OVER_RX.search(clause):   # "write over Widget checklist"
        return False
    if words[0] in MODIFIERS or words[:2] == ["focus", "on"]:
        return True
    return words[0] in SAFE_VERBS or words[0] in OPENERS or (create and words[0] in CREATE_VERBS)


def destructive(text: str, has_note: bool, names: frozenset[str] = frozenset(), *, create: bool = False) -> bool:
    """A page-level delete, remove, rename, move, overwrite, wipe, clear, empty, replace, purge or discard, read clause by
    clause (split at , ; . ! ? and, then, also): the verb's object is a page word within three words, the verb points at
    ``it``/``this``, the object names a note or page in ``names``, or, with a target note named, any such verb. A clause that
    opens "move/put/file this to/under/into/in" is routing: only what follows that opening is read. The whole text, with
    every routing opening taken out, is read too, so a split ("delete, and then also the Widget note") hides no object.
    Then the safe-verb gate: a clause that names a note or page asks when a destructive word is anywhere in it; it, and every
    clause of an instruction with a target note, asks unless it opens with a non-destructive verb (add, append, summarize, …),
    a modifier ("focus on", "for", "mainly") or a remark ("it's", "worth"). Read after ``fold_text``."""
    text = fold_text(text)
    whole = CLAUSE_RX.sub(" ", ROUTING_ANY_RX.sub(" ", text))
    for k, clause in enumerate([whole, *_clauses(text)]):
        m = ROUTING_RX.match(clause)
        if m:
            clause = clause[m.end():]
        if not clause.strip():
            continue
        if (DESTRUCTIVE_RX.search(clause) or DESTRUCTIVE_TARGET_RX.search(clause) or (has_note and NOTE_DESTRUCTIVE_RX.search(clause))
                or (names and _names_page(clause, names))):
            return True
        naming = bool(names) and _names_any(clause, names)
        if naming and NOTE_DESTRUCTIVE_RX.search(clause):   # "the Widget checklist should be deleted", "… after wiping everything"
            return True
        if k and not m and (has_note or naming) and not _safe_clause(clause, create):
            return True
    return False


def ask_for(cap: dict, cfg: Config, *, index: VaultIndex | None = None) -> str | None:
    """The code question for a validated capture, or None: Q4 (an instruction that sets a project's owned key or names a project
    with a status verb, or one ``destructive`` reads as deleting, renaming, moving or overwriting a page, read from its text
    and its ``from``, whatever ``create`` says), Q3
    (two notes match), Q1 (no such note) and Q2 (a to-do no page takes), in that order."""
    index = index or VaultIndex(cfg)
    page_keys, names = index.page_keys(), index.names()
    for ins in cap.get("instructions") or []:
        text, said = ins["text"], ins.get("from") or ""
        note = ins.get("note")
        keys = frozenset(page_keys)
        clauses = [ROUTING_ANY_RX.sub(" ", c) for t in (text, said) for c in _clauses(fold_text(t))]   # "archive this under alpha" is routing
        key = owned_key(fold_text(text), cfg.areas) or owned_key(fold_text(said), cfg.areas)
        # "archive Alpha", "pause Beta", "mark Alpha completed", or an owned key in a clause that names a project
        named_status = any(_names_page(c, keys, STATUS_OBJECT_RX) or _sets_status(c, keys) for c in clauses)
        if named_status or key:   # whatever note the instruction targets
            return (f'"{text}" would change a project\'s {key or "status"}, which only a weekly decision line changes. '
                    "Reply with another instruction, or drop.")
        create = bool(ins.get("create"))
        if destructive(text, bool(note), names, create=create) or destructive(said, bool(note), names, create=create):
            return f'"{text}" would delete or rename a page, which I only do when you do it by hand. Reply with another instruction, or drop.'
    for ins in cap.get("instructions") or []:
        name = ins.get("note")
        if not name or ins.get("create"):
            continue
        hit = None if ins.get("unmatched") else find_note(cfg, name, index=index)
        if isinstance(hit, list):
            names = sorted(p.stem for p in hit)
            count = "Two" if len(names) == 2 else "Several"
            return f'Which note do you mean by "{norm_text(name)}"? {count} match: {", ".join(names)}.'
        if hit is None:
            first = f'There is no note called "{norm_text(name)}".'
            if cap.get("existing"):
                first += f" The link is already clipped as {cap['existing']}."
            near = near_notes(cfg, name, index=index)
            if near:
                first += f" Closest: {', '.join(near)}."
            title = norm_text(name)
            title = title[:1].upper() + title[1:]
            link = (cap.get("routes") or [None])[0] or cap.get("project")
            where = f", linked to {link}" if link else ""
            if not creatable(title, index):
                return f"{first}\nReply with the note to add it to; or drop."
            return f'{first}\nReply with the note to add it to, or "create it" to start a note called {title} in Notes{where}; or drop.'
    if cap.get("type") == "todo" and not cap.get("project"):
        return "Which project is this to-do for? Reply with its name."
    return None


def creatable(name: str, index: VaultIndex) -> bool:
    """A new note's name: safe characters, one line, not an agent file's and not the name or alias of any note in the vault."""
    key = norm_name(name)
    if not key or len(name) > NOTE_NAME_MAX or CONTROL_RX.search(name) or CREATE_BAD_RX.search(name) or key.startswith("."):
        return False
    if key in PROTECTED_STEMS:
        return False
    return not any(norm_name(p.stem) == key or key in index.aliases(p) for p in index.paths)


# ------------------------------------------------------------ validation ----
def _content_words(s: str) -> list[str]:
    return [w for w in _words(strip_links(s)) if len(w) >= 3 and w not in TIE_STOP_WORDS]


def _stem(w: str) -> str:
    """A word's inflectional stem: at most two suffixes off (s, es, ed, ing, er, ly, ize, ise, ation, …), then a final e or y
    and a doubled last consonant; never shorter than three letters. Buys, buying and buyer share "buy"; summarize, summary
    and summaries share "summar"; delegate and delete, wireless and wire, transcript and transfer stay apart."""
    w = w.casefold().replace("’", "'")
    if w.endswith("'s"):
        w = w[:-2]
    for _ in range(2):
        for suf in SUFFIXES:
            if w.endswith(suf) and len(w) - len(suf) >= 3 and not (suf == "s" and w.endswith(("ss", "us", "is"))):
                w = w[:-len(suf)]
                break
        else:
            break
    if len(w) > 3 and w[-1] in "ey":
        w = w[:-1]
    if len(w) > 3 and w[-1] == w[-2] and w[-1] not in "aeiou":
        w = w[:-1]
    return w


def _same_word(a: str, b: str) -> bool:
    """Two words agree when their inflectional stems are equal."""
    return _stem(a) == _stem(b)


VERB_STEMS = frozenset(_stem(v) for v in ACTION_VERBS)


def _is_verb(w: str) -> bool:
    return _stem(w) in VERB_STEMS


def _generic(w: str) -> bool:
    """One of the generic object words, as written or in the plural: "summary" is, "summarize" is not."""
    w = w.casefold()
    return w in GENERIC_WORDS or (w.endswith("s") and w[:-1] in GENERIC_WORDS)


class _Check:
    """One plan check: the mail's texts, the vault's pages and notes, the reasons to refuse and what was dropped."""

    def __init__(self, cfg: Config, mail: dict):
        self.cfg = cfg
        self.subject, self.body = mail["subject"], mail["body"]
        self.attachments = list(mail["attachments"])
        self.user_lines, _, self.fwd = mail_parts(self.subject, self.body, cfg)
        self.user = "\n".join(self.user_lines)
        self.whole_lines = {norm_text(BULLET_RX.sub("", strip_links(ln), count=1)).casefold() for ln in self.user_lines} - {""}
        self.whole_lines |= {norm_text(seg).casefold() for ln in self.user_lines for seg in SEGMENT_RX.split(strip_links(ln))} - {""}
        self.prose = any(_words(strip_links(ln)) for ln in self.user_lines)
        self.mail_text = f"{self.subject}\n{self.body}"
        self.urls = mail_urls(self.subject, self.body)
        self.index = VaultIndex(cfg)
        self.pages, self.findings = collect_pages(cfg)
        self.page_dicts = page_index(cfg, index=self.index, capped=False)
        self.reasons: list[str] = []
        self.dropped: list[dict] = []
        self.aliases = {w.casefold(): t for t, words in cfg.triage.type_aliases.items() for w in [t, *words]}

    def refuse(self, reason: str) -> None:
        self.reasons.append(reason)

    def where_from(self, where: str, frm) -> str | None:
        """The class of a cited fragment, or None (and a refusal) when it is empty or not in the mail."""
        if not isinstance(frm, str) or not norm_text(frm):
            self.refuse(f"{where}: empty from")
            return None
        cls = classify_from(frm, self.user, self.mail_text, self.fwd)
        if cls == "absent":
            self.refuse(f"{where}: from not in the mail: {norm_text(frm)[:80]!r}")
            return None
        return cls

    def own_words(self, where: str, what: str, frm, text: str | None = None, also: str = "") -> bool:
        """An instruction, task, remark or question: its ``from`` must be the user's own words (else it is dropped as shared), a
        whole line of them or at least three words, never a bare link; every content word of its text must be the user's (by
        stem; ``also`` adds the matched note's name), every action verb in it must be in that ``from``, a few generic object
        words (article, post, summary, …) may be added, and any link in it must be the mail's (else the plan is refused)."""
        cls = self.where_from(where, frm)
        if cls is None:
            return False
        if cls != "user":
            self.dropped.append({"what": f'{what} "{norm_text(frm)[:120]}"', "why": "from shared content"})
            return False
        bare = norm_text(BULLET_RX.sub("", strip_links(frm), count=1)).strip(" ,:;.!?")
        if not _words(bare) or (len(_words(bare)) < MIN_CITE_WORDS and not self.segment(bare)):
            self.refuse(f"{where}: from must be a whole line or segment of the user's, or at least {MIN_CITE_WORDS} words, got {norm_text(frm)[:80]!r}")
            return False
        if text is None:
            return True
        for m in URL_RX.finditer(text):
            u = clean_url(m.group(0))
            if u not in self.urls:
                self.refuse(f"{where}: link not in the mail: {u}")
                return False
        for m in HOST_PATH_RX.finditer(URL_RX.sub(" ", text)):   # a link written without its scheme: the user's, as written
            if not verbatim_in(m.group(0), self.user):
                self.refuse(f"{where}: link not in the user's text: {m.group(0)[:80]}")
                return False
        if norm_text(text).casefold() != norm_text(frm).casefold():
            said = {_stem(w) for w in _content_words(frm)}
            named = {_stem(w) for w in _content_words(also)}
            own = said | named | {_stem(w) for w in _content_words(self.user)}
            loose = [w for w in _content_words(text) if not _generic(w) and _stem(w) not in ((said | named) if _is_verb(w) else own)]
            if loose:
                self.refuse(f"{where}: text not tied to its from (not in it: {', '.join(loose[:5])})")
                return False
        return True

    def segment(self, bare: str) -> bool:
        """A short cite is a whole line or a whole segment (split at , : ; . ! ? or the line end) of the user's, or the opening of
        one when it starts with an action verb ("summarize this" in "summarize this and put it under beta")."""
        key = bare.casefold()
        if key in self.whole_lines:
            return True
        words = _words(key)
        return bool(words) and _is_verb(words[0]) and any(seg == key or seg.startswith(key + " ") for seg in self.whole_lines)

    def question(self, where: str, q) -> str | None:
        """A model question: null, or ``{"text", "from"}`` with ``from`` the user's own words; never on a mail with no words of the
        user's beyond links."""
        if q is None:
            return None
        if not isinstance(q, dict) or set(q) != {"text", "from"} or not isinstance(q["text"], str) or not q["text"].strip():
            self.refuse(f"{where}: a question must be null or an object with text and from")
            return None
        text = q["text"]
        if len(text.strip()) > QUESTION_MAX or "\n" in text.strip() or "\r" in text or "[[" in text or URL_RX.search(text):
            self.refuse(f"{where}: a question is one line of at most {QUESTION_MAX} characters with no link and no '[['")
            return None
        if not self.own_words(where, "question", q["from"]):
            return None   # a question cited from shared content is dropped, not the plan
        if not self.prose:
            self.refuse(f"{where}: no question on a mail with no words of the user's")
            return None
        return text.strip()

    def text(self, where: str, value, limit: int, *, empty_ok: bool = False) -> str | None:
        if not isinstance(value, str) or (not value.strip() and not empty_ok):
            self.refuse(f"{where}: text must be a non-empty string")
            return None
        if len(value.strip()) > limit:
            self.refuse(f"{where}: text over {limit} characters")
            return None
        return value.strip()

    def items(self, where: str, value, limit: int) -> list:
        if value is None:
            return []
        if not isinstance(value, list):
            self.refuse(f"{where} must be a list")
            return []
        if len(value) > limit:
            self.refuse(f"{where}: {len(value)} over the limit of {limit}")
            return []
        return value

    def strings(self, where: str, value) -> list[str]:
        vals = self.items(where, value, 50)
        if not all(isinstance(v, str) for v in vals):
            self.refuse(f"{where} must be a list of strings")
            return []
        return [v.strip() for v in vals if v.strip()]

    def title(self, where: str, raw, ctype: str, url: str | None) -> str | None:
        """A title for the grammar line: one line, no ``#tag``, ``[[``, ``]]``, ``|`` or link; what it reads as is checked by
        ``routes_back``. A link clip's title is not part of its line, so only its length is checked."""
        title = self.text(f"{where} title", raw or "", TITLE_MAX, empty_ok=True)
        if title is None:
            return None
        title = " ".join(title.split())
        if url and ctype == "clip":
            return title   # a link clip's line is its link; the title only rides along as a hint
        if TAG_RX.search(title) or re.search(r"\[\[|\]\]|\|", title) or URL_RX.search(title):
            self.refuse(f"{where}: a title may not hold a #tag, '[[', ']]', '|' or a link: {title[:80]!r}")
            return None
        return title

    def project(self, name: str, notes: list[str]) -> str | None:
        label = _label(name, _prefixes(self.cfg))
        r = resolve(name, self.cfg, (self.pages, self.findings))
        if r.page and r.page not in {p["name"] for p in self.page_dicts}:
            notes.append(f"project '{norm_text(name)}' not used: the page is private or excluded")
            return None
        if r.page:
            return r.page
        if r.kind == "area":
            notes.append(f"'{norm_text(name)}' is an area, not a project")
            return None
        if r.error_code in ("archived_target", "completed_target"):
            notes.append(f"{label} is {'archived' if r.error_code == 'archived_target' else 'completed'}")
            return None
        if r.error_code != "unknown_scope":
            notes.append(f"project '{norm_text(name)}' not used: {r.error}")
            return None
        hit, how = nearest_page(name, self.page_dicts, cutoff=self.cfg.interpret.nearest_cutoff, prefixes=_prefixes(self.cfg))
        if hit is None:
            notes.append(f"no project called {norm_text(name)}")
            return None
        status = next((p.get("status") for p in self.page_dicts if p["name"] == hit), None)
        if status in ARCHIVED_STATUSES:
            notes.append(f"{_label(hit, _prefixes(self.cfg))} is {status}")
            return None
        if how.startswith("near"):
            notes.append(f"project '{norm_text(name)}' read as {_label(hit, _prefixes(self.cfg))}")
        return hit

    def instruction(self, w: str, ins, notes: list[str]) -> dict | None:
        if not isinstance(ins, dict) or set(ins) - INSTRUCTION_KEYS:
            self.refuse(f"{w} must be an object with text, note, create and from")
            return None
        text = self.text(w, ins.get("text"), INSTRUCTION_MAX)
        note, create = ins.get("note"), ins.get("create", False)
        if text is None:
            return None
        if (note is not None and (not isinstance(note, str) or not note.strip())) or not isinstance(create, bool):
            self.refuse(f"{w}: note must be a name or null, create true or false")
            return None
        if note is not None and (len(note.strip()) > NOTE_NAME_MAX or CONTROL_RX.search(note)
                                 or (create and CREATE_BAD_RX.search(note))):
            self.refuse(f"{w}: a note name is one line of at most {NOTE_NAME_MAX} characters"
                        + (", and a new note's name holds no / \\ .. # | ( ) [ ]" if create else ""))
            return None
        if create and not note:
            self.refuse(f"{w}: create needs the new note's name")
            return None
        frm = ins.get("from")
        said = {_stem(x) for x in _content_words(frm)} if isinstance(frm, str) else set()
        named = [_stem(x) for x in _content_words(note or "") if not _generic(x) and x not in STOP_WORDS]
        if note and not named:   # a short or generic name ("Q4", "AI"): its words as written must be the user's
            spoken = {x.casefold() for x in _words(frm)} if isinstance(frm, str) else set()
            unmatched = not _words(note) or not all(x.casefold() in spoken for x in _words(note))
            whole = not unmatched
        else:
            unmatched = bool(note) and not any(x in said for x in named)
            whole = all(x in said for x in named)
        also = ""
        if note and not create and not unmatched:   # a reworded text may use the full name of the vault note the user named
            hit = find_note(self.cfg, note, index=self.index)
            also = hit.stem if isinstance(hit, Path) else ""
        if not self.own_words(w, "instruction", frm, text, also=also):
            return None
        if create and (unmatched or not whole):
            self.refuse(f"{w}: a new note's name must be words the user wrote, got {norm_text(note)!r}")
            return None
        if create and not CREATE_VERB_RX.search(ins["from"]):
            self.refuse(f"{w}: create needs the user to say create, start, make or new")
            return None
        if create and not creatable(note, self.index):
            self.refuse(f"{w}: {norm_text(note)!r} cannot be a new note's name (an agent file, or a note already called that)")
            return None
        if note and not create and not unmatched:
            hit = find_note(self.cfg, note, notes=notes, index=self.index)
            note = hit.stem if isinstance(hit, Path) else note
        out = {"text": text, "note": norm_text(note) if note else None, "create": create, "from": norm_text(ins["from"])}
        if unmatched:
            out["unmatched"] = True   # the user never named this note: asked about (Q1), never guessed
        return out

    def capture(self, n: int, raw) -> dict | None:
        where = f"capture {n}"
        if not isinstance(raw, dict):
            self.refuse(f"{where} is not an object")
            return None
        unknown = set(raw) - CAPTURE_KEYS
        if unknown:
            self.refuse(f"{where} has unknown keys: {', '.join(sorted(unknown))}")
            return None
        ctype = self.aliases.get(raw["type"].strip().casefold()) if isinstance(raw.get("type"), str) else None
        if ctype is None:
            self.refuse(f"{where}: unknown type {raw.get('type')!r}")
            return None
        cls = self.where_from(where, raw.get("from"))
        if cls is None:
            return None
        if cls != "user" and ctype not in FILED_FROM_SHARED:
            self.dropped.append({"what": f'capture "{norm_text(raw["from"])[:120]}"', "why": "from shared content"})
            return None
        notes: list[str] = []
        url = raw.get("url")
        if url is not None:
            if not isinstance(url, str) or not URL_RX.fullmatch(url.strip()) or not is_link(clean_url(url.strip())):
                self.refuse(f"{where}: url must be a link or null")
                return None
            url = clean_url(url.strip())
            if url not in self.urls:
                self.refuse(f"url not in the mail: {url}")
                return None
        title = self.title(where, raw.get("title"), ctype, url)
        if title is None:
            return None
        attachments = self.strings(f"{where} attachments", raw.get("attachments"))
        for a in attachments:
            if a not in self.attachments:
                self.refuse(f"{where}: attachment not in the mail: {a!r}")
        if not title and not url:
            if attachments:
                title = attachments[0]
            else:
                self.refuse(f"{where}: a capture without a link needs a title")
                return None
        projects: list[str] = []
        for name in self.strings(f"{where} projects", raw.get("projects")):
            hit = self.project(name, notes)
            if hit and hit not in projects:
                projects.append(hit)
        routes: list[str] = []
        for name in self.strings(f"{where} routes", raw.get("routes")):
            hit = resolve_route(self.cfg, name, self.page_dicts, index=self.index)
            if hit is None:
                notes.append(f"no page called {norm_text(name)}")
            elif hit not in routes:
                routes.append(hit)
        tags: list[str] = []
        for t in self.strings(f"{where} tags", raw.get("tags")):
            t = t.lstrip("#")
            if not TAG_NAME_RX.fullmatch(t):
                notes.append(f"'{t}' is not a tag")
            elif t not in tags:
                tags.append(t)
        instructions = [x for x in (self.instruction(f"{where} instruction {i}", ins, notes) for i, ins in
                                    enumerate(self.items(f"{where} instructions", raw.get("instructions"), self.cfg.interpret.max_instructions), 1)) if x]
        tasks = []
        for i, task in enumerate(self.items(f"{where} tasks", raw.get("tasks"), self.cfg.interpret.max_tasks), 1):
            w = f"{where} task {i}"
            if not isinstance(task, dict) or set(task) - {"text", "from"}:
                self.refuse(f"{w} must be an object with text and from")
                continue
            text = self.text(w, task.get("text"), TASK_MAX)
            if text is not None and self.own_words(w, "task", task.get("from"), text):
                tasks.append({"text": text})
        remarks = []
        for i, rem in enumerate(self.items(f"{where} remarks", raw.get("remarks"), self.cfg.capture.max_points), 1):
            w = f"{where} remark {i}"
            if not isinstance(rem, dict) or set(rem) - {"text", "from"}:
                self.refuse(f"{w} must be an object with text and from")
                continue
            text = self.text(w, rem.get("text"), REMARK_MAX)
            if text is None:
                continue
            if norm_text(text) != norm_text(rem.get("from") if isinstance(rem.get("from"), str) else ""):
                self.refuse(f"{w}: a remark's text must be its from, verbatim")
                continue
            if self.own_words(w, "remark", rem.get("from")):
                remarks.append({"text": text})
        content = []
        for i, part in enumerate(self.items(f"{where} content", raw.get("content"), self.cfg.capture.max_points), 1):
            w = f"{where} content {i}"
            if not isinstance(part, dict) or set(part) != {"from"} or not isinstance(part["from"], str) or not norm_text(part["from"]):
                self.refuse(f"{w} must be an object with a from")
                continue
            if self.where_from(w, part["from"]) is not None:
                content.append({"text": part["from"].strip()})
        ask = self.question(f"{where} ask", raw.get("ask"))
        cap = {"type": ctype, "url": url, "title": title, "title_hint": title if url and ctype == "clip" else None,
               "projects": projects, "project": projects[0] if projects else None, "routes": routes, "tags": tags,
               "attachments": attachments, "from": raw["from"].strip(), "instructions": instructions, "tasks": tasks,
               "remarks": remarks, "content": content, "existing": None, "notes": notes, "ask": ask}
        if url:
            hit = find_clipping_by_url(self.cfg, url)
            cap["existing"] = hit.stem if hit else None
        cap["subject"] = plan_subject(cap)
        if not self.routes_back(where, cap):
            return None
        code_ask = ask_for(cap, self.cfg, index=self.index)
        if code_ask:
            cap["ask"] = code_ask
        return cap

    def routes_back(self, where: str, cap: dict) -> bool:
        """The stored grammar line must route to exactly the validated type, link, tags and project."""
        att = cap["attachments"][0] if cap["attachments"] else None
        r = route(cap["subject"], "", self.cfg, has_attachment=att is not None, attachment_name=att)
        project = resolve(r.scope, self.cfg, (self.pages, self.findings)).page if r.scope else None
        url = cap["url"] if cap["url"] and cap["url"] in cap["subject"] else None
        dictated = _pull_tags(HASHTAG_WORD_RX.sub("#", cap["title"]))[1] if not (cap["url"] and cap["type"] == "clip") else []
        got, want = (r.type, r.url, set(r.tags), project), (cap["type"], url, set(cap["tags"]) | set(dictated), cap["project"])
        if got != want:
            self.refuse(f"{where}: the line {cap['subject']!r} reads back as {got}, not {want}")
            return False
        expected = ((r.held_code == CLIP_EMPTY and cap["type"] == "clip" and not cap["url"])   # a body clip: the body is not on the line
                    or (r.held_code == TODO_TARGET and cap["type"] == "todo" and not cap["project"]))   # asked about (Q2)
        if r.held_code and not expected:
            self.refuse(f"{where}: the line {cap['subject']!r} would be held ({r.held_code})")
            return False
        return True


def check_plan(pack: dict, answer: dict, cfg: Config) -> dict:
    """The validated plan, or ``PlanError`` with every reason. Elements cited only from shared content are dropped and listed
    in ``dropped``; captures over ``[capture].max_children`` are counted in ``overflow``."""
    mail = pack.get("mail") if isinstance(pack, dict) else None
    if (not isinstance(mail, dict) or not isinstance(mail.get("subject"), str) or not isinstance(mail.get("body"), str)
            or not isinstance(mail.get("attachments"), list) or not all(isinstance(a, str) for a in mail["attachments"])):
        raise PortfolioError(9, "the pack has no mail with subject, body and attachments")
    if not isinstance(answer, dict):
        raise PlanError(["the answer is not an object"])
    if set(answer) != PLAN_KEYS:
        extra, missing = sorted(set(answer) - PLAN_KEYS), sorted(PLAN_KEYS - set(answer))
        raise PlanError([f"the plan's keys must be exactly {', '.join(sorted(PLAN_KEYS))}"
                         + (f"; unknown: {', '.join(extra)}" if extra else "") + (f"; missing: {', '.join(missing)}" if missing else "")])
    if isinstance(answer["version"], bool) or answer["version"] != PLAN_VERSION:
        raise PlanError([f"plan version must be {PLAN_VERSION}, got {answer['version']!r}"])
    if not isinstance(answer["captures"], list) or not isinstance(answer["edits"], list):
        raise PlanError(["captures and edits must be lists"])
    if answer["edits"]:
        raise PlanError(["edits are not read yet; the list must be empty"])
    chk = _Check(cfg, mail)
    question = chk.question("question", answer["question"])
    captures = [c for c in (chk.capture(n, raw) for n, raw in enumerate(answer["captures"], 1)) if c is not None]
    if chk.reasons:
        raise PlanError(chk.reasons)
    limit = cfg.capture.max_children
    overflow = max(0, len(captures) - limit)
    captures = captures[:limit]
    for n, c in enumerate(captures, 1):
        c["n"] = n
    return {"version": PLAN_VERSION, "source": "model", "captures": captures, "edits": [], "question": question,
            "overflow": overflow, "dropped": chk.dropped}

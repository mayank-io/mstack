#!/usr/bin/env python3
"""The capture interpreter's code side: the pack a model reads, and the validator that bounds the plan it answers with.

A model reads a whole captured mail and answers with a plan (captures, each with instructions, tasks, remarks and shared
content; edits; a question). This module builds what the model reads (``interpret_pack``: the mail split into the user's own
text and shared content, its links, the parser's reading as a hint, the project and program pages, the open tasks and ideas)
and checks what it answers (``check_plan``): every type known, every link in the mail, every claimed fact cited verbatim from
the mail, instructions, tasks and remarks only from the user's own text, projects resolved exactly or to a clearly nearest
page, target notes resolved exactly or asked about, destructive instructions asked about, counts and lengths capped. The call
to the model is the caller's; nothing here runs a model, and nothing here writes.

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

sys.path.insert(0, str(Path(__file__).resolve().parent))   # sibling modules, also under python -I / -P

from portfolio_core import CAPTURE_TYPES, Config, Page, PortfolioError, norm_name, parse_link_target  # noqa: E402
from portfolio_ideas import is_private, project_block  # noqa: E402
from portfolio_report import collect_pages  # noqa: E402
from triage import (  # noqa: E402
    IMAGE_LINE_RX, PREFIX_RX, URL_RX, _body_lines, _card_url, clean_body, clean_url, link_cards, parse_many, resolve,
)

PLAN_VERSION = 1
PLAN_KEYS = frozenset({"version", "captures", "edits", "question"})
CAPTURE_KEYS = frozenset({"type", "url", "title", "projects", "routes", "tags", "attachments", "from", "instructions", "tasks",
                          "remarks", "content", "ask"})
INSTRUCTION_KEYS = frozenset({"text", "note", "create", "from"})
TITLE_MAX = 200
INSTRUCTION_MAX = 300
TASK_MAX = 300
REMARK_MAX = 2000
QUESTION_MAX = 300
WATCHING_MAX = 5
NEAR_NOTE_CUTOFF = 0.6
NEAR_MARGIN = 0.05
EPS = 1e-9   # difflib ratios are exact fractions; this keeps an inclusive threshold inclusive in floating point
STOP_WORDS = frozenset({"task", "note", "idea", "page", "the", "my", "this", "that"})
QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})
TAG_NAME_RX = re.compile(r"[A-Za-z][\w/-]*")
WORD_RX = re.compile(r"[^\W_]+")
DESTRUCTIVE_RX = re.compile(r"\b(?:delet(?:e|es|ed|ing)|remov(?:e|es|ed|ing)|renam(?:e|es|ed|ing)|mov(?:e|es|ed|ing)|overwrit(?:e|es|ing)|"
                            r"overwritten|eras(?:e|es|ed|ing)|trash(?:es|ed|ing)?)\b", re.I)
PAGE_WORD_RX = re.compile(r"\b(?:page|note|file|task|idea|project|program|clipping|hub|lesson)s?\b", re.I)
OWNED_RX = re.compile(r"\b(?:set|change|update|mark|switch|make)\b.*?\b(status_since|status|milestone|program|area)\b", re.I | re.S)
ARCHIVED_STATUSES = ("archived", "completed")


class PlanError(PortfolioError):
    """The plan was refused; ``reasons`` lists every problem found, the first is what a log line shows."""

    def __init__(self, reasons: list[str]):
        super().__init__(8, "; ".join(reasons) or "plan refused")
        self.reasons = list(reasons) or ["plan refused"]


# ------------------------------------------------------------------- text ----
def norm_text(s: str) -> str:
    """NFC, curly quotes straightened, whitespace runs collapsed to one space, stripped."""
    return " ".join(unicodedata.normalize("NFC", s or "").translate(QUOTES).split())


def verbatim_in(fragment: str, text: str) -> bool:
    """The fragment, normalised, is a substring of the normalised text; an empty fragment never is."""
    frag = norm_text(fragment)
    return bool(frag) and frag in norm_text(text)


def classify_from(fragment: str, user_text: str, mail_text: str, fwd_subject: str | None) -> Literal["user", "subject", "shared", "absent"]:
    """Where a cited fragment lies: the user's own text, the forwarded subject only, shared content only, or nowhere."""
    if not norm_text(fragment):
        return "absent"
    if verbatim_in(fragment, user_text):
        return "user"
    if fwd_subject and verbatim_in(fragment, fwd_subject):
        return "subject"
    return "shared" if verbatim_in(fragment, mail_text) else "absent"


def mail_urls(subject: str, body: str) -> list[str]:
    """``clean_url`` of every link in the subject and body, in order, each once."""
    out: list[str] = []
    for m in URL_RX.finditer(f"{subject or ''}\n{body or ''}"):
        u = clean_url(m.group(0))
        if u and u not in out:
            out.append(u)
    return out


def user_and_shared(subject: str, body: str, cfg: Config) -> tuple[str, list[str], str | None]:
    """The user's own text, the shared spans and the forwarded subject (or None).

    Shared: the card around a shared link (from the nearest ``[image: …]`` line above the card's first copy of the link, else
    that copy, down to its host line; the links themselves stay the user's), the forwarded block, quoted lines with their
    header, and the signature. The subject is the user's unless it carries a ``Fwd:`` prefix: then the text after the prefix
    is the forwarded mail's subject."""
    aliases = cfg.triage.type_aliases
    forwarded = bool(re.match(r"\s*fwd?\s*:", subject or "", re.I))
    fwd_subject = None
    if forwarded:
        rest = subject or ""
        while True:
            stripped = PREFIX_RX.sub("", rest, count=1)
            if stripped == rest:
                break
            rest = stripped
        fwd_subject = rest.strip() or None
    lines, drop, cards = link_cards(body or "", aliases)
    card_idx: set[int] = set()
    shared: list[str] = []
    for start, first, host in cards:
        img = next((m for m in range(first - 1, start - 1, -1) if IMAGE_LINE_RX.match(lines[m].strip())), None)
        span = [m for m in range(first if img is None else img, host + 1) if not _card_url(lines[m])]
        card_idx.update(span)
        text = "\n".join(lines[m] for m in span).strip()
        if text:
            shared.append(text)
    rest_body = "\n".join(ln for k, ln in enumerate(lines) if k not in card_idx and k not in drop)
    kept, _ = _body_lines(rest_body, aliases, forwarded_subject=forwarded, signoff=False)
    cleaned = clean_body(rest_body, signature=False).split("\n")
    j, run, runs = 0, [], []
    for ln in cleaned:   # kept is a subsequence of cleaned: what it skips is quoted, forwarded or signature text
        if j < len(kept) and ln == kept[j]:
            j += 1
            if run:
                runs.append(run)
                run = []
        else:
            run.append(ln)
    if run:
        runs.append(run)
    shared += [t for t in ("\n".join(r).strip() for r in runs) if t]
    user = "\n".join(([subject.strip()] if subject and subject.strip() and not forwarded else []) + kept).strip()
    return user, shared, fwd_subject


# ------------------------------------------------------------------ vault ----
class VaultIndex:
    """Every ``.md`` note outside hidden folders, symlinked folders and the weekly dir, read once per check; aliases on demand."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        root = cfg.vault
        weekly = (cfg.vault / cfg.weekly.weekly_dir).resolve()
        self.paths: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            base = Path(dirpath)
            dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and not (base / d).is_symlink()
                                 and not (base / d).resolve().is_relative_to(weekly))
            self.paths += [base / f for f in sorted(filenames) if f.endswith(".md") and not f.startswith(".")]
        self._aliases: dict[Path, frozenset[str]] = {}
        self._pages: list[Page] | None = None

    def aliases(self, path: Path) -> frozenset[str]:
        if path not in self._aliases:
            try:
                self._aliases[path] = frozenset(norm_name(a) for a in Page.read(path).get_list("aliases"))
            except (PortfolioError, OSError, UnicodeDecodeError):
                self._aliases[path] = frozenset()
        return self._aliases[path]

    def pages(self) -> list[Page]:
        if self._pages is None:
            self._pages = collect_pages(self.cfg)[0]
        return self._pages

    def under(self, rel: str) -> list[Path]:
        base = (self.cfg.vault / rel).resolve()
        return [p for p in self.paths if p.resolve().is_relative_to(base)]


def _label(name: str, prefixes: tuple[str, ...]) -> str:
    for p in prefixes:
        if p and name.casefold().startswith(p.casefold()):
            return name[len(p):].strip()
    return name


def _prefixes(cfg: Config) -> tuple[str, str]:
    return cfg.project_prefix, cfg.program_prefix


def page_index(cfg: Config, *, index: VaultIndex | None = None) -> list[dict]:
    """``{name, kind, aliases, status, area, program, goal, watching_for}`` per project or program page; ``private: true``
    pages left out, archived ones kept with their status. At most ``[interpret].index_chars`` serialised: Watching For lines
    are trimmed first (longest list first), then goals, then the last pages."""
    pages = index.pages() if index else collect_pages(cfg)[0]
    out: list[dict] = []
    for page in pages:
        try:
            if is_private(page):
                continue
            block = project_block(cfg, page.basename) or {}
            out.append({"name": page.basename, "kind": page.get("type"), "aliases": page.get_list("aliases"),
                        "status": page.get("status"), "area": page.get("area"),
                        "program": parse_link_target(page.get("program")) or None, "goal": page.get("goal") or None,
                        "watching_for": list(block.get("watching_for", []))[:WATCHING_MAX]})
        except PortfolioError:
            continue   # an unreadable page is lint's business; resolve still names it to the user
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
        scored.append((max(difflib.SequenceMatcher(None, key, n).ratio() for n in names if n), p["name"]))
    scored.sort(key=lambda x: (-x[0], x[1]))
    if not scored or scored[0][0] < cutoff - EPS:
        return None, "none"
    if len(scored) > 1 and scored[0][0] - scored[1][0] < margin - EPS:
        return None, "tie"
    return scored[0][1], f"near {scored[0][0]:.2f}"


def resolve_route(cfg: Config, name: str, pages: list[dict], *, index: VaultIndex | None = None) -> str | None:
    """A hub or collection route: a live project or program page through ``nearest_page``, else an exact case-folded basename
    among ``KB - `` notes and ``Categories/`` pages; None when nothing matches."""
    hit, _ = nearest_page(name, pages, cutoff=cfg.interpret.nearest_cutoff, prefixes=_prefixes(cfg))
    if hit:
        status = next((p.get("status") for p in pages if p["name"] == hit), None)
        return None if status in ARCHIVED_STATUSES else hit
    key = norm_name(name)
    index = index or VaultIndex(cfg)
    cats = (cfg.vault / "Categories").resolve()
    for path in index.paths:
        if norm_name(path.stem) == key and (path.stem.casefold().startswith("kb - ") or path.resolve().parent == cats):
            return path.stem
    return None


def _words(s: str) -> list[str]:
    return WORD_RX.findall(s.casefold())


def find_note(cfg: Config, name: str, *, notes: list[str] | None = None, index: VaultIndex | None = None) -> Path | None | list[Path]:
    """A target note: an exact case-folded basename (or, failing that, alias) match anywhere outside hidden folders and the
    weekly dir; else the word rule: every content word of ``name`` (three letters or more, stop words dropped) is a word of
    one task, idea, project or program basename. One path, None, or the list when two or more match. A word-rule match
    appends ``read "<name>" as <note>`` to ``notes``."""
    key = norm_name(norm_text(name))
    if not key:
        return None
    index = index or VaultIndex(cfg)
    for hits in ([p for p in index.paths if norm_name(p.stem) == key], [p for p in index.paths if key in index.aliases(p)]):
        if len(hits) == 1:
            return hits[0]
        if hits:
            return hits
    words = [w for w in _words(name) if len(w) >= 3 and w not in STOP_WORDS]
    if not words:
        return None
    pool = index.under(cfg.triage.tasks_dir) + index.under(cfg.triage.ideas_dir) + [p.path for p in index.pages()]
    hits = list(dict.fromkeys(p for p in pool if set(words) <= set(_words(p.stem))))
    if len(hits) == 1:
        if notes is not None:
            notes.append(f'read "{norm_text(name)}" as {hits[0].stem}')
        return hits[0]
    return hits or None


def open_notes(cfg: Config, *, index: VaultIndex | None = None) -> list[dict]:
    """``{name, type, project}`` for every open task (not done or dropped) and idea (not promoted or dropped), ``private: true``
    left out; at most ``[interpret].notes_chars`` serialised, the oldest (``created``, else the file date) trimmed first."""
    index = index or VaultIndex(cfg)
    rows: list[tuple[str, dict]] = []
    for rel, ntype, closed in ((cfg.triage.tasks_dir, "task", ("done", "dropped")), (cfg.triage.ideas_dir, "idea", ("promoted", "dropped"))):
        for path in index.under(rel):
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
    """Up to ``k`` note basenames with a ``difflib`` ratio of 0.6 or more to ``name``, best first, ties by name."""
    key = norm_text(name).casefold()
    index = index or VaultIndex(cfg)
    scored = {}
    for p in index.paths:
        r = difflib.SequenceMatcher(None, key, p.stem.casefold()).ratio()
        if r >= NEAR_NOTE_CUTOFF - EPS:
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
            "remark": REMARK_MAX, "question": QUESTION_MAX}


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


def _destructive(text: str, note: str | None) -> bool:
    return bool(DESTRUCTIVE_RX.search(text)) and (bool(note) or bool(PAGE_WORD_RX.search(text)))


def ask_for(cap: dict, cfg: Config, *, index: VaultIndex | None = None) -> str | None:
    """The code question for a validated capture, or None: Q4 (an instruction that deletes, removes, renames, moves or
    overwrites a page, or that sets a project's owned key), Q3 (two notes match), Q1 (no such note) and Q2 (a to-do no page
    takes), in that order."""
    index = index or VaultIndex(cfg)
    page_names = {p.basename for p in index.pages()}
    for ins in cap.get("instructions") or []:
        text = ins["text"]
        if _destructive(text, ins.get("note")):
            return f'"{text}" would delete or rename a page, which I only do when you do it by hand. Reply with another instruction, or drop.'
        owned = OWNED_RX.search(text)
        if owned and (not ins.get("note") or ins["note"] in page_names):
            return (f'"{text}" would change a project\'s {owned.group(1).lower()}, which only a weekly decision line changes. '
                    "Reply with another instruction, or drop.")
    for ins in cap.get("instructions") or []:
        name = ins.get("note")
        if not name or ins.get("create"):
            continue
        hit = find_note(cfg, name, index=index)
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
            return f'{first}\nReply with the note to add it to, or "create it" to start a note called {title} in Notes{where}; or drop.'
    if cap.get("type") == "todo" and not cap.get("project"):
        return "Which project is this to-do for? Reply with its name."
    return None


# ------------------------------------------------------------ validation ----
class _Check:
    """One plan check: the mail's texts, the vault's pages and notes, the reasons to refuse and what was dropped."""

    def __init__(self, cfg: Config, mail: dict):
        self.cfg = cfg
        self.subject, self.body = mail["subject"], mail["body"]
        self.attachments = list(mail["attachments"])
        self.user, _, self.fwd = user_and_shared(self.subject, self.body, cfg)
        self.mail_text = f"{self.subject}\n{self.body}"
        self.urls = mail_urls(self.subject, self.body)
        self.index = VaultIndex(cfg)
        self.pages, self.findings = collect_pages(cfg)
        self.page_dicts = page_index(cfg, index=self.index)
        self.reasons: list[str] = []
        self.dropped: list[dict] = []
        self.aliases = {w.casefold(): t for t, words in cfg.triage.type_aliases.items() for w in [t, *words]}

    def refuse(self, reason: str) -> None:
        self.reasons.append(reason)

    def cite(self, where: str, what: str, frm, *, capture: bool = False) -> bool | None:
        """True when the element may stay, False when it is dropped as shared, None when the plan is refused."""
        if not isinstance(frm, str) or not norm_text(frm):
            self.refuse(f"{where}: empty from")
            return None
        cls = classify_from(frm, self.user, self.mail_text, self.fwd)
        if cls == "absent":
            self.refuse(f"{where}: from not in the mail: {norm_text(frm)[:80]!r}")
            return None
        if cls == "user" or (cls == "subject" and capture):
            return True
        self.dropped.append({"what": f'{what} "{norm_text(frm)[:120]}"', "why": "from shared content"})
        return False

    def question(self, where: str, q) -> str | None:
        if q is None:
            return None
        if not isinstance(q, str) or not q.strip():
            self.refuse(f"{where}: a question must be a non-empty string or null")
        elif len(q) > QUESTION_MAX or "\n" in q.strip() or "\r" in q or "[[" in q or URL_RX.search(q):
            self.refuse(f"{where}: a question is one line of at most {QUESTION_MAX} characters with no link and no '[['")
        else:
            return q.strip()
        return None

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

    def project(self, name: str, notes: list[str]) -> str | None:
        label = _label(name, _prefixes(self.cfg))
        r = resolve(name, self.cfg, (self.pages, self.findings))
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

    def capture(self, n: int, raw) -> dict | None:
        where = f"capture {n}"
        if not isinstance(raw, dict):
            self.refuse(f"{where} is not an object")
            return None
        unknown = set(raw) - CAPTURE_KEYS
        if unknown:
            self.refuse(f"{where} has unknown keys: {', '.join(sorted(unknown))}")
            return None
        ok = self.cite(where, "capture", raw.get("from"), capture=True)
        if not ok:
            return None
        ctype = self.aliases.get(str(raw.get("type") or "").strip().casefold()) if isinstance(raw.get("type"), str) else None
        if ctype is None:
            self.refuse(f"{where}: unknown type {raw.get('type')!r}")
            return None
        notes: list[str] = []
        url = raw.get("url")
        if url is not None:
            if not isinstance(url, str) or not URL_RX.fullmatch(url.strip()):
                self.refuse(f"{where}: url must be a link or null")
                return None
            url = clean_url(url.strip())
            if url not in self.urls:
                self.refuse(f"url not in the mail: {url}")
                return None
        title = raw.get("title") or ""
        title = self.text(f"{where} title", title, TITLE_MAX, empty_ok=True)
        if title is None:
            return None
        title = " ".join(title.split())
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
        instructions = []
        for i, ins in enumerate(self.items(f"{where} instructions", raw.get("instructions"), self.cfg.interpret.max_instructions), 1):
            w = f"{where} instruction {i}"
            if not isinstance(ins, dict) or set(ins) - INSTRUCTION_KEYS:
                self.refuse(f"{w} must be an object with text, note, create and from")
                continue
            text = self.text(w, ins.get("text"), INSTRUCTION_MAX)
            note, create = ins.get("note"), ins.get("create", False)
            if text is None:
                continue
            if note is not None and (not isinstance(note, str) or not note.strip()) or not isinstance(create, bool):
                self.refuse(f"{w}: note must be a name or null, create true or false")
                continue
            kept = self.cite(w, "instruction", ins.get("from"))
            if not kept:
                continue
            if note and not create:
                hit = find_note(self.cfg, note, notes=notes, index=self.index)
                note = hit.stem if isinstance(hit, Path) else norm_text(note)
            instructions.append({"text": text, "note": norm_text(note) if note else None, "create": create})
        tasks = []
        for i, task in enumerate(self.items(f"{where} tasks", raw.get("tasks"), self.cfg.interpret.max_tasks), 1):
            w = f"{where} task {i}"
            if not isinstance(task, dict) or set(task) - {"text", "from"}:
                self.refuse(f"{w} must be an object with text and from")
                continue
            text = self.text(w, task.get("text"), TASK_MAX)
            if text is not None and self.cite(w, "task", task.get("from")):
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
            if self.cite(w, "remark", rem.get("from")):
                remarks.append({"text": text})
        content = []
        for i, part in enumerate(self.items(f"{where} content", raw.get("content"), self.cfg.capture.max_points), 1):
            w = f"{where} content {i}"
            if not isinstance(part, dict) or set(part) != {"from"} or not isinstance(part["from"], str) or not norm_text(part["from"]):
                self.refuse(f"{w} must be an object with a from")
                continue
            if classify_from(part["from"], self.user, self.mail_text, self.fwd) == "absent":
                self.refuse(f"{w}: from not in the mail: {norm_text(part['from'])[:80]!r}")
                continue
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
        code_ask = ask_for(cap, self.cfg, index=self.index)
        if code_ask:
            cap["ask"] = code_ask
        return cap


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

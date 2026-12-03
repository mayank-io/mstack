"""Idea Why and Why-not (M4 7d1): an ``exploring`` idea gets two paragraphs drafted once from vault evidence.

``idea_pack`` is the frozen input of one bounded model call: for each idea drafted in the report week (``[ideas].why_per_week``,
oldest first, less those already drafted in the week) its body, its project's goal and ``## Watching For`` lines, and up to
five excerpts, the ``source:`` note first and then the notes that link the idea. The model answers with one JSON object,
``{"<idea>": {"why": "...", "why_not": "..."}}``; ``load_idea_model_pack`` refuses the whole answer (exit 8) on a missing or
extra idea or key and on any fragment ``find_refusal_reasons(..., strict=True)`` refuses. ``plan_why`` writes the two slot
blocks under ``## Why and why not`` (before ``## Related``, or at the end), sets ``why_drafted`` and plans the daily line; an
idea that already carries ``why_drafted`` is exit 3, one no longer ``exploring`` is exit 10. The model is never called here;
the weekly agent calls it between ``idea-why --pack-out`` and ``idea-why --from-pack --model-pack --apply``.

What the model may read is bounded: evidence comes only from visible, non-symlinked folders inside the vault, never from the
daily notes, the weekly reports, ``[ideas].exclude_dirs`` or a note with ``private: true``; every body is read without its
HTML and Obsidian comments, fenced code, control and invisible characters, so text the user cannot see never selects or
fills an excerpt; an excerpt never leaves the paragraph that names the idea. Stdlib only.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO
from urllib.parse import unquote

from portfolio_core import (
    CONTROL_RX,
    Change,
    Config,
    FenceTracker,
    NoFrontmatter,
    NoteEntry,
    NoteIndex,
    Page,
    PortfolioError,
    _is_invisible,
    escape_cell,
    find_note,
    find_page,
    heading_level,
    norm_name,
    parse_date,
    parse_link_target,
    read_exact,
)
from portfolio_transitions import (
    WorkingSet,
    commit_to_set,
    print_diffs,
    run_plan,
    validate_by,
)
from portfolio_weekly import (
    IdeaInfo,
    WeeklyData,
    collect_ideas,
    find_refusal_reasons,
    ideas_to_draft,
    parse_now,
    parse_week,
    report_week,
    safe_get,
    section_lines,
    week_of,
)

COMMAND = "idea-why"
IDEA_PACK_VERSION = 1
WHY_HEADING = "## Why and why not"
RELATED_HEADING = "## Related"
WATCHING_HEADING = "## Watching For"
SLOTS = (("why", "**Why**"), ("why_not", "**Why not**"))
MAX_EXCERPTS = 5
ELLIPSIS = "…"
LINK_RX = re.compile(r"\[\[([^\]\n|#^]+)")
MD_LINK_RX = re.compile(r"\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|([^)\s]+))")      # [text](target) or [text](<target with spaces>)
URL_SCHEME_RX = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")                     # https:, mailto:, obsidian: ... never a vault note
HTML_COMMENT_RX = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
OBSIDIAN_COMMENT_RX = re.compile(r"%%.*?(?:%%|\Z)", re.DOTALL)
BOILERPLATE_WATCHING = "Sources are linked to this project when"


# -------------------------------------------------------------- evidence ----
def clean_text(text: str) -> str:
    """``text`` as a reader sees it: HTML and Obsidian comments, fenced code blocks, and control and invisible characters
    (a line feed and a tab kept) removed. Unclosed comments run to the end."""
    text = OBSIDIAN_COMMENT_RX.sub("", HTML_COMMENT_RX.sub("", text.replace("\r\n", "\n")))
    fence, kept = FenceTracker(), []
    for ln in text.split("\n"):
        if not fence.feed(ln):   # a fence delimiter or a line inside a fence is code, never prose
            kept.append(ln)
    return "".join(ch for ch in "\n".join(kept) if ch in "\n\t" or not (CONTROL_RX.match(ch) or _is_invisible(ch)))


def clip(text: str, limit: int) -> str:
    """``text`` cut to at most ``limit`` characters, an ellipsis marking the cut."""
    text = text.strip()
    return text if len(text) <= limit else text[:max(limit - 1, 0)].rstrip() + ELLIPSIS


def note_body(page: Page) -> str:
    return "\n".join(ln.rstrip("\r") for ln in page.lines[page.fm_end + 1:])


def is_private(page: Page) -> bool:
    """``private: true`` in the frontmatter keeps a note out of every pack; an unreadable key counts as private."""
    try:
        return (page.get("private") or "").strip().lower() in ("true", "yes")
    except PortfolioError:
        return True


def excluded_roots(cfg: Config) -> list[Path]:
    """Resolved folders no evidence comes from: the daily notes, the weekly reports and ``[ideas].exclude_dirs``."""
    return [(cfg.vault / d).resolve() for d in (cfg.daily_notes_dir, cfg.weekly.weekly_dir, *cfg.ideas.exclude_dirs)]


def is_evidence_path(cfg: Config, path: Path, roots: list[Path] | None = None) -> bool:
    """A note the model may read: under the vault once resolved, no hidden or symlinked folder on the way, outside every
    excluded folder (compared by resolved path prefix)."""
    vault = cfg.vault.resolve()
    try:
        rel = path.relative_to(cfg.vault)
        real = path.resolve()
    except (ValueError, OSError):
        return False
    if not real.is_relative_to(vault) or any(part.startswith(".") for part in (*rel.parts, *real.relative_to(vault).parts)):
        return False
    cur = cfg.vault
    for part in rel.parts[:-1]:
        cur = cur / part
        if cur.is_symlink():
            return False
    return not any(real.is_relative_to(r) for r in (roots if roots is not None else excluded_roots(cfg)))


def evidence_index(cfg: Config) -> NoteIndex:
    """Every ``.md`` note the model may read (``is_evidence_path``), keyed by stem; symlinked folders are never entered."""
    roots = excluded_roots(cfg)
    entries: list[NoteEntry] = []
    for dirpath, dirnames, filenames in os.walk(cfg.vault, followlinks=False):
        base = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and not (base / d).is_symlink()
                             and not any((base / d).resolve().is_relative_to(r) for r in roots))
        for f in sorted(filenames):
            path = base / f
            if f.endswith(".md") and is_evidence_path(cfg, path, roots):
                entries.append(NoteEntry(path, "", norm_name(path.stem), frozenset(), None))
    return NoteIndex(("",), entries)


def read_body(cfg: Config, path: Path, cache: dict[Path, str | None]) -> str | None:
    """A note's cleaned text after its frontmatter (the whole text when it has none), read once per pack; None when it is not
    evidence (``is_evidence_path``), private or unreadable."""
    if path not in cache:
        body: str | None = None
        if is_evidence_path(cfg, path):
            try:
                text = read_exact(path)
                try:
                    page = Page.parse(path, text)
                    body = None if is_private(page) else note_body(page)
                except NoFrontmatter:
                    body = text
                body = clean_text(body) if body is not None else None
            except (PortfolioError, OSError):
                body = None
        cache[path] = body
    return cache[path]


def link_keys(page: Page) -> set[str]:
    """The names a link to ``page`` may use: its basename and its aliases, in ``norm_name`` form."""
    try:
        aliases = page.get_list("aliases")
    except PortfolioError:
        aliases = []
    return {norm_name(page.basename), *(norm_name(a) for a in aliases if a.strip())}


def first_link(body: str, keys: set[str]) -> int | None:
    """Where the first link to one of ``keys`` starts in ``body``: a wikilink, or a markdown link to a vault path (no URL
    scheme) whose percent-decoded target, anchor dropped, has that stem; None when there is none."""
    hits = [m.start() for m in LINK_RX.finditer(body) if norm_name(m.group(1)) in keys]
    for m in MD_LINK_RX.finditer(body):
        target = (m.group(1) or m.group(2)).strip()
        if URL_SCHEME_RX.match(target):
            continue
        target = unquote(target).split("#", 1)[0]
        if target and norm_name(target) in keys:
            hits.append(m.start())
    return min(hits) if hits else None


def first_mention(body: str, keys: set[str], name: str) -> int:
    """Where ``body`` first names the idea: a link, else its title (case-insensitive), else 0."""
    pos = first_link(body, keys)
    if pos is not None:
        return pos
    return max(body.casefold().find(name.casefold()), 0)


def excerpt_at(body: str, pos: int, limit: int) -> str:
    """The paragraph holding ``pos``, never beyond it: whole when it fits in ``limit`` characters, else a window of ``limit``
    centred on ``pos`` with an ellipsis at each cut end."""
    start = body.rfind("\n\n", 0, pos)
    start = start + 2 if start >= 0 else 0
    end = body.find("\n\n", pos)
    para = body[start:end if end >= 0 else len(body)]
    if len(para.strip()) <= limit:
        return para.strip()
    rel, room = pos - start, max(limit - 2, 1)
    lo = max(0, min(rel - room // 2, len(para) - room))
    hi = min(len(para), lo + room)
    return (ELLIPSIS if lo > 0 else "") + para[lo:hi].strip() + (ELLIPSIS if hi < len(para) else "")


def resolve_entry(index: NoteIndex, name: str) -> Path | None:
    """The note ``name`` names, by stem, from the index; None when unknown or ambiguous."""
    key = norm_name(name)
    hits = [e.path for e in index.entries if e.stem_key == key] if key else []
    return hits[0] if len(hits) == 1 else None


def idea_body(cfg: Config, page: Page) -> str:
    """The idea's cleaned body as the model reads it, without its history, ``## Related`` and ``## Why and why not`` sections
    (so the drafted slots never change the body the pack's hash was taken from)."""
    drop: set[int] = set()
    for heading in (cfg.history_heading, RELATED_HEADING, WHY_HEADING):
        start = page.find_heading(heading)
        if start is not None:
            drop.update(range(start, _section_end(page, start)))
    return clean_text("\n".join(ln.rstrip("\r") for i, ln in enumerate(page.lines) if i > page.fm_end and i not in drop)).strip()


def body_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def project_block(cfg: Config, name: str) -> dict | None:
    """The idea's project as the model reads it: its goal (null when empty) and its ``## Watching For`` lines without the
    page's boilerplate line; None when it has no project page, or it is private or in an excluded folder."""
    if not name:
        return None
    try:
        page = find_page(cfg, name)
        if is_private(page) or not is_evidence_path(cfg, page.path):
            return None   # a private project page, or one in an excluded folder, is never read
        goal = clean_text(page.get("goal") or "").strip()
    except PortfolioError:
        return None
    lines = [re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", ln).strip() for ln in clean_text("\n".join(section_lines(page, WATCHING_HEADING))).split("\n")]
    watching: list[str] = []
    room = cfg.ideas.excerpt_chars
    for ln in (x for x in lines if x and not x.startswith(BOILERPLATE_WATCHING)):
        if len(ln) > room:
            break
        watching.append(ln)
        room -= len(ln)
    return {"goal": clip(goal, cfg.ideas.excerpt_chars) if goal else None, "watching_for": watching}


def idea_excerpts(cfg: Config, page: Page, index: NoteIndex, cache: dict[Path, str | None] | None = None,
                  hygiene: list[str] | None = None) -> list[dict]:
    """Up to five excerpts: the ``source:`` note first, then every note linking the idea in path order. The idea itself and
    its project page are left out (the project rides in its own block); every note passes ``read_body``."""
    limit = cfg.ideas.excerpt_chars
    cache = cache if cache is not None else {}
    h = hygiene if hygiene is not None else []
    skip = {page.path.resolve()}
    proj = parse_link_target(safe_get(page, "project", h))
    if proj:
        try:
            skip.add(find_page(cfg, proj).path.resolve())
        except PortfolioError:
            pass
    out: list[dict] = []
    keys = link_keys(page)
    source = parse_link_target(safe_get(page, "source", h))
    src_path = resolve_entry(index, source) if source else None
    if src_path is not None and src_path.resolve() not in skip and (body := read_body(cfg, src_path, cache)) is not None:
        out.append({"note": src_path.stem, "text": excerpt_at(body, first_mention(body, keys, page.basename), limit)})
        skip.add(src_path.resolve())
    for entry in sorted(index.entries, key=lambda e: str(e.path)):
        if len(out) >= MAX_EXCERPTS:
            break
        rp = entry.path.resolve()
        if rp in skip:
            continue
        body = read_body(cfg, entry.path, cache)
        pos = first_link(body, keys) if body is not None else None
        if body is not None and pos is not None:
            out.append({"note": entry.path.stem, "text": excerpt_at(body, pos, limit)})
            skip.add(rp)
    return out


def idea_refusals(cfg: Config, ideas: list[IdeaInfo], skipped: list[dict]) -> set[str]:
    """The ideas never packed, each added to ``skipped`` with its reason: ``private`` (``private: true`` on the note) or one
    in a folder no evidence comes from (``[ideas].exclude_dirs``, a hidden or symlinked folder). Left out before the week's
    picks are made, so such an idea never takes a slot."""
    out: set[str] = set()
    for idea in ideas:
        path = cfg.vault / idea.path
        if not is_evidence_path(cfg, path):
            reason = "in an excluded folder"
        else:
            try:
                reason = "private" if is_private(Page.read(path)) else ""
            except (PortfolioError, OSError) as e:
                reason = f"cannot be read: {e}"
        if reason:
            out.add(idea.name)
            skipped.append({"name": idea.name, "reason": reason})
    return out


def idea_pack(cfg: Config, ideas: list[IdeaInfo], index: NoteIndex, today: str, week: str | None = None,
              skipped: list[dict] | None = None) -> dict:
    """``{"version": 1, "week": W, "ideas": {name: {path, created, body_sha256, body, project, excerpts}}}`` for the ideas
    drafted in ``week`` (default the ISO week of ``today``); empty ``ideas`` when nothing is to be drafted. ``path``,
    ``created`` and ``body_sha256`` (of the whole cleaned body, before the cut) identify what the model read, so the apply
    never writes a draft into another note or over a body edited meanwhile. Two ideas sharing a basename, and an idea whose
    note cannot be read, are left out and named in ``skipped``."""
    day = parse_date(today)
    if day is None:
        raise PortfolioError(2, f"today must be YYYY-MM-DD, got {today!r}")
    w = parse_week(week) if week else week_of(day)
    out_skipped = skipped if skipped is not None else []
    counts: dict[str, int] = {}
    for i in ideas:
        counts[i.name] = counts.get(i.name, 0) + 1
    dupes = {n for n, c in counts.items() if c > 1}
    for n in sorted(dupes):
        out_skipped.append({"name": n, "reason": "more than one idea note has this name; rename one"})
    blocked = dupes | idea_refusals(cfg, [i for i in ideas if i.name not in dupes and i.status == "exploring"], out_skipped)
    todo, _ = ideas_to_draft([i for i in ideas if i.name not in blocked], w, cfg.ideas.why_per_week)
    packed: dict[str, dict] = {}
    cache: dict[Path, str | None] = {}
    for idea in todo:
        try:
            page = Page.read(cfg.vault / idea.path)
            body = idea_body(cfg, page)
            hygiene: list[str] = []
            packed[idea.name] = {"path": idea.path, "created": idea.created or "", "body_sha256": body_hash(body),
                                 "body": clip(body, cfg.ideas.body_chars), "project": project_block(cfg, idea.project),
                                 "excerpts": idea_excerpts(cfg, page, index, cache, hygiene)}
            for line in hygiene:
                print(f"idea-why: {line}", file=sys.stderr)
        except (PortfolioError, OSError) as e:
            out_skipped.append({"name": idea.name, "reason": f"cannot be read: {e}"})
    return {"version": IDEA_PACK_VERSION, "week": w.iso, "ideas": packed}


PACKED_KEYS = {"path": str, "created": str, "body_sha256": str}


def load_idea_pack(text: str) -> dict:
    """An idea pack read back for the apply; a malformed one is exit 2."""
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as e:
        raise PortfolioError(2, f"idea pack is not valid JSON: {e}")
    if not isinstance(raw, dict) or raw.get("version") != IDEA_PACK_VERSION or not isinstance(raw.get("ideas"), dict):
        raise PortfolioError(2, f"not a version {IDEA_PACK_VERSION} idea pack (version and ideas expected)")
    if not isinstance(raw.get("week"), str):
        raise PortfolioError(2, "idea pack has no week")
    parse_week(raw["week"])
    if not all(isinstance(k, str) and k and isinstance(v, dict) and all(isinstance(v.get(f), t) for f, t in PACKED_KEYS.items())
               for k, v in raw["ideas"].items()):
        raise PortfolioError(2, "idea pack: every idea must be a named object with path, created and body_sha256")
    return raw


def load_idea_model_pack(text: str, names: set[str], limit: int | None = None,
                         recognised: Callable[[str], bool] | None = None) -> dict[str, tuple[str, str]]:
    """The model's ``{"<idea>": {"why": ..., "why_not": ...}}`` → (why, why_not) per idea. Exit 8, the whole pack, on invalid
    JSON, a missing or extra idea, a missing, extra, non-string or empty fragment, or a fragment the strict reasons refuse."""
    if recognised is None:
        from portfolio_decisions import (
            looks_like_decision,  # lazy: portfolio_decisions imports the weekly module
        )
        recognised = looks_like_decision
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as e:
        raise PortfolioError(8, f"idea model pack is not valid JSON: {e}")
    if not isinstance(raw, dict):
        raise PortfolioError(8, "idea model pack is not a JSON object")
    missing, extra = sorted(names - set(raw)), sorted(set(raw) - names)
    if missing or extra:
        parts = ([f"missing {', '.join(missing)}"] if missing else []) + ([f"not in the pack: {', '.join(extra)}"] if extra else [])
        raise PortfolioError(8, f"idea model pack refused: {'; '.join(parts)}")
    out: dict[str, tuple[str, str]] = {}
    for name in sorted(names):
        entry = raw[name]
        if not isinstance(entry, dict) or set(entry) != {key for key, _ in SLOTS}:
            raise PortfolioError(8, f"idea model pack refused: {name}: needs exactly why and why_not")
        frags: list[str] = []
        for key, _ in SLOTS:
            frag = entry[key]
            if not isinstance(frag, str) or not frag.strip():
                raise PortfolioError(8, f"idea model pack refused: {name}: {key} is not a non-empty string")
            why = find_refusal_reasons(frag, recognised, strict=True, limit=limit)
            if why:
                raise PortfolioError(8, f"idea model pack refused: {name}: {key}: {', '.join(why)}")
            frags.append(frag.strip("\n"))
        out[name] = (frags[0], frags[1])
    return out


# ------------------------------------------------------------------ write ----
def _section_end(page: Page, start: int) -> int:
    """The index of the first heading of the same or a higher level after ``start``, fences respected; the end when none."""
    level, fence = heading_level(page.lines[start].rstrip("\r")), FenceTracker()
    for i in range(start + 1, len(page.lines)):
        ln = page.lines[i].rstrip("\r")
        if not fence.feed(ln) and (lvl := heading_level(ln)) and lvl <= level:
            return i
    return len(page.lines)


def slot_lines(why: str, why_not: str) -> list[str]:
    out: list[str] = []
    for (key, label), text in zip(SLOTS, (why, why_not)):
        out += [label, "", f"<!-- slot: {key} -->", *text.split("\n"), f"<!-- /slot: {key} -->", ""]
    return out[:-1]


def insert_block(page: Page, at: int, block: list[str]) -> None:
    """Put ``block`` before line ``at`` (the end when ``at`` is past the last line), one blank line on either side."""
    cr = "\r" if page.eol == "\r\n" else ""
    lines = page.lines
    at_end = at >= len(lines) or all(not ln.rstrip("\r").strip() for ln in lines[at:])
    head = lines[:len(lines) if at_end else at]
    while len(head) > page.fm_end + 1 and not head[-1].rstrip("\r").strip():
        head.pop()
    new = [ln + cr for ln in block]
    page.lines = head + [cr] + new + ([""] if at_end else [cr] + lines[at:])


def plan_why(cfg: Config, idea: IdeaInfo, why: str, why_not: str, today: str, by: str,
             ws: WorkingSet | None = None, drafted_on: str | None = None) -> list[Change]:
    """The changes that write the idea's two slot blocks, set ``why_drafted`` (``drafted_on``, default ``today``: the apply
    passes the report week's Sunday on a late run) and add the daily line to today's note. Exit 3 when the idea
    already carries ``why_drafted`` or the slot blocks, 10 when it is no longer ``exploring``, 8 when a fragment is refused.
    On any error ``ws`` is left as it was."""
    from portfolio_decisions import (
        looks_like_decision,  # lazy: portfolio_decisions imports the weekly module
    )

    validate_by(cfg, by)
    for key, text in (("why", why), ("why_not", why_not)):
        reasons = find_refusal_reasons(text, looks_like_decision, strict=True, limit=cfg.ideas.fragment_chars)
        if reasons or not text.strip():
            raise PortfolioError(8, f"{idea.name}: {key} refused: {', '.join(reasons) or 'empty'}")
    wset: WorkingSet = ws if ws is not None else WorkingSet(cfg, today)
    page = wset.read_page(Page.read(cfg.vault / idea.path))
    if (page.get("type") or "") != "idea":
        raise PortfolioError(2, f"{page.basename} is not an idea note")
    drafted = (page.get("why_drafted") or "").strip()
    if drafted:
        raise PortfolioError(3, f"{page.basename}: Why and why not already drafted {drafted}")
    status = (page.get("status") or "").strip()
    if status != "exploring":
        raise PortfolioError(10, f"{page.basename} is {status or 'without status'}, not exploring")
    if any(ln.lstrip().startswith("<!-- slot: why") for ln in page.lines[page.fm_end + 1:]):
        raise PortfolioError(3, f"{page.basename}: the Why and why not slots are already written")
    block = slot_lines(why.strip("\n"), why_not.strip("\n"))
    start = page.find_heading(WHY_HEADING)
    if start is not None:
        insert_block(page, _section_end(page, start), block)
    else:
        related = page.find_heading(RELATED_HEADING)
        insert_block(page, related if related is not None else len(page.lines), [WHY_HEADING, "", *block])
    page.set("why_drafted", drafted_on or today)
    line = f"- project-portfolio | [[{escape_cell(page.basename)}]] | why and why not drafted | {escape_cell(by)}"
    commit_to_set(wset, page, line, COMMAND)
    return wset.plan().changes


# ------------------------------------------------------------------- CLI ----
def collect_idea_infos(cfg: Config, week: str) -> tuple[list[IdeaInfo], list[str]]:
    w = parse_week(week)
    data = WeeklyData(w.iso, w.monday.isoformat(), w.sunday.isoformat(), w.sunday.isoformat(), False)
    collect_ideas(cfg, w, data)
    return data.ideas, data.hygiene


def current_report_week(args, today: str) -> str:
    """The report week by the weekly's own rule (``report_week``): the week of the latest Sunday 18:00 that has passed at
    ``--now`` (default: now), so a late run on Monday morning still belongs to the Sunday's report."""
    now = parse_now(args.now) if getattr(args, "now", None) else dt.datetime.now()
    if parse_date(today) is None:
        raise PortfolioError(2, f"today must be YYYY-MM-DD, got {today!r}")
    return report_week(now).iso


def read_pack_file(path: str, code: int, label: str) -> str:
    """A pack file's text; an unreadable or non-UTF-8 file is ``code`` (2 for the idea pack, 8 for the model's answer)."""
    try:
        return read_exact(Path(path))
    except (PortfolioError, OSError) as e:
        raise PortfolioError(code, f"{label} cannot be read: {e}")


def run_idea_why(cfg: Config, args, today: str, git_dir: Path | None, out: TextIO) -> int:
    """``idea-why --pack-out P [--week W] [--now T]`` or ``idea-why --from-pack P --model-pack M [--now T] [--apply] [--json]``.

    Pack-out: exit 0 written, 3 nothing to draft in the week (no file written); the week defaults to the report week at
    ``--now``. Apply: exit 0 when any idea was written or when every idea not written was skipped (renamed, removed, edited
    since the pack, malformed or no longer exploring: named on stderr and in ``--json``), 3 when every packed idea is
    already drafted, 8 when the model pack is refused (nothing written), 2 bad arguments, a bad pack, or a pack that is not
    for the report week at ``--now``. With ``--json`` every outcome, an error included, is one JSON object on stdout."""
    report: dict = {"apply": bool(args.apply)}

    def emit(code: int, result: str, reason: str = "") -> int:
        if args.json:
            report.update(result=result, code=code)
            if reason:
                report["reason"] = reason
            out.write(json.dumps(report, ensure_ascii=False, sort_keys=True) + "\n")
        return code

    try:
        if args.pack_out and not (args.from_pack or args.model_pack):
            if args.apply:
                raise PortfolioError(2, "--pack-out writes the idea pack only; --apply goes with --from-pack and --model-pack")
            return _pack_out(cfg, args, today, report, emit)
        if args.from_pack and args.model_pack and not args.pack_out:
            if args.week:
                raise PortfolioError(2, "--week goes with --pack-out; the apply takes the pack's week")
            return _apply(cfg, args, today, git_dir, out, report, emit)
        raise PortfolioError(2, "give --pack-out P [--week W], or --from-pack P --model-pack M [--apply]")
    except PortfolioError as e:
        if "written" in report:
            report["written"] = []   # nothing was written
        if e.code == 3:
            print(f"portfolio: already so: {e}", file=sys.stderr)
            return emit(3, "already so", str(e))
        emit(e.code, "error", str(e))
        raise
    except OSError as e:
        if "written" in report:
            report["written"] = []
        emit(4, "error", f"file error: {e}")
        raise
    except Exception as e:
        if "written" in report:
            report["written"] = []
        emit(9, "error", f"unexpected failure: {e}")
        raise


def _pack_out(cfg: Config, args, today: str, report: dict, emit: Callable[..., int]) -> int:
    week = parse_week(args.week).iso if args.week else current_report_week(args, today)
    ideas, hygiene = collect_idea_infos(cfg, week)
    for h in hygiene:
        print(f"idea-why: {h}", file=sys.stderr)
    skipped: list[dict] = []
    pack = idea_pack(cfg, ideas, evidence_index(cfg), today, week, skipped)
    left_out = {sk["name"] for sk in skipped}
    _, waiting = ideas_to_draft([i for i in ideas if i.name not in left_out], parse_week(week), cfg.ideas.why_per_week)
    report.update(week=week, packed=sorted(pack["ideas"]), waiting=[i.name for i in waiting], skipped=skipped)
    for sk in skipped:
        print(f"idea-why: skipped {sk['name']}: {sk['reason']}", file=sys.stderr)
    if not pack["ideas"]:
        print(f"idea-why: nothing to draft in {week}", file=sys.stderr)
        return emit(3, "nothing to draft")
    Path(args.pack_out).write_text(json.dumps(pack, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    print(f"idea-why: packed {len(pack['ideas'])} idea(s) for {week}: {', '.join(sorted(pack['ideas']))}", file=sys.stderr)
    return emit(0, "packed")


def _identity_refusal(cfg: Config, name: str, page: Page, packed: dict) -> str | None:
    """Why the note found under ``name`` is not the one the model read: another file, another ``created``, or a body edited
    since the pack. Frontmatter edits other than ``created`` (tags, status, links) are not refused here; status is checked
    by ``plan_why``."""
    if str(page.path.relative_to(cfg.vault)) != packed["path"]:
        return "not the note the pack was built from (moved, or a new idea took the name)"
    hygiene: list[str] = []
    created = (safe_get(page, "created", hygiene) or "").strip()
    if hygiene:
        return f"malformed frontmatter: {'; '.join(hygiene)}"
    if created != packed["created"]:
        return "not the note the pack was built from (moved, or a new idea took the name)"
    if body_hash(idea_body(cfg, page)) != packed["body_sha256"]:
        return "the idea's text changed since the pack; it is drafted from the new text next time"
    return None


def _apply(cfg: Config, args, today: str, git_dir: Path | None, out: TextIO, report: dict, emit: Callable[..., int]) -> int:
    pack = load_idea_pack(read_pack_file(args.from_pack, 2, "idea pack"))
    names = set(pack["ideas"])
    report.update(week=pack["week"], written=[], already=[], skipped=[])
    current = current_report_week(args, today)
    if parse_week(pack["week"]).iso != current:
        raise PortfolioError(2, f"the idea pack is for {pack['week']}, not the report week {current}; pack again")
    # why_drafted is a real date inside the week the draft counts against: today, or the report week's Sunday on a late
    # (Monday) run, so a retried pack-out and the next Sunday's limit both count it in the week it was drafted for
    drafted_on = min(today, parse_week(pack["week"]).sunday.isoformat())
    model = load_idea_model_pack(read_pack_file(args.model_pack, 8, "idea model pack"), names, cfg.ideas.fragment_chars)
    index = NoteIndex.build(cfg, (cfg.triage.ideas_dir,))
    ws = WorkingSet(cfg, today)
    for name in sorted(names):
        try:
            page = find_note(cfg, name, ("idea",), index=index)
        except PortfolioError as e:
            if e.code != 2:
                raise
            report["skipped"].append({"name": name, "reason": f"not found: renamed, removed or ambiguous since the pack ({e})"})
            continue
        if page.basename != name:
            report["skipped"].append({"name": name, "reason": f"renamed to {page.basename} since the pack"})
            continue
        refusal = _identity_refusal(cfg, name, page, pack["ideas"][name])
        if refusal:
            report["skipped"].append({"name": name, "reason": refusal})
            continue
        info = IdeaInfo(name, "", "", None, "", "", str(page.path.relative_to(cfg.vault)))
        try:
            plan_why(cfg, info, *model[name], today, "weekly", ws, drafted_on)
        except PortfolioError as e:
            if e.code == 3:
                report["already"].append(name)
            elif e.code in (2, 10):
                report["skipped"].append({"name": name, "reason": str(e)})
            else:
                raise
            continue
        report["written"].append(name)
    for sk in report["skipped"]:
        print(f"idea-why: skipped {sk['name']}: {sk['reason']}", file=sys.stderr)
    if not report["written"]:
        if report["already"] and not report["skipped"]:
            print("portfolio: already so: every packed idea is already drafted", file=sys.stderr)
            return emit(3, "already so", "every packed idea is already drafted")
        return emit(0, "skipped" if report["skipped"] else "nothing to write")
    plan = ws.plan()
    if not args.apply:
        if not args.json:
            print_diffs(plan, out)
        print(f"dry-run: {len(plan.changes)} file(s) would change; re-run with --apply", file=sys.stderr)
        return emit(0, "diff")
    tag = run_plan(cfg, plan, git_dir, True, io.StringIO() if args.json else out)
    if tag:
        report["tag"] = tag
    print(f"idea-why: drafted {', '.join(report['written'])}", file=sys.stderr)
    return emit(0, "applied")

"""Structure signals (M4, phases 7b and 7e): one ``SignalRow`` per project page per ISO week, kept in a rolling store.

``collect_structure_inputs`` resolves what needs the vault (person and company pages, the note each routed capture was
filed as); ``collect_signals`` then turns the week's ``WeeklyData`` into rows of raw fields (milestone moves, the top-level
directories the page's repos touched, commits, homes, people, capture tokens, task count, state lines, parked). The rows
are frozen in the weekly pack and appended to ``<weekly dir>/<[structure].store>`` in the same change set as the report, so
the row lands exactly when the report does; the store keeps the newest ``[structure].keep_weeks`` weeks and a rendered row
is never replaced. ``backfill_row`` writes one week's rows from history and git only (``backfilled: true``), which the
scorer never counts. ``score`` reads a window of stored rows into six signals per leaf, ``candidates`` lists the active
leaves with ``[structure].min_signals`` of them, ``fold_back_candidates`` the programs where one leaf does all the work and
``name_only_programs`` the programs with fewer than two children; the weekly report lists each with a ``candidate [[X]] no``
proposal and never restructures on its own. Stdlib only.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from portfolio_core import (
    Change, Config, MirrorLock, NoFrontmatter, Page, PortfolioError, parse_date, parse_link_target, read_exact, tag_mirror, verify_unchanged,
    write_changes,
)
from portfolio_report import resolve_repo

if TYPE_CHECKING:
    from portfolio_weekly import WeeklyData

STORE_VERSION = 1
WEEK_RX = re.compile(r"\d{4}-W\d{2}")
PARKED_MARK = "(parked)"
STORE_NOTE_PREFIX = "structure signals: "
PERSON_LINK_RX = re.compile(r"\[\[\s*(@[^\]\n|#^]+?)\s*(?:[|#^][^\]\n]*)?\]\]")
MENTION_RX = re.compile(r"(?<![\w@])@(?=\w)")                       # an @ that starts a mention; an email's @ follows a word character
MENTION_STOP_RX = re.compile(r"[,;:()\[\]|<>]")                     # a mention ends at punctuation that ends a name
MENTION_MAX_WORDS = 6
REPLY_PREFIX_RX = re.compile(r"^\s*(?:(?:fwd?|re)\s*:\s*)+", re.I)
TOKEN_RX = re.compile(r"[A-Za-z][\w.-]*")                            # a token starts with a letter: "10:30" is a time, not a token
FIRST_WORD_RX = re.compile(r"^\s*([A-Za-z][\w.-]*)")
SKIP_DIRS = {".obsidian", ".git", ".trash"}


@dataclass
class SignalRow:
    type: str                                   # project | program
    program: str                                # the parent program page, "" when none
    status: str                                 # "" for a program
    moved: bool                                 # any counted history row this week
    milestone: str
    milestone_moved: bool
    repo_dirs: dict[str, list[str]] = field(default_factory=dict)   # repo short name -> top-level directories changed this week
    commits: int = 0
    homes: int = 0                              # repos: entries, deduplicated by resolved path
    people: list[str] = field(default_factory=list)                 # "@Name": person links on the page plus people in routed subjects
    capture_tokens: dict[str, int] = field(default_factory=dict)    # subject token -> captures routed to the page
    tasks: int = 0                              # tasks of the page whose status is not dropped
    state_lines: int = 0                        # non-blank lines under ## Current State & Next Steps
    parked: bool = False                        # the milestone carries "(parked)"
    backfilled: bool = False

    @classmethod
    def from_json(cls, item: object) -> SignalRow:
        """A row read from the store or a pack: every field present with its type; unknown keys are dropped."""
        if not isinstance(item, dict):
            raise TypeError("signal row is not an object")
        missing = [f for f in cls.__dataclass_fields__ if f not in item]
        if missing:
            raise TypeError(f"signal row lacks {', '.join(missing)}")
        row = cls(**{k: v for k, v in item.items() if k in cls.__dataclass_fields__})
        for name in ("type", "program", "status", "milestone"):
            if not isinstance(getattr(row, name), str):
                raise TypeError(f"signal row {name} must be a string")
        for name in ("moved", "milestone_moved", "parked", "backfilled"):
            if not isinstance(getattr(row, name), bool):
                raise TypeError(f"signal row {name} must be true or false")
        for name in ("commits", "homes", "tasks", "state_lines"):
            v = getattr(row, name)
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                raise TypeError(f"signal row {name} must be a non-negative integer")
        if not isinstance(row.repo_dirs, dict) or not all(isinstance(k, str) and isinstance(v, list) and all(isinstance(x, str) for x in v)
                                                          for k, v in row.repo_dirs.items()):
            raise TypeError("signal row repo_dirs must map repo names to lists of strings")
        if not isinstance(row.people, list) or not all(isinstance(x, str) for x in row.people):
            raise TypeError("signal row people must be a list of strings")
        if not isinstance(row.capture_tokens, dict) or not all(isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and v >= 0
                                                               for k, v in row.capture_tokens.items()):
            raise TypeError("signal row capture_tokens must map tokens to non-negative integers")
        return row


def rows_from_json(raw: object) -> dict[str, SignalRow]:
    """``{page: row}`` read from JSON; a TypeError names what is wrong."""
    if not isinstance(raw, dict) or not all(isinstance(k, str) for k in raw):
        raise TypeError("signal rows must map page names to rows")
    return {k: SignalRow.from_json(v) for k, v in raw.items()}


def is_iso_week(week: str) -> bool:
    """A ``YYYY-Www`` that exists in its ISO year (2026-W53 does, 2027-W53 does not)."""
    try:
        dt.date.fromisocalendar(int(week[:4]), int(week[6:]), 1)
    except ValueError:
        return False
    return True


def weeks_from_json(raw: object) -> dict[str, dict[str, SignalRow]]:
    """``{week: {page: row}}`` read from JSON; a week key that is not YYYY-Www is a TypeError."""
    if not isinstance(raw, dict):
        raise TypeError("weeks must be an object")
    for k in raw:
        if not isinstance(k, str) or not WEEK_RX.fullmatch(k) or not is_iso_week(k):
            raise TypeError(f"{k!r} is not a week (YYYY-Www)")
    return {k: rows_from_json(v) for k, v in raw.items()}


def is_routed_id(value: object) -> bool:
    """A routed row's mail id: a string or an integer, never a bool."""
    return isinstance(value, (str, int)) and not isinstance(value, bool)


def check_routed_rows(raw: object) -> list[dict]:
    """``WeeklyData.routed_rows`` read from a pack: ``{id, subject, pages, people}`` with string subject and string lists."""
    if not isinstance(raw, list):
        raise TypeError("routed_rows must be a list")
    for r in raw:
        if not isinstance(r, dict) or not is_routed_id(r.get("id")) or not isinstance(r.get("subject"), str) or not all(
                isinstance(r.get(k), list) and all(isinstance(x, str) for x in r[k]) for k in ("pages", "people")):
            raise TypeError("routed_rows entry needs an id (string or integer), a string subject and string lists pages and people")
    return raw


# ---------------------------------------------------------- vault lookups ----
def nfc(s: str) -> str:
    """macOS file names come back decomposed (NFD) and typed text is composed (NFC): compare in NFC."""
    return unicodedata.normalize("NFC", s)


@dataclass
class VaultNotes:
    """One pass over the vault: note basenames (NFC) to paths (None when two notes share one), the ``type: person`` pages by
    casefolded stem, and their names and aliases for typed mentions. Built once per run, only when a person link or a routed
    row needs it; a file whose real path is outside the vault is not indexed."""
    paths: dict[str, Path | None] = field(default_factory=dict)
    folded: dict[str, str | None] = field(default_factory=dict)   # casefolded stem -> stem (None when two stems fold together)
    people: dict[str, str] = field(default_factory=dict)          # casefolded name or alias (no @) -> "@<page name>"
    persons: dict[str, str] = field(default_factory=dict)         # casefolded "@stem" of a type: person page -> "@<page name>"

    def note_path(self, name: str) -> Path | None:
        """A note by basename, exactly or else case-insensitively (as Obsidian resolves a link)."""
        stem = nfc(name.strip())
        stem = stem[:-3] if stem.endswith(".md") else stem
        if stem in self.paths:
            return self.paths[stem]
        canon = self.folded.get(stem.casefold())
        return self.paths.get(canon) if canon else None

    def person(self, link: str) -> str | None:
        """The canonical ``@Stem`` of the person page a ``[[@name]]`` link resolves to (case-insensitive), or None."""
        return self.persons.get(nfc(link.strip()).casefold())


def index_vault(cfg: Config, hygiene: list[str]) -> VaultNotes:
    out = VaultNotes()
    root = cfg.vault.resolve()
    for d, dirs, files in os.walk(root):   # followlinks=False: a symlinked directory is never descended
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in SKIP_DIRS)
        for f in sorted(files):
            if not f.endswith(".md"):
                continue
            path = Path(d) / f
            try:
                if not path.resolve(strict=True).is_relative_to(root):
                    continue   # a symlink out of the vault is not the vault's note
            except (OSError, RuntimeError):
                continue
            stem = nfc(f[:-3])
            out.paths[stem] = None if stem in out.paths else path
            key = stem.casefold()
            out.folded[key] = None if key in out.folded and out.folded[key] != stem else stem
    stems: dict[str, str] = {}
    aliases: dict[str, set[str]] = {}
    for stem, path in out.paths.items():
        if not stem.startswith("@") or path is None:
            continue
        try:
            page = Page.read(path)
            kind, names = page.get("type"), page.get_list("aliases")
        except NoFrontmatter:
            continue
        except (PortfolioError, OSError) as e:
            hygiene.append(f"{stem}: {e}; not read as a person")
            continue
        if kind != "person":   # a company, a clipping named "@handle - title" or any other @ note is no person
            continue
        out.persons[stem.casefold()] = stem
        stems[stem[1:].strip().casefold()] = stem
        for name in names:
            key = nfc(name).strip().lstrip("@").strip().casefold()
            if key:
                aliases.setdefault(key, set()).add(stem)
    out.people = dict(stems)
    for key, owners in aliases.items():   # an exact page name always wins; an alias two pages claim names nobody
        if key not in stems and len(owners) == 1:
            out.people[key] = next(iter(owners))
    return out


def person_links(text: str) -> list[str]:
    """Every ``[[@Name]]`` target in ``text`` (alias and heading parts dropped, NFC), in order of first appearance."""
    return list(dict.fromkeys(nfc(m.group(1).strip()) for m in PERSON_LINK_RX.finditer(text)))


def subject_people(subject: str, index: VaultNotes) -> list[str]:
    """People named in a capture subject: ``[[@Name]]`` links that resolve to a person page, and each typed ``@`` mention
    resolved to the longest run of words (up to the first , ; : ( ) [ ] | < >) that is a person page's name or alias.
    Anything that resolves to no person page is dropped."""
    found = [hit for x in person_links(subject) if (hit := index.person(x))]
    text = nfc(PERSON_LINK_RX.sub(" ", subject))
    for m in MENTION_RX.finditer(text):
        words = MENTION_STOP_RX.split(text[m.end():], maxsplit=1)[0].split()[:MENTION_MAX_WORDS]
        for k in range(len(words), 0, -1):
            cand = " ".join(words[:k]).rstrip(".,'!?-").casefold()
            if cand in index.people:
                found.append(index.people[cand])
                break
    return list(dict.fromkeys(found))


def subject_token(subject: str, leaf_words: set[str], type_words: set[str]) -> str | None:
    """The capture token of a routed subject, casefolded: the ``<token>:`` prefix (the scope word after the last comma of
    ``Type, scope: title``), or the first word when it names a leaf page. A token starts with a letter; a capture type word
    or a URL scheme is no token."""
    s = REPLY_PREFIX_RX.sub("", subject)
    head, sep, rest = s.partition(":")
    if sep and not rest.startswith("//") and "\n" not in head:
        word = head.rsplit(",", 1)[-1].strip()
        if TOKEN_RX.fullmatch(word) and word.casefold() not in type_words:
            return word.casefold()
    m = FIRST_WORD_RX.match(s)
    if m and m.group(1).casefold() in leaf_words:
        return m.group(1).casefold()
    return None


def resolve_scope(scope: object, names: dict[str, str]) -> str | None:
    """The page a routed row's scope names: the page name, the last part of a ``Program - X › Project - Y`` label, a
    ``[[link]]``, an alias or the name without its prefix (``names`` maps each casefolded word to its page)."""
    if not isinstance(scope, str) or not scope.strip():
        return None
    s = scope.strip()
    if "›" in s:
        s = s.rsplit("›", 1)[-1].strip()
    if s.startswith("[[") and s.endswith("]]"):
        s = s[2:-2].split("|", 1)[0].split("#", 1)[0].strip()
    return names.get(s.casefold())


def page_words(data: WeeklyData) -> dict[str, str]:
    """Casefolded page name, name without ``Project - ``/``Program - `` and each alias → the page; an ambiguous word maps to nothing."""
    out: dict[str, str] = {}
    clash: set[str] = set()
    for p in data.projects:
        words = {p.name, *p.aliases}
        if " - " in p.name:
            words.add(p.name.split(" - ", 1)[1])
        for w in words:
            k = w.strip().casefold()
            if not k:
                continue
            if k in out and out[k] != p.name:
                clash.add(k)
            out[k] = p.name
    for k in clash:   # an exact page name always wins over an alias of another page
        owner = next((p.name for p in data.projects if p.name.casefold() == k), None)
        if owner is None:
            del out[k]
        else:
            out[k] = owner
    return out


def note_projects(path: Path | None, leaves: set[str]) -> list[str] | None:
    """The leaf pages a filed note's ``project:`` names, each once, programs dropped; None when the note cannot be read."""
    if path is None:
        return None
    try:
        page = Page.read(path)
        raw = page.get_list("project")
    except (PortfolioError, OSError):
        return None
    return [t for t in dict.fromkeys(parse_link_target(v) for v in raw) if t in leaves]


def collect_structure_inputs(cfg: Config, data: WeeklyData) -> None:
    """What the signals need from beyond the collected pages: company links leave ``ProjectInfo.people``, and each routed
    queue row becomes ``{id, subject, pages, people}``. A row's pages are the leaves its filed note's ``project:`` names
    (one index of note basenames per run); a note that is missing, unreadable or names no leaf falls back to the scope."""
    routed = [r for r in ((data.queue or {}).get("routed") or []) if isinstance(r, dict) and isinstance(r.get("subject"), str)]
    if not routed and not any(p.people for p in data.projects):
        data.routed_rows = []
        return
    index = index_vault(cfg, data.hygiene)
    for p in data.projects:
        p.people = sorted({hit for x in p.people if (hit := index.person(x))})   # only a link to a type: person page, by its canonical stem
    words = page_words(data)
    leaves = {p.name for p in data.projects if p.type == "project"}
    rows = []
    for r in routed:
        note = r.get("note")
        pages = None
        if isinstance(note, str) and note.strip():
            pages = note_projects(index.note_path(note), leaves)
        if not pages:
            scoped = resolve_scope(r.get("scope"), words)
            pages = [scoped] if scoped else []
        rows.append({"id": r.get("id"), "subject": r["subject"], "pages": pages,
                     "people": subject_people(r["subject"], index)})
    data.routed_rows = rows


def repo_short_names(keys: list[str]) -> dict[str, str]:
    """Each of one project's repo paths → its directory name, plus 6 hex of the resolved path when two of them share a name."""
    base = {k: Path(k).name for k in keys}
    counts: dict[str, int] = {}
    for b in base.values():
        counts[b] = counts.get(b, 0) + 1
    return {k: b if counts[b] == 1 else f"{b}-{hashlib.sha256(os.path.realpath(k).encode()).hexdigest()[:6]}" for k, b in base.items()}


def count_homes(repos: list[str]) -> int:
    """``repos:`` entries counted once per resolved directory; a bare name (a label for a public repo) counts as itself."""
    seen = set()
    for entry in repos:
        if not entry.strip():
            continue
        p = resolve_repo(entry.strip())
        seen.add(os.path.realpath(p) if p is not None else entry.strip())
    return len(seen)


def collect_signals(data: WeeklyData, week: str, type_words: frozenset[str] | set[str] = frozenset()) -> dict[str, SignalRow]:
    """This week's row for every project and program page in ``data``, from the collected data (``routed_rows`` resolved by
    ``collect_structure_inputs``). ``type_words`` are the capture grammar's type words, never read as a capture token; a
    token that names the target page itself is its routing scope, not a stream, and is dropped."""
    if week != data.week:
        raise PortfolioError(2, f"signals for {week} asked of the data of {data.week}")
    moved: dict[str, list] = {}
    for r in data.moved:
        moved.setdefault(r.page, []).append(r)
    words = page_words(data)
    leaf_words = {k for k, page in words.items() if any(p.name == page and p.type == "project" for p in data.projects)}
    types = {w.casefold() for w in type_words}
    routed_people: dict[str, list[str]] = {}
    tokens: dict[str, dict[str, int]] = {}
    seen: set[tuple[str, str]] = set()
    for item in data.routed_rows:
        tok = subject_token(item["subject"], leaf_words, types)
        for page in dict.fromkeys(item["pages"]):
            key = (f"{type(item['id']).__name__}:{item['id']}", page)
            if key in seen:   # the M3.5 split gives every child of a mail the mail's id and subject: one mail counts once per page
                continue
            seen.add(key)
            routed_people.setdefault(page, []).extend(item["people"])
            if tok is not None and words.get(tok) != page:
                tokens.setdefault(page, {})
                tokens[page][tok] = tokens[page].get(tok, 0) + 1
    rows: dict[str, SignalRow] = {}
    for p in data.projects:
        repo_dirs: dict[str, set[str]] = {}
        commits = 0
        own = sorted(repo for repo, pages in data.repo_pages.items() if p.name in pages)
        short = repo_short_names(own)   # the clash check is per project: another page's repo never renames this page's key
        for repo in own:
            commits += len(data.commits.get(repo, []))
            dirs = data.repo_dirs.get(repo, [])
            if dirs:
                repo_dirs.setdefault(short[repo], set()).update(dirs)
        rows[p.name] = SignalRow(
            type=p.type, program=p.program or "", status=p.status or "",
            moved=bool(moved.get(p.name)), milestone=p.milestone,
            milestone_moved=any(r.field == "milestone" for r in moved.get(p.name, [])),
            repo_dirs={k: sorted(v) for k, v in sorted(repo_dirs.items())}, commits=commits,
            homes=count_homes(p.repos),
            people=sorted(set(p.people) | set(routed_people.get(p.name, []))),
            capture_tokens=dict(sorted(tokens.get(p.name, {}).items())),
            tasks=p.tasks, state_lines=p.state_lines, parked=PARKED_MARK in p.milestone)
    return rows


# ------------------------------------------------------------------ store ----
def store_path(cfg: Config) -> Path:
    return cfg.vault / cfg.weekly.weekly_dir / cfg.structure.store


def load_store(cfg: Config, text: str | None = None) -> tuple[dict[str, dict[str, SignalRow]], str | None]:
    """The store's weeks and the exact text they were read from (None when the file is absent). Not that shape: exit 4."""
    path = store_path(cfg)
    if text is None:
        if not path.exists() and not path.is_symlink():
            return {}, None
        if path.is_symlink() or not path.resolve().is_relative_to(cfg.vault.resolve()):
            raise PortfolioError(4, f"{path.name} is a symlink or resolves outside the vault; replace it with the file itself")
        try:
            text = read_exact(path)
        except (OSError, PortfolioError) as e:
            raise PortfolioError(4, f"{path.name} cannot be read ({e}); fix it by hand")
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as e:
        raise PortfolioError(4, f"{path.name} is not valid JSON ({e}); fix it by hand")
    version = raw.get("version") if isinstance(raw, dict) else None
    if not isinstance(version, int) or isinstance(version, bool) or version != STORE_VERSION:
        raise PortfolioError(4, f"{path.name} is not a version {STORE_VERSION} signal store; fix it by hand")
    try:
        return weeks_from_json(raw.get("weeks")), text
    except TypeError as e:
        raise PortfolioError(4, f"{path.name}: {e}; fix it by hand")


def append_week(weeks: dict[str, dict[str, SignalRow]], week: str, rows: dict[str, SignalRow], keep_weeks: int) -> dict[str, dict[str, SignalRow]]:
    """A new weeks map with ``week``'s rows set, trimmed to the newest ``keep_weeks``. A week that already holds any rendered
    row is left exactly as stored: a re-render never records today's state (a later page, a later count) as that week's.
    A week holding only backfilled rows takes the rendered rows whole."""
    out = dict(weeks)
    if not any(not r.backfilled for r in out.get(week, {}).values()):
        out[week] = dict(sorted(rows.items()))
    return {w: out[w] for w in sorted(out)[-keep_weeks:]}


def dump_store(weeks: dict[str, dict[str, SignalRow]]) -> str:
    return json.dumps({"version": STORE_VERSION, "weeks": {w: {p: asdict(r) for p, r in rows.items()} for w, rows in weeks.items()}},
                      indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def store_note(e: PortfolioError) -> str:
    """The one hygiene line a malformed store gives, the same at collect and at write so it is listed once."""
    return f"{STORE_NOTE_PREFIX}{e}; nothing stored or scored this week, the file is left as it is"


def has_rendered_row(rows: dict[str, SignalRow]) -> bool:
    """A week a render wrote: any row not backfilled, or no row at all (a render that found no page)."""
    return not rows or any(not r.backfilled for r in rows.values())


def window_before(weeks: dict[str, dict[str, SignalRow]], week: str, n: int) -> dict[str, dict[str, SignalRow]]:
    """The newest ``n`` stored weeks before ``week`` that hold a row from a render, keyed by ISO week, so the scorer can see
    a gap as a missing key; a backfilled week never takes a rendered week's place (a re-render never reads its own week's
    earlier rows). The store's ``keep_weeks`` bounds how far back this reaches."""
    earlier = sorted(w for w in weeks if w < week and has_rendered_row(weeks[w]))
    return {w: weeks[w] for w in earlier[-n:]} if n > 0 else {}


def plan_store_change(cfg: Config, week: str, rows: dict[str, SignalRow], hygiene: list[str]) -> Change | None:
    """The store write for the render's change set. The store's hygiene line is re-derived from the file as it is now (a
    pack frozen with a malformed store that has since been fixed loses the line, and the reverse gains it); a malformed
    store is not written; a week already holding every rendered row is no change."""
    hygiene[:] = [h for h in hygiene if not h.startswith(STORE_NOTE_PREFIX)]
    try:
        weeks, before = load_store(cfg)
    except PortfolioError as e:
        hygiene.append(store_note(e))
        return None
    after = dump_store(append_week(weeks, week, rows, cfg.structure.keep_weeks))
    return None if after == before else Change(store_path(cfg), before, after)


# --------------------------------------------------------------- backfill ----
def backfill_milestone(page: Page, heading: str, sunday, today_value: str) -> str:
    """The milestone as it stood on ``sunday``: the newest milestone row up to it; before every row, the From value of the
    oldest later row; with no milestone row at all, today's value."""
    import portfolio_weekly as pw
    oldest_later = None
    for h in pw.iter_history_rows(page, heading):   # newest first
        f_to, v_to = pw.split_field(h.get("to", ""))
        f_from, _ = pw.split_field(h.get("from", ""))
        d = parse_date(h.get("date"))
        if "milestone" not in (f_to, f_from) or d is None:
            continue
        if d <= sunday:
            return v_to
        oldest_later = h
    if oldest_later is None:
        return today_value
    return pw.split_field(oldest_later.get("from", ""))[1]


def backfill_row(cfg: Config, week: str, git_dir: Path | None = None, today: str | None = None, apply: bool = True) -> dict[str, SignalRow]:
    """Write ``week``'s rows with ``backfilled: true`` from history rows and git only: ``moved``, ``milestone_moved``,
    ``milestone`` (see ``backfill_milestone``), ``repo_dirs``, ``commits`` and ``homes`` for that week; ``tasks``,
    ``state_lines`` and page ``people`` as of today; ``capture_tokens`` empty. ``apply=False`` returns the rows and writes
    nothing. Refused with exit 2 for a week after the current one (``today``, default the real date), 3 when the week has rows from a render, 6 when a repo's git log fails (a count of 0 would be a lie), 4 on a malformed store."""
    import portfolio_weekly as pw   # the collectors; imported here because portfolio_weekly imports this module

    w = pw.parse_week(week)
    current = pw.week_of(pw.parse_date(today) or dt.date.today())
    if w.monday > current.monday:
        raise PortfolioError(2, f"{w.iso} is after the current week {current.iso}; a backfill reads what happened, never a future week")
    weeks, _ = load_store(cfg)
    if any(not r.backfilled for r in weeks.get(w.iso, {}).values()):
        raise PortfolioError(3, f"up to date: {w.iso} has rows from a render; a backfill never replaces them")
    if w.iso not in sorted(set(weeks) | {w.iso})[-cfg.structure.keep_weeks:]:
        raise PortfolioError(2, f"{w.iso} is older than the {cfg.structure.keep_weeks} weeks the store keeps; its row would be trimmed at once")
    data = pw.WeeklyData(w.iso, w.monday.isoformat(), w.sunday.isoformat(), today or w.sunday.isoformat(), False)
    pages, by_name = pw.collect_projects(cfg, data)
    pw.collect_moves_and_inputs(cfg, pages, w, data)
    pw.collect_commits(w, data)
    if data.repo_errors:
        raise PortfolioError(6, f"backfill of {w.iso} refused, git could not read every repo: {'; '.join(data.repo_errors)}")
    pw.collect_tasks(cfg, w, None, data)
    collect_structure_inputs(cfg, data)
    rows = collect_signals(data, w.iso)
    for name, row in rows.items():
        row.backfilled = True
        row.capture_tokens = {}
        page = by_name.get(name)
        if page is not None:
            row.milestone = backfill_milestone(page, cfg.history_heading, w.sunday, row.milestone)
        row.parked = PARKED_MARK in row.milestone

    def write() -> None:   # re-read under the lock, so a render that wrote meanwhile is never overwritten
        weeks_now, before = load_store(cfg)
        if any(not r.backfilled for r in weeks_now.get(w.iso, {}).values()):
            raise PortfolioError(3, f"up to date: {w.iso} has rows from a render; a backfill never replaces them")
        kept = {k: v for k, v in weeks_now.items() if k != w.iso}   # earlier backfilled rows of the week are replaced whole
        weeks_after = append_week(kept, w.iso, rows, cfg.structure.keep_weeks)
        if w.iso not in weeks_after:
            raise PortfolioError(2, f"{w.iso} is older than the {cfg.structure.keep_weeks} weeks the store keeps; its row would be trimmed at once")
        after = dump_store(weeks_after)
        if after == before:
            return   # the store already says this: no tag, no write
        change = Change(store_path(cfg), before, after)
        if git_dir is not None:
            verify_unchanged([change])
            tag_mirror(cfg, "signals", [change.path])
        write_changes([change])

    if not apply:
        return rows
    if git_dir is None:
        write()
    else:
        with MirrorLock(git_dir):
            write()
    return rows


# ----------------------------------------------------------------- scorer ----
TRACK_ID = "milestone"          # a page's milestone moves in the window are one track
SIGNAL_NAMES = ("streams", "homes", "stakeholders", "captures", "weight", "pause")
SUPPRESS_STRUCTURE = "structure:"
SUPPRESS_REVIVE = "revive:"


@dataclass
class Signals:
    """One page's six structure signals over its scored window, with the evidence each one rests on."""
    page: str
    status: str                                  # the page's status in its newest scored row
    weeks: list[str]                             # the scored weeks, oldest first
    streams: list[list[str]]                     # clusters of stream ids (``milestone``, ``repo:dir``), each sorted, ordered by first week
    homes: int
    stakeholders: list[str]
    captures: dict[str, int]                     # token -> captures summed over the window
    tasks: int                                   # the largest task count in the window
    state_lines: int
    parked: list[str]                            # the parked milestones seen, oldest first
    milestones: list[str]                        # the milestone texts the track moved to, oldest first
    fired: list[str]                             # the SIGNAL_NAMES at threshold, in that order


@dataclass
class Candidate:
    page: str
    signals: Signals


def scored_rows(window: dict[str, dict[str, SignalRow]], page: str, n: int, keep=lambda r: True) -> list[tuple[str, SignalRow]]:
    """The page's newest ``n`` rows that came from a render and pass ``keep``, oldest first; backfilled rows are never scored."""
    rows = [(w, rows[page]) for w, rows in sorted(window.items()) if page in rows and not rows[page].backfilled and keep(rows[page])]
    return rows[-n:] if n > 0 else []


def newest_rendered(window: dict[str, dict[str, SignalRow]]) -> dict[str, SignalRow]:
    """The rendered rows of the newest week that has any: what each page is now (type, program, status)."""
    weeks = [w for w in sorted(window) if has_rendered_row(window[w])]
    return {p: r for p, r in window[weeks[-1]].items() if not r.backfilled} if weeks else {}


def stream_clusters(rows: list[tuple[str, SignalRow]]) -> list[list[str]]:
    """Stream ids and the weeks each was active in: the milestone track (the weeks a milestone moved) and every ``repo:dir`` a
    commit touched (root files never reach ``repo_dirs``). Ids whose active weeks intersect are one stream; the clusters left
    have pairwise disjoint weeks."""
    active: dict[str, set[str]] = {}
    for week, row in rows:
        if row.milestone_moved:
            active.setdefault(TRACK_ID, set()).add(week)
        for repo, dirs in row.repo_dirs.items():
            for d in dirs:
                active.setdefault(f"{repo}:{d}", set()).add(week)
    clusters: list[tuple[set[str], set[str]]] = []   # (ids, weeks)
    for sid in sorted(active):
        ids, weeks = {sid}, set(active[sid])
        keep = []
        for c_ids, c_weeks in clusters:
            if c_weeks & weeks:
                ids |= c_ids
                weeks |= c_weeks
            else:
                keep.append((c_ids, c_weeks))
        clusters = keep + [(ids, weeks)]
    clusters.sort(key=lambda c: (min(c[1]), sorted(c[0])))
    return [sorted(ids, key=lambda i: (i != TRACK_ID, i)) for ids, _ in clusters]


def score(window: dict[str, dict[str, SignalRow]], cfg: Config) -> dict[str, Signals]:
    """Each leaf page of the window's newest rendered week with ``[structure].weeks`` rendered rows as a leaf in ``window``
    (``{week: {page: row}}``), scored on its newest ``weeks`` of them; a page with fewer is not scored, and neither is one
    gone or no longer a leaf in the newest week (renamed, split into a program), nor a program folded into a leaf until it
    has that many leaf rows. Every threshold is reached at ``>=`` its config value. Pure: the window is all it reads."""
    s = cfg.structure
    pages = sorted(p for p, r in newest_rendered(window).items() if r.type == "project")
    out: dict[str, Signals] = {}
    for page in pages:
        rows = scored_rows(window, page, s.weeks, lambda r: r.type == "project")
        if len(rows) < s.weeks:
            continue
        streams = stream_clusters(rows)
        captures: dict[str, int] = {}
        for _, r in rows:
            for tok, n in r.capture_tokens.items():
                captures[tok] = captures.get(tok, 0) + n
        people = sorted({x for _, r in rows for x in r.people})
        milestones = list(dict.fromkeys(r.milestone for _, r in rows if r.milestone_moved and r.milestone))
        parked = list(dict.fromkeys(r.milestone for _, r in rows if r.parked))
        sig = Signals(page=page, status=rows[-1][1].status, weeks=[w for w, _ in rows], streams=streams,
                      homes=max(r.homes for _, r in rows), stakeholders=people, captures=dict(sorted(captures.items())),
                      tasks=max(r.tasks for _, r in rows), state_lines=max(r.state_lines for _, r in rows), parked=parked,
                      milestones=milestones, fired=[])
        hits = {"streams": len(streams) >= s.streams, "homes": sig.homes >= s.homes, "stakeholders": len(people) >= s.stakeholders,
                "captures": max(captures.values(), default=0) >= s.captures, "weight": sig.tasks >= s.tasks or sig.state_lines >= s.state_lines,
                "pause": bool(parked)}
        sig.fired = [n for n in SIGNAL_NAMES if hits[n]]
        out[page] = sig
    return out


def is_suppressed_until(suppressed: dict[str, str], key: str, today: str) -> bool:
    """A ``suppressed.json`` key (namespaced) whose date has not passed: it holds on its last day."""
    until, t = parse_date(suppressed.get(key)), parse_date(today)
    return until is not None and t is not None and until >= t


def candidates(scores: dict[str, Signals], suppressed: dict[str, str], today: str, min_signals: int = 3) -> list[Candidate]:
    """Active leaves with ``min_signals`` or more signals at threshold, by page name; a page the user answered
    ``candidate [[X]] no`` for (``structure:X`` in ``suppressed``) stays out until its date. Never restructures."""
    return [Candidate(page, sig) for page, sig in sorted(scores.items())
            if sig.status == "active" and len(sig.fired) >= min_signals
            and not is_suppressed_until(suppressed, SUPPRESS_STRUCTURE + page, today)]


@dataclass
class FoldBack:
    program: str
    active: str                                  # the one leaf that moved or committed
    idle: list[str]                              # the leaves that did neither
    weeks: list[str]                             # the weeks judged, oldest first


def is_idle(row: SignalRow) -> bool:
    return not row.moved and row.commits == 0


def fold_back_candidates(window: dict[str, dict[str, SignalRow]], cfg: Config) -> list[FoldBack]:
    """Programs with two or more open leaves (``type: project`` children only, nested programs not counted; status not
    completed or archived, as the newest rendered week's rows say) where, over each leaf's newest ``[structure].idle_weeks``
    rendered rows as an open leaf of that program, every leaf but exactly one has ``moved`` false and ``commits`` 0 every
    week. A program whose leaves do not all have that many such rows (a leaf moved in lately) is not judged."""
    n = cfg.structure.idle_weeks
    newest = newest_rendered(window)
    programs = sorted(p for p, r in newest.items() if r.type == "program")
    out: list[FoldBack] = []
    for prog in programs:
        is_open_leaf = lambda r, prog=prog: r.type == "project" and r.program == prog and r.status not in ("completed", "archived")   # noqa: E731
        leaves = sorted(p for p, r in newest.items() if is_open_leaf(r))
        if len(leaves) < 2:
            continue
        rows = {leaf: scored_rows(window, leaf, n, is_open_leaf) for leaf in leaves}
        if any(len(r) < n for r in rows.values()):
            continue
        busy = [leaf for leaf in leaves if not all(is_idle(r) for _, r in rows[leaf])]
        if len(busy) == 1:
            weeks = sorted({w for r in rows.values() for w, _ in r})
            out.append(FoldBack(prog, busy[0], [leaf for leaf in leaves if leaf != busy[0]], weeks))
    return out


def name_only_programs(data: WeeklyData) -> list[tuple[str, list[str]]]:
    """Programs with fewer than two children that are not archived (leaves or nested programs), the count lint warns on:
    ``(program, [children])``, listed only, never restructured."""
    programs = sorted(p.name for p in data.projects if p.type == "program")
    children: dict[str, list[str]] = {p: [] for p in programs}
    for p in data.projects:
        if p.program in children and p.status != "archived":
            children[p.program].append(p.name)
    return [(prog, sorted(children[prog])) for prog in programs if len(children[prog]) < 2]

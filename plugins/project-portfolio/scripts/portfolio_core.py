"""Core of the project-portfolio plugin: config, frontmatter pages, history table, daily note, mirror lock, git and the all-or-none writer.

Shared by the CLI (``portfolio.py``) and the reports (``portfolio_report.py``). No argument parsing or dispatch lives here.
"""
from __future__ import annotations

import datetime as dt
import difflib
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

DEFAULT_CONFIG = Path.home() / ".mstack" / "project-portfolio" / "config.toml"
REQUIRED_KEYS = {
    "vault": ["path", "git_dir", "projects_dir", "archived_dir", "daily_notes_dir",
              "daily_notes_heading", "register_page"],
    "pages": ["project_prefix", "program_prefix"],
    "vocab": ["statuses", "areas", "history_heading", "inputs_heading"],
}
PAGE_TYPES = ("project", "program")
# [triage] is optional: these defaults apply when the section or a key is absent. The user's file adds private aliases.
TRIAGE_DEFAULTS = {
    "type_aliases": {
        "clip": ["clip"],
        "idea": ["idea"],
        "bizidea": ["bizidea", "biz idea", "business idea"],
        "lesson": ["lesson", "lesson learned"],
        "todo": ["todo", "to do", "to-do", "task"],
        "note": ["note", "notes"],
    },
    "tasks_dir": "Notes/Projects/Tasks",
    "ideas_dir": "Notes/Projects/Ideas",
    "lessons_dir": "Notes/Projects/Lessons",
    "biz_ideas_dir": "Notes",
    "clippings_dir": "Clippings",
    "daily_template": "Templates/Daily Note Template.md",
}
CAPTURE_TYPES = tuple(TRIAGE_DEFAULTS["type_aliases"])
# [capture] is optional (M3.5): how one mail splits into children and points.
CAPTURE_DEFAULTS = {"max_children": 6, "max_points": 20, "digest": "off",
                    # tags that say how a note arrived or that it waits for triage, not what it is about: a receipt leaves them out
                    "receipt_hidden_tags": ["clippings", "inbox", "x-post", "linkedin-post", "youtube", "article", "reading"]}
CAPTURE_INT_KEYS = ("max_children", "max_points")
CAPTURE_CEILINGS = {"max_children": 50, "max_points": 200}   # a receipt must stay readable; digest is read from phase 8d on
CAPTURE_DIGEST_VALUES = ("off", "daily")
# [interpret] is optional: the capture interpreter's switch and bounds. Off by default; the live config turns it on.
INTERPRET_DEFAULTS = {"mode": "off", "max_instructions": 5, "max_tasks": 10, "nearest_cutoff": 0.80, "index_chars": 24000, "notes_chars": 32000}
INTERPRET_MODES = ("off", "shadow", "on")
# [lessons], [ideas] and [structure] are optional (M4): lesson promotion targets, idea Why drafting, the structure signals.
LESSONS_DEFAULTS = {
    "memory_dir": "",                 # absolute, not a symlink; empty: the memory target is not applied
    "undo_dir": "",                   # absolute; required with memory_dir: the pre-write copies for the memory target
    "public_repos": [],               # absolute paths refused as repo-agents targets (a repo without `visibility: private` is refused anyway)
    "repo_heading": "## Lessons from the portfolio",
    "vault_heading": "### Lessons from the portfolio",
    "vault_before": "",               # a '## ' heading the vault section goes before; empty: at the end of the vault AGENTS.md
    "page_heading": "## Lessons",
    "vault_max": 40,
}
IDEAS_DEFAULTS = {"why_per_week": 3, "excerpt_chars": 600, "body_chars": 3000, "fragment_chars": 1200,
                  "exclude_dirs": []}   # vault-relative folders no excerpt is ever taken from
STRUCTURE_RESERVED = {".decisions-ledger.json", "suppressed.json"}   # the weekly dir's other state files: the signal store never takes their name
STRUCTURE_DEFAULTS = {
    "store": ".structure-signals.json",   # relative, under [weekly].dir
    "weeks": 6, "keep_weeks": 12, "min_signals": 3, "streams": 2, "homes": 2, "stakeholders": 2, "captures": 5, "tasks": 30,
    "state_lines": 40, "idle_weeks": 8,
}
# [weekly] and the per-type vocabularies are optional (M3): these defaults apply when the section or a key is absent.
WEEKLY_DEFAULTS = {
    "dir": "Notes/Projects/Weekly",
    "stale_task_days": 60,
    "proposal_cap": 10,
    "hygiene_cap": 10,
    "excerpt_lines": 60,
    "quiet_minutes": 30,
}
WEEKLY_INT_KEYS = ("stale_task_days", "proposal_cap", "hygiene_cap", "excerpt_lines", "quiet_minutes")
NOTE_VOCAB_DEFAULTS = {
    "task_statuses": ["inbox", "todo", "in-progress", "done", "dropped", "handed-off"],
    "idea_statuses": ["inbox", "exploring", "promoted", "parked", "dropped"],
    "lesson_statuses": ["inbox", "proposed", "approved", "promoted", "dropped"],
    "bys": ["user", "weekly", "triage", "user via weekly"],
}
NOTE_TYPES = ("idea", "task", "lesson")
PLAIN_WORD_RX = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _./-]*")
TRIAGE_PATH_KEYS = ("tasks_dir", "ideas_dir", "lessons_dir", "biz_ideas_dir", "clippings_dir", "daily_template")
RESERVED_ALIAS_WORDS = ("drop",)   # a correction's first word; an alias could never be typed
UMASK = os.umask(0)
os.umask(UMASK)   # read the process umask once; mkstemp creates 0600 files, new pages should match touch(1)
BOM = "﻿"


class PortfolioError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class NoFrontmatter(PortfolioError):
    """The file does not start with a frontmatter block, so it is not a portfolio page."""


def escape_cell(s: str) -> str:
    """Escape a value for a Markdown table cell: backslashes first, then pipes."""
    return s.replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


CONTROL_RX = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")   # C0, DEL, C1 (CSI \x9b included), line and paragraph separators
INVISIBLE_EXTRA = {"\u034f", "\u115f", "\u1160", "\u3164", "\uffa0"}   # combining grapheme joiner and Hangul fillers: not Cf, still blank
# A line's first non-space run that CommonMark or Obsidian reads as a block start: heading, quote, table, list, checkbox,
# thematic break or setext underline (one or more = or -), fence, HTML, Obsidian comment, link reference or footnote
# definition. The first character is written as an HTML entity.
LEAD_BLOCK_RX = re.compile(r"^(#{1,6}(?=\s|$)|[>|]|[*+-](?=\s|$)|\d{1,9}[.)](?=\s|$)|[=-]+\s*$|(?:[-*_]\s*){3,}$|`{3,}|~{3,}|:?-+:?(?:\s*\|\s*:?-+:?)+\s*$)")
ENTITY = {"#": "&#35;", ">": "&gt;", "|": "&#124;", "*": "&#42;", "+": "&#43;", "-": "&#45;", "_": "&#95;", "=": "&#61;",
          "`": "&#96;", "~": "&#126;", ":": "&#58;"}
HASHTAG_RX = re.compile(r"(^|(?<=\s))#(?=[\w/-]*[^\W\d])")   # Obsidian: a tag needs one non-digit anywhere, digits and _ may lead


def _is_invisible(ch: str) -> bool:
    return ch in INVISIBLE_EXTRA or unicodedata.category(ch) in ("Cf", "Co", "Cn")


def escape_untrusted(s: str) -> str:
    """Make one line of text quoted from a capture, a clip or a page inert inside a generated Markdown note.

    Line breaks, control and invisible characters (every format, private-use and unassigned code point, so zero-width, bidi
    and Unicode tag characters) go, so no normaliser can later undo the escaping; a leading block marker (heading, quote,
    table, list, numbered list, thematic break or setext underline, fence, HTML tag, Obsidian ``%%`` comment, link reference
    or footnote definition) has its first character written as an HTML entity so the text cannot start a block; every ``<``
    (inline HTML can hide text), every ``$`` (``$$`` opens a math block that runs to the next ``$$``), every ``%`` (``%%`` hides a comment), every ``[`` (wikilinks, embeds, checkboxes, reference definitions), every ``^`` (block ids and inline footnotes) and a ``#tag`` anywhere are written as entities too,
    so the text can neither link, embed, tick, hide a marker nor tag the generated note into a hub or base. Entities carry no backslash or pipe, so the result composes with ``escape_cell`` for a
    table cell, and escaping twice changes nothing more. Structure, not escaping, keeps untrusted text out of the block the
    decisions parser reads: it is never rendered below the marker.
    """
    s = "".join(ch for ch in CONTROL_RX.sub(" ", s) if not _is_invisible(ch)).strip()
    # Whole characters, never pairs: a pair replace scans without overlap, so "%%%" and "[[[" would each leave a live marker.
    for ch, ent in (("<", "&lt;"), ("$", "&#36;"), ("%", "&#37;"), ("[", "&#91;"), ("^", "&#94;")):
        s = s.replace(ch, ent)
    s = HASHTAG_RX.sub(r"\1&#35;", s)
    m = LEAD_BLOCK_RX.match(s)
    if m:
        s = ENTITY[s[0]] + s[1:] if s[0] in ENTITY else s
    s = re.sub(r"^(\d{1,9})([.)])(?=\s|$)", lambda m: m.group(1) + ("&#46;" if m.group(2) == "." else "&#41;"), s)
    return s


def norm_name(s: str) -> str:
    """The comparison form of a page or alias name: NFC, case-folded, ``[[ ]]`` (with any ``|alias`` or ``#heading``), a path
    prefix and a trailing ``.md`` removed, spaces collapsed."""
    s = unicodedata.normalize("NFC", s).strip()
    m = re.match(r"^\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]$", s)
    if m:
        s = m.group(1)
    s = re.sub(r"\s+", " ", s.split("/")[-1].casefold()).strip()
    if s.endswith(".md"):
        s = s[:-3].rstrip()
    return s


# ---------------------------------------------------------------- config ----
@dataclass
class TriageConfig:
    type_aliases: dict[str, list[str]]
    tasks_dir: str
    ideas_dir: str
    lessons_dir: str
    biz_ideas_dir: str
    clippings_dir: str
    daily_template: str


@dataclass
class CaptureConfig:
    max_children: int
    max_points: int
    digest: str
    receipt_hidden_tags: list[str] = field(default_factory=lambda: list(CAPTURE_DEFAULTS["receipt_hidden_tags"]))


@dataclass
class InterpretConfig:
    mode: str
    max_instructions: int
    max_tasks: int
    nearest_cutoff: float
    index_chars: int
    notes_chars: int


@dataclass
class WeeklyConfig:
    weekly_dir: str
    stale_task_days: int
    proposal_cap: int
    hygiene_cap: int
    excerpt_lines: int
    quiet_minutes: int


@dataclass
class LessonsConfig:
    memory_dir: str
    undo_dir: str
    public_repos: list[str]
    repo_heading: str
    vault_heading: str
    vault_before: str
    page_heading: str
    vault_max: int


@dataclass
class IdeasConfig:
    why_per_week: int
    excerpt_chars: int
    body_chars: int
    fragment_chars: int
    exclude_dirs: list[str] = field(default_factory=list)


@dataclass
class StructureConfig:
    store: str
    weeks: int
    keep_weeks: int
    min_signals: int
    streams: int
    homes: int
    stakeholders: int
    captures: int
    tasks: int
    state_lines: int
    idle_weeks: int


@dataclass
class Config:
    vault: Path
    git_dir: str
    projects_dir: str
    archived_dir: str
    daily_notes_dir: str
    daily_notes_heading: str
    register_page: str
    project_prefix: str
    program_prefix: str
    statuses: list[str]
    areas: list[str]
    history_heading: str
    inputs_heading: str
    triage: TriageConfig = field(default_factory=lambda: load_triage_section({}))
    weekly: WeeklyConfig = field(default_factory=lambda: load_weekly_section({}))
    capture: CaptureConfig = field(default_factory=lambda: load_capture_section({}))
    lessons: LessonsConfig = field(default_factory=lambda: load_lessons_section({}))
    ideas: IdeasConfig = field(default_factory=lambda: load_ideas_section({}))
    structure: StructureConfig = field(default_factory=lambda: load_structure_section({}))
    task_statuses: list[str] = field(default_factory=lambda: list(NOTE_VOCAB_DEFAULTS["task_statuses"]))
    idea_statuses: list[str] = field(default_factory=lambda: list(NOTE_VOCAB_DEFAULTS["idea_statuses"]))
    lesson_statuses: list[str] = field(default_factory=lambda: list(NOTE_VOCAB_DEFAULTS["lesson_statuses"]))
    bys: list[str] = field(default_factory=lambda: list(NOTE_VOCAB_DEFAULTS["bys"]))
    interpret: InterpretConfig = field(default_factory=lambda: load_interpret_section({}))

    def statuses_for(self, note_type: str) -> list[str]:
        """The status vocabulary of an idea, task or lesson note."""
        if note_type not in NOTE_TYPES:
            raise PortfolioError(2, f"no status vocabulary for note type {note_type!r}; types are {', '.join(NOTE_TYPES)}")
        return getattr(self, f"{note_type}_statuses")

    @property
    def projects(self) -> Path:
        return self.vault / self.projects_dir

    @property
    def archived(self) -> Path:
        return self.vault / self.archived_dir


def load_triage_section(data: dict, areas: list[str] = ()) -> TriageConfig:
    """The optional ``[triage]`` table merged over TRIAGE_DEFAULTS; aliases are lower-cased plain words that shadow no area and no reserved word."""
    if not isinstance(data, dict):
        raise PortfolioError(2, "config [triage] must be a table")
    unknown = set(data) - set(TRIAGE_DEFAULTS)
    if unknown:
        raise PortfolioError(2, f"config [triage] has unknown keys: {', '.join(sorted(unknown))}")
    dirs = {}
    for name in TRIAGE_PATH_KEYS:
        val = data.get(name, TRIAGE_DEFAULTS[name])
        parts = Path(val).parts if isinstance(val, str) else ()
        if not isinstance(val, str) or not parts or Path(val).is_absolute() or ".." in parts:
            raise PortfolioError(2, f"config triage.{name} must be a relative path inside the vault without '..', got {val!r}")
        dirs[name] = val
    aliases_in = data.get("type_aliases", {})
    if not isinstance(aliases_in, dict):
        raise PortfolioError(2, "config triage.type_aliases must be a table of type -> list of words")
    aliases: dict[str, list[str]] = {t: list(v) for t, v in TRIAGE_DEFAULTS["type_aliases"].items()}
    for t, words in aliases_in.items():
        if t not in CAPTURE_TYPES:
            raise PortfolioError(2, f"config triage.type_aliases names unknown type {t!r}; types are {', '.join(CAPTURE_TYPES)}")
        if not isinstance(words, list) or not all(isinstance(w, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]*", w) for w in words):
            raise PortfolioError(2, f"config triage.type_aliases.{t} must be a list of plain words")
        for w in words:
            if w.casefold() in {a.casefold() for a in areas} or w.casefold() in RESERVED_ALIAS_WORDS:
                raise PortfolioError(2, f"config triage.type_aliases.{t}: {w!r} is an area name or a reserved word and cannot be a type alias")
            if w.casefold() not in aliases[t]:
                aliases[t].append(w.casefold())
    seen: dict[str, str] = {}
    for t, words in aliases.items():
        for w in words:
            if w in seen and seen[w] != t:
                raise PortfolioError(2, f"config triage.type_aliases: {w!r} is listed under both {seen[w]} and {t}")
            seen[w] = t
    return TriageConfig(aliases, dirs["tasks_dir"], dirs["ideas_dir"], dirs["lessons_dir"], dirs["biz_ideas_dir"], dirs["clippings_dir"], dirs["daily_template"])


def load_capture_section(data: dict) -> CaptureConfig:
    """The optional ``[capture]`` table merged over CAPTURE_DEFAULTS: positive integers, a digest word and a list of tag names."""
    if not isinstance(data, dict):
        raise PortfolioError(2, "config [capture] must be a table")
    unknown = set(data) - set(CAPTURE_DEFAULTS)
    if unknown:
        raise PortfolioError(2, f"config [capture] has unknown keys: {', '.join(sorted(unknown))}")
    ints = {}
    for key in CAPTURE_INT_KEYS:
        val = data.get(key, CAPTURE_DEFAULTS[key])
        if isinstance(val, bool) or not isinstance(val, int) or not 1 <= val <= CAPTURE_CEILINGS[key]:
            raise PortfolioError(2, f"config capture.{key} must be a positive integer up to {CAPTURE_CEILINGS[key]}, got {val!r}")
        ints[key] = val
    digest = data.get("digest", CAPTURE_DEFAULTS["digest"])
    if digest not in CAPTURE_DIGEST_VALUES:
        raise PortfolioError(2, f"config capture.digest must be one of {', '.join(CAPTURE_DIGEST_VALUES)}, got {digest!r}")
    hidden = data.get("receipt_hidden_tags", CAPTURE_DEFAULTS["receipt_hidden_tags"])
    if not isinstance(hidden, list) or not all(isinstance(t, str) and t.strip() and not t.strip().startswith("#") for t in hidden):
        raise PortfolioError(2, f"config capture.receipt_hidden_tags must be a list of tag names without '#', got {hidden!r}")
    return CaptureConfig(digest=digest, receipt_hidden_tags=[t.strip() for t in hidden], **ints)


def load_interpret_section(data: dict) -> InterpretConfig:
    """The optional ``[interpret]`` table merged over INTERPRET_DEFAULTS: a mode word, positive integers and a cutoff in [0.5, 1.0]."""
    v = _section(data, "interpret", INTERPRET_DEFAULTS)
    if v["mode"] not in INTERPRET_MODES:
        raise PortfolioError(2, f"config interpret.mode must be one of {', '.join(INTERPRET_MODES)}, got {v['mode']!r}")
    cutoff = v["nearest_cutoff"]
    if isinstance(cutoff, bool) or not isinstance(cutoff, (int, float)) or not 0.5 <= cutoff <= 1.0:
        raise PortfolioError(2, f"config interpret.nearest_cutoff must be a number from 0.5 to 1.0, got {cutoff!r}")
    ints = _positive_ints("interpret", v, ("max_instructions", "max_tasks", "index_chars", "notes_chars"))
    return InterpretConfig(mode=v["mode"], nearest_cutoff=float(cutoff), **ints)


def load_weekly_section(data: dict) -> WeeklyConfig:
    """The optional ``[weekly]`` table merged over WEEKLY_DEFAULTS: one relative dir and positive integers."""
    if not isinstance(data, dict):
        raise PortfolioError(2, "config [weekly] must be a table")
    unknown = set(data) - set(WEEKLY_DEFAULTS)
    if unknown:
        raise PortfolioError(2, f"config [weekly] has unknown keys: {', '.join(sorted(unknown))}")
    d = data.get("dir", WEEKLY_DEFAULTS["dir"])
    parts = Path(d).parts if isinstance(d, str) else ()
    if not isinstance(d, str) or not parts or Path(d).is_absolute() or ".." in parts:
        raise PortfolioError(2, f"config weekly.dir must be a relative path inside the vault without '..', got {d!r}")
    ints = {}
    for key in WEEKLY_INT_KEYS:
        val = data.get(key, WEEKLY_DEFAULTS[key])
        if isinstance(val, bool) or not isinstance(val, int) or val < 1:
            raise PortfolioError(2, f"config weekly.{key} must be a positive integer, got {val!r}")
        ints[key] = val
    return WeeklyConfig(weekly_dir=d, **ints)


def _section(data, name: str, defaults: dict) -> dict:
    if not isinstance(data, dict):
        raise PortfolioError(2, f"config [{name}] must be a table")
    unknown = set(data) - set(defaults)
    if unknown:
        raise PortfolioError(2, f"config [{name}] has unknown keys: {', '.join(sorted(unknown))}")
    return {k: data.get(k, v) for k, v in defaults.items()}


def _positive_ints(name: str, vals: dict, keys) -> dict:
    out = {}
    for key in keys:
        val = vals[key]
        if isinstance(val, bool) or not isinstance(val, int) or val < 1:
            raise PortfolioError(2, f"config {name}.{key} must be a positive integer, got {val!r}")
        out[key] = val
    return out


def _real(name: str, path: Path) -> Path:
    """``path.resolve()``, with a symlink loop or a bad name refused as a config error rather than a crash."""
    try:
        return path.resolve()
    except (RuntimeError, ValueError, OSError) as e:
        raise PortfolioError(2, f"config {name} cannot be resolved: {e}") from None


def _absolute_dir(name: str, val) -> str:
    """An absolute directory path, or empty; never a symlink (a target that moves under the config is refused), never a file.
    Checked when the config loads; a writer checks again before it writes."""
    if not isinstance(val, str):
        raise PortfolioError(2, f"config {name} must be a string, got {val!r}")
    if not val:
        return ""
    if "\x00" in val:
        raise PortfolioError(2, f"config {name} must not contain a NUL byte")
    path = Path(val).expanduser()
    if not path.is_absolute():
        raise PortfolioError(2, f"config {name} must be an absolute path or empty, got {val!r}")
    if ".." in path.parts:
        raise PortfolioError(2, f"config {name} must not contain '..', got {val!r}")
    real = _real(name, path)
    if real != path or any(a.is_symlink() for a in (path, *path.parents)):   # resolve() leaves a symlink loop as it is
        raise PortfolioError(2, f"config {name} must not be or pass through a symlink, got {val!r}; use {str(real)!r}")
    if path.exists() and not path.is_dir():
        raise PortfolioError(2, f"config {name} exists and is not a directory: {val!r}")
    return str(path)


def _fold(path: Path) -> str:
    """A path's text as a case-insensitive, normalisation-insensitive disk sees it (macOS APFS by default)."""
    return unicodedata.normalize("NFC", str(path)).casefold().rstrip("/")


def _inside(path: Path, root: Path) -> bool:
    """``path`` is ``root`` or under it, on a disk that may ignore case and Unicode normalisation: the text is compared folded,
    and the nearest existing ancestor of ``path`` is compared with samefile against ``root`` (which catches firmlinks too)."""
    real_root = root.resolve()
    p, r = _fold(path), _fold(real_root)
    if p == r or p.startswith(r + "/"):
        return True
    if not real_root.exists():
        return False
    existing = next((a for a in (path, *path.parents) if a.exists()), None)
    return existing is not None and any(same_file(a, real_root) for a in (existing, *existing.parents))


def is_public_repo(cfg: Config, repo: Path) -> bool:
    """``repo`` is one of ``[lessons].public_repos`` however it is spelled (case, symlink, firmlink). Use this, never a string test."""
    return any(_inside(repo.expanduser(), Path(r)) and _inside(Path(r), repo.expanduser()) for r in cfg.lessons.public_repos)


def load_lessons_section(data: dict) -> LessonsConfig:
    """The optional ``[lessons]`` table (M4): where an approved lesson may land, and the headings it lands under."""
    v = _section(data, "lessons", LESSONS_DEFAULTS)
    memory_dir, undo_dir = _absolute_dir("lessons.memory_dir", v["memory_dir"]), _absolute_dir("lessons.undo_dir", v["undo_dir"])
    if memory_dir and not undo_dir:
        raise PortfolioError(2, "config lessons.undo_dir is required when lessons.memory_dir is set (the memory target's undo copies go there)")
    if memory_dir and undo_dir:
        m, u = Path(memory_dir), Path(undo_dir)
        if _inside(m, u) or _inside(u, m):
            raise PortfolioError(2, f"config lessons.undo_dir {undo_dir!r} and lessons.memory_dir {memory_dir!r} must not be the same or nested")
    repos = v["public_repos"]
    if not isinstance(repos, list) or not all(isinstance(r, str) and r and "\x00" not in r and Path(r).expanduser().is_absolute() for r in repos):
        raise PortfolioError(2, f"config lessons.public_repos must be a list of absolute paths, got {repos!r}")
    for key, level in (("repo_heading", "##"), ("vault_heading", "###"), ("vault_before", "##"), ("page_heading", "##")):
        val = v[key]
        if key == "vault_before" and val == "":
            continue
        if not isinstance(val, str) or not re.fullmatch(rf"{level} (?!#)[^\x00-\x1f\x7f\u2028\u2029]*\S", val):
            raise PortfolioError(2, f"config lessons.{key} must be a one-line '{level} ' heading, got {val!r}")
    ints = _positive_ints("lessons", v, ("vault_max",))
    # resolved, so a repo is matched by its real path whichever spelling the config or the project page uses
    return LessonsConfig(memory_dir, undo_dir, [str(_real("lessons.public_repos", Path(r).expanduser())) for r in repos], v["repo_heading"], v["vault_heading"],
                         v["vault_before"], v["page_heading"], ints["vault_max"])


def load_ideas_section(data: dict) -> IdeasConfig:
    """The optional ``[ideas]`` table (M4): how many ideas get a Why drafted a week, and the excerpt and fragment sizes."""
    v = _section(data, "ideas", IDEAS_DEFAULTS)
    dirs = v["exclude_dirs"]
    if not isinstance(dirs, list) or not all(isinstance(d, str) and Path(d).parts and not Path(d).is_absolute() and ".." not in Path(d).parts
                                             and not CONTROL_RX.search(d) for d in dirs):
        raise PortfolioError(2, f"config ideas.exclude_dirs must be a list of relative paths inside the vault without '..', got {dirs!r}")
    return IdeasConfig(**_positive_ints("ideas", v, tuple(k for k in IDEAS_DEFAULTS if k != "exclude_dirs")), exclude_dirs=list(dirs))


def load_structure_section(data: dict) -> StructureConfig:
    """The optional ``[structure]`` table (M4): the signal store (relative, under the weekly dir) and the thresholds, all positive."""
    v = _section(data, "structure", STRUCTURE_DEFAULTS)
    store = v["store"]
    parts = Path(store).parts if isinstance(store, str) else ()
    if not isinstance(store, str) or not parts or Path(store).is_absolute() or ".." in parts:
        raise PortfolioError(2, f"config structure.store must be a relative path under weekly.dir without '..', got {store!r}")
    if "\x00" in store:
        raise PortfolioError(2, "config structure.store must not contain a NUL byte")
    store = str(Path(store))   # normalised: 'a/./b.json' is 'a/b.json'
    name = Path(store).name
    if name.casefold() == ".json" or not name.casefold().endswith(".json") or name.casefold() in {n.casefold() for n in STRUCTURE_RESERVED}:   # the disk ignores case
        raise PortfolioError(2, f"config structure.store must name its own .json file (not {', '.join(sorted(STRUCTURE_RESERVED))}), got {v['store']!r}")
    ints = _positive_ints("structure", v, tuple(k for k in STRUCTURE_DEFAULTS if k != "store"))
    if ints["keep_weeks"] < max(ints["weeks"], ints["idle_weeks"]):   # the scorer reads weeks rows, fold-back idle_weeks rows
        raise PortfolioError(2, f"config structure.keep_weeks ({ints['keep_weeks']}) must be at least structure.weeks ({ints['weeks']}) "
                                f"and structure.idle_weeks ({ints['idle_weeks']})")
    return StructureConfig(store=store, **ints)


VOCAB_KEYS = set(REQUIRED_KEYS["vocab"]) | set(NOTE_VOCAB_DEFAULTS)


def load_note_vocab(voc: dict) -> dict[str, list[str]]:
    """The optional per-type vocabularies in ``[vocab]`` merged over NOTE_VOCAB_DEFAULTS; an unknown key is a typo, not a default."""
    unknown = set(voc) - VOCAB_KEYS
    if unknown:
        raise PortfolioError(2, f"config [vocab] has unknown keys: {', '.join(sorted(unknown))}")
    out = {}
    for key, default in NOTE_VOCAB_DEFAULTS.items():
        val = voc.get(key, default)
        if not isinstance(val, list) or not val or not all(isinstance(x, str) and PLAIN_WORD_RX.fullmatch(x) for x in val):
            raise PortfolioError(2, f"vocab.{key} must be a non-empty list of plain words (letters, digits, space, _ . / -)")
        if len(set(val)) != len(val):
            raise PortfolioError(2, f"vocab.{key} lists a word twice")
        out[key] = list(val)
    for key, required in (("task_statuses", ("inbox", "todo", "dropped")), ("idea_statuses", ("inbox", "dropped")),
                          ("lesson_statuses", ("inbox", "dropped")), ("bys", ("user",))):
        missing = [w for w in required if w not in out[key]]
        if missing:
            raise PortfolioError(2, f"vocab.{key} must include {', '.join(repr(w) for w in missing)}")
    return out


def resolve_daily_note_path(cfg: Config, today: str) -> Path:
    if parse_date(today) is None:
        raise PortfolioError(2, f"today must be a real YYYY-MM-DD date, got {today!r}")
    return cfg.vault / cfg.daily_notes_dir / f"{today}.md"


def load_config(path: Path) -> Config:
    if not path.is_file():
        raise PortfolioError(2, f"config not found: {path} (run ccimprove:setup-config, then fill in vault.path)")
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as e:
        raise PortfolioError(2, f"config is not valid TOML: {path}: {e}")
    for section, keys in REQUIRED_KEYS.items():
        if not isinstance(data.get(section), dict):
            raise PortfolioError(2, f"config lacks section [{section}]")
        for key in keys:
            if key not in data[section]:
                raise PortfolioError(2, f"config lacks {section}.{key}")
    v, p, voc = data["vault"], data["pages"], data["vocab"]
    for section, name, val in ([("vault", k, v[k]) for k in REQUIRED_KEYS["vault"]]
                               + [("pages", k, p[k]) for k in REQUIRED_KEYS["pages"]]
                               + [("vocab", k, voc[k]) for k in ("history_heading", "inputs_heading")]):
        if not isinstance(val, str):
            raise PortfolioError(2, f"config {section}.{name} must be a string")
    for name, val in (("vault.daily_notes_heading", v["daily_notes_heading"]), ("vocab.history_heading", voc["history_heading"]),
                      ("vocab.inputs_heading", voc["inputs_heading"])):
        if not re.fullmatch(r"#{1,6} [^\r\n]*\S", val):
            raise PortfolioError(2, f"config {name} must be a one-line Markdown heading such as '## Notes', got {val!r}")
    for name in ("projects_dir", "archived_dir", "daily_notes_dir", "register_page"):
        parts = Path(v[name]).parts
        if not parts or Path(v[name]).is_absolute() or ".." in parts:
            raise PortfolioError(2, f"config vault.{name} must be a relative path inside the vault without '..', got {v[name]!r}")
    vault = Path(v["path"]).expanduser()
    if not v["path"] or not vault.is_absolute():
        raise PortfolioError(2, f"config vault.path must be an absolute path, got {v['path']!r}")
    if v["git_dir"] and not Path(v["git_dir"]).expanduser().is_absolute():
        raise PortfolioError(2, f"config vault.git_dir must be an absolute path or empty, got {v['git_dir']!r}")
    if not vault.is_dir():
        raise PortfolioError(4, f"vault.path is not a directory: {vault}")
    root = vault.resolve()
    for name in ("projects_dir", "archived_dir", "daily_notes_dir", "register_page"):
        target = (vault / v[name])
        if not target.resolve().is_relative_to(root):   # non-strict: existing symlink prefixes resolve, missing tails are kept
            raise PortfolioError(2, f"config vault.{name} resolves outside the vault (symlink?): {v[name]!r}")
    for name in ("statuses", "areas"):
        if not isinstance(voc[name], list) or not all(isinstance(x, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _./-]*", x) for x in voc[name]):
            raise PortfolioError(2, f"vocab.{name} must be a list of plain words (letters, digits, space, _ . / -), written unquoted into YAML")
    if "archived" not in voc["statuses"]:
        raise PortfolioError(2, "vocab.statuses must include 'archived' (used by the archive command)")
    triage = load_triage_section(data.get("triage", {}), list(voc["areas"]))
    for name in TRIAGE_PATH_KEYS:
        if not (vault / getattr(triage, name)).resolve().is_relative_to(root):
            raise PortfolioError(2, f"config triage.{name} resolves outside the vault (symlink?): {getattr(triage, name)!r}")
    weekly = load_weekly_section(data.get("weekly", {}))
    wdir = (vault / weekly.weekly_dir).resolve()
    if not wdir.is_relative_to(root):
        raise PortfolioError(2, f"config weekly.dir resolves outside the vault (symlink?): {weekly.weekly_dir!r}")
    for name in ("tasks_dir", "ideas_dir", "lessons_dir"):
        other = (vault / getattr(triage, name)).resolve()
        if wdir == other or wdir.is_relative_to(other) or other.is_relative_to(wdir):
            raise PortfolioError(2, f"config weekly.dir {weekly.weekly_dir!r} overlaps triage.{name} {getattr(triage, name)!r}; the weekly files and the note dirs must be disjoint")
    note_vocab = load_note_vocab(voc)
    capture = load_capture_section(data.get("capture", {}))
    interpret = load_interpret_section(data.get("interpret", {}))
    lessons = load_lessons_section(data.get("lessons", {}))
    for name in ("memory_dir", "undo_dir"):   # outside the vault: a copy inside it would be mirrored, indexed and listed as a note
        d = getattr(lessons, name)
        if d and _inside(Path(d), vault):
            raise PortfolioError(2, f"config lessons.{name} {d!r} is inside the vault; it must be outside it")
    ideas = load_ideas_section(data.get("ideas", {}))
    structure = load_structure_section(data.get("structure", {}))
    store = wdir / structure.store   # a symlink in the weekly dir must not carry the store out of it, or onto the ledger
    real_store = _real("structure.store", store)
    if real_store == wdir or not real_store.is_relative_to(wdir) or any(a.is_symlink() for a in (store, *store.parents) if a.is_relative_to(wdir) and a != wdir):
        raise PortfolioError(2, f"config structure.store {structure.store!r} must stay inside weekly.dir and pass through no symlink")
    if any(same_file(real_store, wdir / r) for r in STRUCTURE_RESERVED):
        raise PortfolioError(2, f"config structure.store {structure.store!r} is the same file as a weekly state file")
    return Config(vault, str(v["git_dir"]), v["projects_dir"], v["archived_dir"], v["daily_notes_dir"],
                  v["daily_notes_heading"], v["register_page"], p["project_prefix"], p["program_prefix"],
                  list(voc["statuses"]), list(voc["areas"]), voc["history_heading"], voc["inputs_heading"], triage, weekly, capture,
                  lessons, ideas, structure,
                  note_vocab["task_statuses"], note_vocab["idea_statuses"], note_vocab["lesson_statuses"], note_vocab["bys"], interpret=interpret)


# ------------------------------------------------------------------ text ----
def read_exact(path: Path) -> str:
    """Read without newline translation so CRLF files round-trip byte for byte."""
    try:
        with path.open(encoding="utf-8", newline="") as fh:
            return fh.read()
    except UnicodeDecodeError as e:
        raise PortfolioError(2, f"{path.name}: not UTF-8 text ({e.reason})")


def detect_eol(text: str) -> str:
    i = text.find("\n")
    return "\r\n" if i > 0 and text[i - 1] == "\r" else "\n"


def reject_control_chars(label: str, value: str) -> None:
    if re.search(r"[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029]", value):   # C0, C1 (CSI included), line and paragraph separators
        raise PortfolioError(2, f"{label} must not contain line breaks or control characters")


def format_yaml_scalar(value: str) -> str:
    """A double-quoted YAML string (JSON strings are valid YAML), so quotes, colons and 'yes' are safe."""
    return json.dumps(value, ensure_ascii=False)


def parse_date(value: str | None) -> dt.date | None:
    """A real ``YYYY-MM-DD`` date, else None."""
    if not value or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


FENCE_RX = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


class FenceTracker:
    """Tracks fenced code blocks line by line so headings and tables inside them are ignored."""

    def __init__(self) -> None:
        self.open: tuple[str, int] | None = None   # (fence char, length)

    def feed(self, line: str) -> bool:
        """Consume one line; True when the line is inside a fence or is a fence delimiter."""
        m = FENCE_RX.match(line.rstrip("\r"))
        if self.open is None:
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                self.open = (m.group(1)[0], len(m.group(1)))
                return True
            return False
        if m and m.group(1)[0] == self.open[0] and len(m.group(1)) >= self.open[1] and not m.group(2).strip():
            self.open = None
        return True


def heading_level(line: str) -> int:
    m = re.match(r"^(#{1,6}) ", line.rstrip("\r"))
    return len(m.group(1)) if m else 0


# ----------------------------------------------------------- frontmatter ----
@dataclass
class Page:
    path: Path
    text: str
    eol: str
    bom: str
    fm_start: int = 0   # index of the line after the opening ---
    fm_end: int = 0     # index of the closing --- line
    lines: list[str] = field(default_factory=list)

    @classmethod
    def read(cls, path: Path) -> Page:
        return cls.parse(path, read_exact(path))

    @classmethod
    def parse(cls, path: Path, text: str) -> Page:
        bom = BOM if text.startswith(BOM) else ""
        body = text[len(bom):]
        eol = detect_eol(body)
        lines = body.split("\n")
        if not lines or lines[0].rstrip(" \t\r") != "---":
            raise NoFrontmatter(2, f"{path.name}: no frontmatter block")
        for i in range(1, len(lines)):
            if lines[i].rstrip(" \t\r") in ("---", "..."):
                return cls(path, text, eol, bom, 1, i, lines)
        raise PortfolioError(2, f"{path.name}: frontmatter never closes")

    @property
    def basename(self) -> str:
        return self.path.stem

    def has(self, key: str) -> bool:
        return bool(self._key_lines(key))

    def _key_lines(self, key: str) -> list[int]:
        rx = re.compile(rf"^{re.escape(key)}:(\s|$)")
        return [i for i in range(self.fm_start, self.fm_end) if rx.match(self.lines[i].rstrip("\r"))]

    @staticmethod
    def _split_value(raw: str) -> tuple[str, str]:
        """'value   # comment' -> ('value', '   # comment'); a '#' inside quotes belongs to the value."""
        if raw[:1] in ("[", "{"):
            close, stack, q, i = {"[": "]", "{": "}"}[raw[0]], [], "", 0
            while i < len(raw):
                ch = raw[i]
                if q:
                    if ch == "\\" and q == "\"":
                        i += 1
                    elif ch == q:
                        q = ""
                elif ch in "\"'" and (i == 0 or raw[i - 1] in "[{, "):   # a quote opens a token only at its start
                    q = ch
                elif ch in "[{":
                    stack.append({"[": "]", "{": "}"}[ch])
                elif ch in "]}":
                    if not stack or stack[-1] != ch:
                        raise PortfolioError(2, f"frontmatter value {raw!r} closes {ch!r} without a matching opener")
                    stack.pop()
                    if not stack:
                        break
                i += 1
            else:
                raise PortfolioError(2, f"frontmatter value {raw!r} has an unclosed {raw[0]!r}")
            value, rest = raw[:i + 1], raw[i + 1:]
            if rest.strip() and not rest.lstrip().startswith("#"):
                raise PortfolioError(2, f"frontmatter value {raw!r} has text after the closing {close!r}")
            return value, rest
        if raw[:1] in ("\"", "'"):
            q, i = raw[0], 1
            while i < len(raw):
                ch = raw[i]
                if q == "\"" and ch == "\\":
                    i += 2
                    continue
                if ch == q:
                    if q == "'" and raw[i + 1:i + 2] == "'":
                        i += 2
                        continue
                    break
                i += 1
            else:
                raise PortfolioError(2, f"frontmatter value {raw!r} has an unclosed quote")
            value, rest = raw[:i + 1], raw[i + 1:]
            if rest.strip() and not rest.lstrip().startswith("#"):
                raise PortfolioError(2, f"frontmatter value {raw!r} has text after the closing quote")
            return value, rest
        for i, ch in enumerate(raw):
            if ch == "#" and (i == 0 or raw[i - 1] in " \t"):
                value = raw[:i].rstrip()
                return value, raw[len(value):]
        return raw.rstrip(), ""

    def get(self, key: str) -> str | None:
        """The key's scalar value with quotes and any trailing comment removed; None when absent."""
        idx = self._key_lines(key)
        if not idx:
            return None
        if len(idx) > 1:
            raise PortfolioError(2, f"{self.basename}: frontmatter key {key!r} appears {len(idx)} times; fix the page first")
        i = idx[0]
        raw = self.lines[i].rstrip("\r")[len(key) + 1:].strip()
        try:
            value, _ = self._split_value(raw)
        except PortfolioError as e:
            raise PortfolioError(2, f"{self.basename}: {key}: {e}")
        nxt = next((self.lines[j].rstrip("\r") for j in range(i + 1, self.fm_end)
                    if self.lines[j].strip() and not self.lines[j].lstrip().startswith("#")), "")
        if (re.match(r"^[|>][+-]?\d*[+-]?$", value) or value[:1] in ("[", "{")
                or nxt[:1] in (" ", "\t") or nxt == "-" or nxt.startswith("- ")):
            raise PortfolioError(2, f"{self.basename}: frontmatter key {key!r} is not a plain scalar (list, mapping, block or continued value); this script only rewrites scalars")
        return _unquote(value)

    def get_list(self, key: str) -> list[str]:
        """A YAML block list (``- item`` lines) or inline ``[a, b]`` under ``key``; a scalar is one item; absent is []."""
        idx = self._key_lines(key)
        if not idx:
            return []
        if len(idx) > 1:
            raise PortfolioError(2, f"{self.basename}: frontmatter key {key!r} appears {len(idx)} times; fix the page first")
        i = idx[0]
        raw = self.lines[i].rstrip("\r")[len(key) + 1:].strip()
        try:
            raw, _ = self._split_value(raw)
        except PortfolioError as e:
            raise PortfolioError(e.code, f"{self.basename}: {key}: {e}")
        if raw in ("~", "null", "Null", "NULL"):
            return []
        if re.match(r"^[|>][+-]?\d*[+-]?$", raw) or raw[:1] == "{":
            raise PortfolioError(2, f"{self.basename}: frontmatter key {key!r} is not a list")
        if raw.startswith("["):
            if not raw.endswith("]"):
                raise PortfolioError(2, f"{self.basename}: frontmatter key {key!r}: multi-line flow lists are not supported; use '- item' lines")
            return [_unquote(x) for x in _split_flow_items(raw[1:-1]) if x]
        if raw:
            return [_unquote(raw)]
        items = []
        for j in range(i + 1, self.fm_end):
            ln = self.lines[j].rstrip("\r")
            if not ln.strip() or ln.lstrip().startswith("#"):
                continue
            if not ln.startswith((" ", "\t", "-")):
                break
            stripped = ln.strip()
            if not (stripped == "-" or stripped.startswith("- ")):
                raise PortfolioError(2, f"{self.basename}: frontmatter key {key!r} has a continuation line that is not a list item")
            val, _ = self._split_value(stripped[1:].strip())
            if val[:1] == "-" or val[:1] == "[" or re.search(r"^[^\"'\[\]]*:(\s|$)", val):
                raise PortfolioError(2, f"{self.basename}: frontmatter key {key!r} holds nested lists or mappings; only plain items are supported")
            items.append(_unquote(val))
        return items

    def set(self, key: str, value: str) -> None:
        """Replace the key's value in place, keeping any trailing comment; insert after ``status`` (or at the end) when absent."""
        self.get(key)  # validates duplicates and scalar shape
        idx = self._key_lines(key)
        cr = "\r" if self.eol == "\r\n" else ""
        if idx:
            i = idx[0]
            raw = self.lines[i].rstrip("\r")[len(key) + 1:]
            lead = raw[:len(raw) - len(raw.lstrip())] or " "
            _, comment = self._split_value(raw.strip())
            if comment and comment[0] not in " \t":
                comment = " " + comment
            self.lines[i] = f"{key}:{lead}{value}{comment}{cr}"
            return
        anchor = self.fm_end
        for i in range(self.fm_start, self.fm_end):
            if self.lines[i].startswith("status:"):
                anchor = i + 1
                if anchor < self.fm_end and self.lines[anchor].startswith("status_since:") and key != "status_since":
                    anchor += 1
                break
        self.lines.insert(anchor, f"{key}: {value}{cr}")
        self.fm_end += 1

    def find_heading(self, heading: str) -> int | None:
        fence = FenceTracker()
        for i in range(self.fm_end + 1, len(self.lines)):
            line = self.lines[i].rstrip("\r")
            if not fence.feed(line) and line == heading:
                return i
        return None

    def render(self) -> str:
        return self.bom + "\n".join(self.lines)


def _split_flow_items(inner: str) -> list[str]:
    """Split the inside of ``[...]`` on commas outside quotes and outside ``[[ ]]``."""
    items, buf, quote, depth = [], "", "", 0
    escaped = False
    for pos, ch in enumerate(inner):
        if quote:
            buf += ch
            if escaped:
                escaped = False
            elif ch == "\\" and quote == "\"":
                escaped = True
            elif ch == quote:
                quote = ""
            continue
        if ch in "\"'" and not buf.strip():   # a quote opens a token only at its start
            quote = ch
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        elif ch == "," and depth == 0:
            items.append(buf.strip())
            buf = ""
            continue
        buf += ch
    items.append(buf.strip())
    return items


def _unquote(v: str) -> str:
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        inner = v[1:-1]
        if v[0] == '"':
            try:
                return json.loads(v)
            except ValueError:
                return inner
        return inner.replace("''", "'")
    return v


def format_wikilink(name: str) -> str:
    """A quoted wikilink by basename only; a path inside [[ ]] would not resolve."""
    base = name.split("/")[-1]
    if base.endswith(".md"):
        base = base[:-3]
    return format_yaml_scalar(f"[[{base}]]")


def parse_link_target(value: str | None) -> str:
    """'[[Program - X]]' or '"[[Program - X]]"' -> 'Program - X'; anything else unchanged."""
    if value is None or value.strip() in ("", "~", "null", "Null", "NULL"):
        return ""
    m = re.match(r'^"?\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]"?$', value.strip())
    return m.group(1).strip() if m else value.strip()


def ensure_projects_readable(cfg: Config) -> None:
    try:
        os.listdir(cfg.projects)
    except PermissionError:
        raise PortfolioError(4, f"cannot read {cfg.projects} (Full Disk Access missing, or wrong path)")
    except FileNotFoundError:
        raise PortfolioError(2, f"projects dir does not exist: {cfg.projects}")


def find_page(cfg: Config, name: str) -> Page:
    """Resolve a project or program page by basename (with or without prefix or .md) under the projects dir."""
    base = name.split("/")[-1]
    if base.endswith(".md"):
        base = base[:-3]
    candidates = {base, cfg.project_prefix + base, cfg.program_prefix + base}
    ensure_projects_readable(cfg)
    hits = [p for p in cfg.projects.rglob("*.md") if p.stem in candidates]
    if not hits:
        raise PortfolioError(2, f"no page named {base!r} under {cfg.projects}")
    if len(hits) > 1:
        raise PortfolioError(2, f"{base!r} matches more than one page: " + ", ".join(str(h.relative_to(cfg.vault)) for h in hits))
    page = Page.read(hits[0])
    ptype = page.get("type")
    if ptype not in PAGE_TYPES:
        raise PortfolioError(2, f"{page.basename} is type {ptype!r}, not a project or program page")
    return page


def note_dirs_for(cfg: Config, types: tuple[str, ...]) -> tuple[str, ...]:
    bad = [t for t in types if t not in NOTE_TYPES]
    if bad:
        raise PortfolioError(2, f"unknown note type(s) {', '.join(bad)}; types are {', '.join(NOTE_TYPES)}")
    by_type = {"task": cfg.triage.tasks_dir, "idea": cfg.triage.ideas_dir, "lesson": cfg.triage.lessons_dir}
    return tuple(dict.fromkeys(by_type[t] for t in types))


@dataclass
class NoteEntry:
    path: Path
    note_dir: str           # the configured dir it was found under
    stem_key: str
    alias_keys: frozenset[str]
    note_type: str | None   # the frontmatter type; None when the page has none
    unreadable: bool = False   # the file could not be parsed; find_note reports that instead of guessing


@dataclass
class NoteIndex:
    """Every ``.md`` under a set of vault dirs, read once, keyed by stem and aliases (``norm_name`` form).

    Build it once per run and pass it to ``find_note``: a weekly run resolves many names, and each would otherwise parse
    every note in the dirs. Files that resolve outside the vault are left out, so a planted symlink is never a hit.
    """
    dirs: tuple[str, ...]
    entries: list[NoteEntry]

    @classmethod
    def build(cls, cfg: Config, dirs: tuple[str, ...]) -> NoteIndex:
        root = cfg.vault.resolve()
        for d in dirs:
            parts = Path(d).parts
            if not parts or Path(d).is_absolute() or ".." in parts:
                raise PortfolioError(2, f"note dir must be a relative path inside the vault without '..', got {d!r}")
        entries: list[NoteEntry] = []
        seen: set[Path] = set()
        for d in dirs:
            base = cfg.vault / d
            if not base.is_dir():
                continue
            try:
                os.listdir(base)   # rglob swallows PermissionError and would read as "no such note"
            except PermissionError as e:
                raise PortfolioError(4, f"cannot read {base}: {e} (Full Disk Access?)")
            for path in sorted(base.rglob("*.md")):
                rp = path.resolve()
                if rp in seen or not rp.is_relative_to(root):
                    continue
                seen.add(rp)
                try:
                    page = Page.read(path)
                    entries.append(NoteEntry(path, d, norm_name(path.stem), frozenset(norm_name(a) for a in page.get_list("aliases")), page.get("type")))
                except (PortfolioError, OSError):
                    entries.append(NoteEntry(path, d, norm_name(path.stem), frozenset(), None, unreadable=True))
        return cls(dirs, entries)


def find_note(cfg: Config, name: str, types: tuple[str, ...], dirs: tuple[str, ...] | None = None,
              index: NoteIndex | None = None) -> Page:
    """Resolve an idea, task or lesson note by stem or alias (NFC, case-folded) under the configured dirs.

    ``types`` restricts the frontmatter ``type``; ``dirs`` defaults to the triage dirs of those types. A stem match wins
    over alias matches (Obsidian resolves by basename); among aliases, one hit of the right type is the page, several are
    exit 2 with the names, so a decision never lands on a guessed note. An unreadable file that matches is exit 2 too.
    """
    key = norm_name(name)
    if not key:
        raise PortfolioError(2, "empty note name")
    type_dirs = note_dirs_for(cfg, types)   # validates types even when dirs is given
    dirs = dirs if dirs is not None else type_dirs
    if index is None or not set(dirs) <= set(index.dirs):
        index = NoteIndex.build(cfg, dirs)
    entries = [e for e in index.entries if e.note_dir in dirs]
    by_stem = [e for e in entries if e.stem_key == key]
    by_alias = [e for e in entries if key in e.alias_keys and e.stem_key != key]
    for e in by_stem + by_alias:
        if e.unreadable:
            raise PortfolioError(2, f"{e.path.name}: matches {name!r} but cannot be read; fix the note first")
    typed_stem = [e for e in by_stem if e.note_type in types]
    typed_alias = [e for e in by_alias if e.note_type in types]
    hits = typed_stem or typed_alias
    if not hits:
        wrong = by_stem + by_alias
        if wrong:
            raise PortfolioError(2, f"{wrong[0].path.stem} is type {wrong[0].note_type!r}, not {' or '.join(types)}")
        raise PortfolioError(2, f"no {' or '.join(types)} note named {name!r} under {', '.join(dirs)}")
    if len(hits) > 1:
        raise PortfolioError(2, f"{name!r} is ambiguous: " + ", ".join(sorted(str(h.path.relative_to(cfg.vault)) for h in hits)))
    return Page.read(hits[0].path)


# --------------------------------------------------------- history table ----
CURRENT_STATE_HEADING = "## Current State & Next Steps"
HISTORY_HEADER = "| Date | From | To | Reason | By |"
HISTORY_RULE = "|---|---|---|---|---|"


def _is_rule(line: str) -> bool:
    s = line.strip()
    return s.startswith("|") and set(s) <= set("|-: ")


def insert_history_row(page: Page, heading: str, row: str) -> None:
    """Insert ``row`` as the newest row of the history table, creating heading and table when absent."""
    cr = "\r" if page.eol == "\r\n" else ""

    def crlf(block: list[str]) -> list[str]:
        return [b + cr for b in block]

    idx = page.find_heading(heading)
    if idx is None:
        # before a "Notes" heading of the same level when the page has one (the templates end with it), else at the end
        notes = "#" * heading_level(heading) + " Notes"
        at = next((i for i in range(page.fm_end + 1, len(page.lines)) if page.lines[i].rstrip("\r").rstrip() == notes), len(page.lines))
        while at > page.fm_end + 1 and page.lines[at - 1].strip() == "":
            del page.lines[at - 1]
            at -= 1
        # the trailing "" keeps a blank line before Notes, or the file's final newline when the table goes at the end
        # (the trimming loop above has removed the empty element that stood for it)
        block = crlf(["", heading, "", HISTORY_HEADER, HISTORY_RULE, row])
        block.append(cr if at < len(page.lines) else "")   # a blank line before Notes carries the CR; the EOF element is bare
        page.lines[at:at] = block
        return
    i = idx + 1
    while i < len(page.lines) and page.lines[i].strip() == "":
        i += 1
    if i + 1 < len(page.lines) and page.lines[i].strip().startswith("|") and _is_rule(page.lines[i + 1]):
        page.lines.insert(i + 2, row + cr)
    else:
        block = [HISTORY_HEADER, HISTORY_RULE, row]
        if i == idx + 1:
            block.insert(0, "")
        if i < len(page.lines) and page.lines[i].strip() != "":
            block.append("")
        page.lines[i:i] = crlf(block)


def split_row(line: str) -> list[str]:
    """Cells of a table row, honouring the ``\\|`` escape that format_history_row writes."""
    inner = line.strip()
    if inner.startswith("|"):
        inner = inner[1:]
    cells, buf, i = [], "", 0
    while i < len(inner):
        ch = inner[i]
        if ch == "\\" and i + 1 < len(inner) and inner[i + 1] in "\\|":
            buf += inner[i + 1]
            i += 2
            continue
        if ch == "|":
            cells.append(buf.strip())
            buf = ""
        else:
            buf += ch
        i += 1
    if buf.strip() or not inner.endswith("|"):
        cells.append(buf.strip())
    return cells


def iter_history_rows(page: Page, heading: str) -> Iterator[dict[str, str]]:
    """Every data row of the history table under ``heading``, newest first (file order), as date/from/to/reason/by."""
    idx = page.find_heading(heading)
    if idx is None:
        return
    level, fence = heading_level(heading), FenceTracker()
    for raw in page.lines[idx + 1:]:
        line = raw.rstrip("\r")
        if fence.feed(line):
            continue
        lvl = heading_level(line)
        if lvl and lvl <= level:
            break
        if not line.strip().startswith("|") or _is_rule(line):
            continue
        cells = split_row(line)
        if len(cells) != 5 or cells[0] == "Date":
            continue
        yield dict(zip(("date", "from", "to", "reason", "by"), cells))


def newest_history_row(page: Page, heading: str, field_name: str | None = None) -> dict[str, str] | None:
    """The newest row (optionally the newest whose From or To names ``field_name``)."""
    for row in iter_history_rows(page, heading):
        if field_name is None or row["to"].startswith(field_name + ":") or row["from"].startswith(field_name + ":"):
            return row
    return None


DATED_LINE_RX = re.compile(r"^- (\d{4}-\d{2}-\d{2})(?![0-9A-Za-z_])\s*[·:,;—–-]?\s*(.*?)\s*$")


def iter_dated_lines(page: Page, heading: str) -> Iterator[tuple[dt.date, str]]:
    """Every ``- YYYY-MM-DD · text`` list item under ``heading`` (to the next heading of the same or a higher level), in file order.

    The date must end at a word boundary (the rule ``compute_last_touched`` has always used); one optional separator
    (``·``, ``:``, ``,``, ``;``, a dash) with any spacing follows; trailing spaces are dropped. A line in that position that is not shaped like that is skipped; a date
    that is not a real date is skipped too.
    """
    idx = page.find_heading(heading)
    if idx is None:
        return
    level, fence = heading_level(heading), FenceTracker()
    for raw in page.lines[idx + 1:]:
        line = raw.rstrip("\r")
        if fence.feed(line):
            continue
        lvl = heading_level(line)
        if lvl and lvl <= level:
            break
        m = DATED_LINE_RX.match(line)
        d = parse_date(m.group(1)) if m else None
        if d is not None:
            yield d, m.group(2)


def format_history_row(today: str, field_name: str, old: str, new: str, reason: str, by: str) -> str:
    cell = escape_cell
    return f"| {today} | {cell(field_name)}: {cell(old or '—')} | {cell(field_name)}: {cell(new)} | {cell(reason)} | {cell(by)} |"


# ------------------------------------------------------------ daily note ----
@dataclass
class DailyNote:
    path: Path
    before: str | None   # the file as it is on disk; None when it does not exist yet (the Change's before: must not exist)
    text: str            # the text to insert into: the file, or the template with the date filled in


def has_heading_outside_fences(text: str, heading: str) -> bool:
    """True when ``heading`` is a line of the body (not the frontmatter, not inside a code fence)."""
    lines = text.split("\n")
    start = 0
    if lines and lines[0].rstrip(" \t\r") == "---":
        start = next((i + 1 for i in range(1, len(lines)) if lines[i].rstrip(" \t\r") in ("---", "...")), 0)
    fence = FenceTracker()
    for ln in lines[start:]:
        ln = ln.rstrip("\r")
        if not fence.feed(ln) and ln == heading:
            return True
    return False


def ensure_daily_note(cfg: Config, today: str) -> DailyNote:
    """The day's daily note as a write base: the file when it exists, else the template with ``{{date}}`` filled in.

    Never a made-up note: a missing template is exit 4, because a skeleton would silently replace the day's sections.
    The configured heading is appended (in the template's own line ending) when the template lacks it outside fences and
    frontmatter, so a line can always be inserted. Only ``{{date}}`` is filled; other template variables stay as written.
    """
    path = resolve_daily_note_path(cfg, today)
    if path.is_symlink():   # before is_file, which follows links: a link at the note's path is never read or written through, wherever it points
        raise PortfolioError(4, f"daily note path is a symlink, not a regular file: {path}")
    if path.is_file():
        before = read_exact(path)
        return DailyNote(path, before, before)
    if path.exists():
        raise PortfolioError(4, f"daily note path is not a regular file: {path}")
    template = cfg.vault / cfg.triage.daily_template
    if template.is_symlink() or not template.is_file():   # load_config already refuses a template that resolves outside the vault; a link planted since is refused here
        raise PortfolioError(4, f"daily note missing: {path}; and the template is missing or a symlink: {template} (triage.daily_template)")
    text = read_exact(template).lstrip(BOM).replace("{{date}}", today)
    if not has_heading_outside_fences(text, cfg.daily_notes_heading):
        eol = detect_eol(text)
        text = text.rstrip("\r\n") + f"{eol}{eol}{cfg.daily_notes_heading}{eol}"
    return DailyNote(path, None, text)


def insert_daily_line(text: str, heading: str, line: str) -> str:
    """Insert ``line`` after the last list item (and its continuation lines) of the heading's block.

    The block ends at the next ``## `` heading. An item's continuation lines are the
    indented lines that follow it. With no items, the line goes after the last
    non-blank line of the block (an embed, say) with a blank line before it, or
    right after the heading when the block is empty.
    """
    bom = BOM if text.startswith(BOM) else ""
    text = text[len(bom):]
    cr = "\r" if detect_eol(text) == "\r\n" else ""
    lines = text.split("\n")
    body_start = 0
    if lines and lines[0].rstrip(" \t\r") == "---":   # skip a frontmatter block (closed by --- or ...)
        body_start = next((i + 1 for i in range(1, len(lines)) if lines[i].rstrip(" \t\r") in ("---", "...")), 0)
    fenced = []
    fence = FenceTracker()
    for i, ln in enumerate(lines):
        fenced.append(i >= body_start and fence.feed(ln))
    start = next((i for i in range(body_start, len(lines)) if not fenced[i] and lines[i].rstrip("\r") == heading), None)
    if start is None:
        raise PortfolioError(4, f"daily note has no '{heading}' block; add it before applying")
    level = heading_level(heading)
    end = len(lines)
    for i in range(start + 1, len(lines)):
        lvl = heading_level(lines[i])
        if not fenced[i] and lvl and lvl <= level:
            end = i
            break
    last_item = None
    for i in range(start + 1, end):
        if not fenced[i] and lines[i].startswith("- "):
            last_item = i
    if last_item is not None:
        at = last_item + 1
        while at < end and (fenced[at] or (lines[at].rstrip("\r") != "" and lines[at][0] in " \t")):
            at += 1
        lines.insert(at, line + cr)
        return bom + "\n".join(lines)
    last_content = None
    for i in range(start + 1, end):
        s = lines[i].rstrip("\r").strip()
        if fenced[i] or (s and s != "---"):
            last_content = i
    at = (last_content + 1) if last_content is not None else (start + 1)
    lines[at:at] = [cr, line + cr]
    return bom + "\n".join(lines)


# ---------------------------------------------------------------- mirror ----
class MirrorLock:
    """The mkdir lock at $GIT_DIR/writer.lock, shared with any other writer to the mirror.

    Contract: ``mkdir writer.lock`` then write the pid to ``writer.lock/owner``. A lock
    whose owner is alive is held. One with no owner younger than 5 minutes is being
    taken. Anything else (owner dead, or older than 60 minutes) is stale and removed.
    """

    def __init__(self, git_dir: Path):
        self.lock = git_dir / "writer.lock"
        self.held = False
        self.ino = -1

    def __enter__(self) -> MirrorLock:
        self._take()
        return self

    def __exit__(self, *_exc) -> None:
        if not self.held:
            return
        self.held = False
        try:
            if self.lock.stat().st_ino != self.ino:
                return   # someone reaped our lock as stale and took a new one; it is theirs now
        except OSError:
            return
        for op in ((self.lock / "owner").unlink, self.lock.rmdir):
            try:
                op()
            except OSError:
                pass

    def _take(self) -> None:
        for attempt in range(2):
            try:
                self.lock.mkdir()
            except FileExistsError:
                if attempt:
                    raise PortfolioError(5, "mirror lock taken by another writer while clearing a stale one; try again")
                self._reap_if_stale()
                continue
            self.held = True
            try:
                self.ino = self.lock.stat().st_ino
                (self.lock / "owner").write_text(f"{os.getpid()}\n")
            except BaseException:
                self.__exit__()   # __exit__ is not called when __enter__ raises, so release here
                raise
            return

    def _reap_if_stale(self) -> None:
        owner_file = self.lock / "owner"
        try:
            st = self.lock.stat()   # before the owner read: the judgement and the inode must describe one directory
            owner = owner_file.read_text(errors="replace").strip() if owner_file.is_file() else ""
            age = dt.datetime.now().timestamp() - st.st_mtime
        except FileNotFoundError:
            return   # released between our mkdir and this look; the retry will take it
        if owner and _pid_alive(owner) and age < 3600:
            raise PortfolioError(5, f"mirror locked by pid {owner} ({self.lock}); try again in a minute")
        if not owner and age < 300:
            raise PortfolioError(5, f"mirror lock is being taken by another writer ({self.lock}); try again in a minute")
        # Rename the stale lock away, then check we moved the directory we judged (by inode): another
        # reaper may have reaped it already and taken a fresh lock at the same path in between.
        graveyard = self.lock.with_name(f"writer.lock.stale-{os.getpid()}")
        try:
            os.rename(self.lock, graveyard)
        except FileNotFoundError:
            return
        except OSError as e:
            raise PortfolioError(5, f"stale mirror lock at {self.lock} could not be removed ({e}); remove it by hand")
        if graveyard.stat().st_ino != st.st_ino:
            try:
                os.rename(graveyard, self.lock)   # that was a live lock; put it back
            except OSError as e:
                raise PortfolioError(5, f"mirror lock contention; a live lock was moved to {graveyard} and could not be put back ({e}); move it back by hand")
            raise PortfolioError(5, "mirror lock contention while clearing a stale lock; try again")
        try:
            for child in graveyard.iterdir():
                child.unlink()
            graveyard.rmdir()
        except OSError as e:
            raise PortfolioError(5, f"stale mirror lock moved to {graveyard} but not removed ({e}); remove it by hand")


def _pid_alive(pid: str) -> bool:
    try:
        n = int(pid)
        if n <= 0:
            return False   # 0 and negatives probe process groups, never a single writer
        os.kill(n, 0)
        return True
    except PermissionError:
        return True   # exists, belongs to another user
    except (ValueError, ProcessLookupError, OverflowError):
        return False


GIT_ENV_SCRUB = ("GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                 "GIT_NAMESPACE", "GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM", "GIT_WORK_TREE", "GIT_DIR")


def scrubbed_git_env() -> dict[str, str]:
    """The environment for a git child: inherited git state removed, user and system config off."""
    env = {k: v for k, v in os.environ.items() if k not in GIT_ENV_SCRUB and not k.startswith("GIT_CONFIG_")}
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", LC_ALL="C",
               GIT_CONFIG_PARAMETERS="'core.hooksPath=/dev/null' 'core.fsmonitor=false' 'tag.gpgSign=false' 'commit.gpgSign=false' 'log.showSignature=false' 'gpg.program=/usr/bin/false' 'gpg.ssh.program=/usr/bin/false'")
    return env


def run_git(git_dir: Path, work_tree: Path, *args: str) -> subprocess.CompletedProcess:
    """Run git against the mirror with the vault as the work tree, from the vault, with inherited git state scrubbed."""
    env = scrubbed_git_env()
    env.update(GIT_DIR=str(git_dir), GIT_WORK_TREE=str(work_tree), GIT_LITERAL_PATHSPECS="1")
    try:
        return subprocess.run(["git", *args], env=env, cwd=str(work_tree), capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        raise PortfolioError(6, f"git {args[0] if args else ''} did not finish in 120 s")
    except FileNotFoundError:
        raise PortfolioError(6, "git is not installed or not on PATH, and vault.git_dir is set")


def tag_mirror(cfg: Config, command: str, touched: list[Path]) -> str:
    """Commit the touched paths if they carry uncommitted edits, then tag HEAD. The caller holds the lock."""
    git_dir = Path(cfg.git_dir).expanduser()
    root = cfg.vault.resolve()
    # only the vault's own files, compared by real path so any spelling of the vault matches: a repo AGENTS.md or a memory
    # file has no restore point here (its own git, or its undo copy, is the undo); a symlink out of the vault is not the vault's
    rel = list(dict.fromkeys(r for r in (_vault_rel(p, root) for p in touched if p.exists()) if r))
    if rel:
        r = run_git(git_dir, cfg.vault, "status", "--porcelain", "-uall", "--", *rel)
        if r.returncode != 0:
            raise PortfolioError(6, f"git status failed: {r.stderr.strip()}")
        if r.stdout.strip():
            r = run_git(git_dir, cfg.vault, "add", "--", *rel)
            if r.returncode != 0:
                raise PortfolioError(6, f"git add failed: {r.stderr.strip()}")
            staged = run_git(git_dir, cfg.vault, "diff", "--cached", "--quiet", "--", *rel).returncode
            if staged == 0:
                return _tag_head(cfg, git_dir, command)   # staged then reverted: nothing new to snapshot
            r = run_git(git_dir, cfg.vault, "-c", "user.name=project-portfolio", "-c", "user.email=project-portfolio@localhost",
                        "commit", "-q", "-m", f"portfolio: snapshot before {command}", "--", *rel)
            if r.returncode != 0:
                raise PortfolioError(6, f"git commit of the current pages failed: {r.stderr.strip()}")
    return _tag_head(cfg, git_dir, command)


def _vault_rel(p: Path, root: Path) -> str | None:
    """The path git knows ``p`` by inside the vault ``root`` (resolved), or None: not a file, or not the vault's.
    A file symlink is named by the link, not its target, so the file the writer replaces is the one snapshotted; a link
    that leads out of the vault is not the vault's. The vault is matched however it is spelled (case, firmlink)."""
    if p.is_dir() or not p.resolve().is_file():
        return None
    target = p.resolve()
    if not (target.is_relative_to(root) or _inside(target, root)):
        return None
    named = p.parent.resolve() / p.name
    if named.is_relative_to(root):
        return str(named.relative_to(root))
    anc = next((a for a in named.parents if same_file(a, root)), None)   # the vault reached under another spelling
    return str(named.relative_to(anc)) if anc is not None else None


def _tag_head(cfg: Config, git_dir: Path, command: str) -> str:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for n in range(50):
        tag = f"pre-{command}-{stamp}" + (f"-{n}" if n else "")
        r = run_git(git_dir, cfg.vault, "tag", tag, "HEAD")
        if r.returncode == 0:
            return tag
        if "already exists" not in r.stderr:
            raise PortfolioError(6, f"git tag {tag} failed: {r.stderr.strip()}")
    raise PortfolioError(6, "could not find a free tag name")


def validate_git_dir(cfg: Config) -> Path | None:
    if not cfg.git_dir:
        return None
    git_dir = Path(cfg.git_dir).expanduser()
    if not (git_dir / "HEAD").is_file():
        raise PortfolioError(6, f"vault.git_dir is not a git dir: {git_dir}")
    return git_dir



# ------------------------------------------------------------- commands ----
@dataclass
class Change:
    path: Path
    before: str | None   # the file as read; None means the file must not exist when written (a creation)
    after: str
    new_path: Path | None = None   # for moves

    def diff(self) -> str:
        a = (self.before or "").splitlines(keepends=True)
        b = self.after.splitlines(keepends=True)
        return "".join(difflib.unified_diff(a, b, fromfile=str(self.path), tofile=str(self.new_path or self.path)))



def verify_unchanged(changes: list[Change]) -> None:
    for c in changes:
        if c.before is None:
            if c.path.exists() or c.path.is_symlink():
                raise PortfolioError(7, f"{c.path.name} appeared since the plan was made; nothing written, re-run")
            continue
        current = read_exact(c.path) if c.path.exists() else ""
        if current != c.before:
            raise PortfolioError(7, f"{c.path.name} changed since the plan was made; nothing written, re-run")
        if c.new_path is not None and (c.new_path.exists() or c.new_path.is_symlink()):
            raise PortfolioError(7, f"{c.new_path} appeared since the plan was made; nothing written")


def write_changes(changes: list[Change]) -> None:
    """Re-check every source file, stage all temp files, then replace them; on failure put everything back."""
    for c in changes:
        if c.before == "" and not c.path.exists() and not c.path.is_symlink():
            c.before = None   # the pre-M3 spelling of "did not exist" (older callers): creation, exclusive
    verify_unchanged(changes)
    staged: list[tuple[Path, Path]] = []
    try:
        for c in changes:
            target = c.new_path or c.path
            target.parent.mkdir(parents=True, exist_ok=True)
            staged.append((stage_text(target, c.after, c.path if c.before is not None and c.path.exists() else None), target))
    except BaseException as e:
        _unlink_all(t for t, _ in staged)
        if isinstance(e, OSError):
            raise PortfolioError(4, f"could not stage the write: {e}")
        raise
    done: list[Change] = []
    try:
        for c, (tmp, target) in zip(changes, staged):
            if c.new_path is not None or c.before is None:
                os.link(tmp, target)   # exclusive: fails with EEXIST instead of clobbering a file that appeared meanwhile
                done.append(c)         # before the unlink, so an interrupt here still rolls the link back
                tmp.unlink()
            else:
                os.replace(tmp, target)
                done.append(c)
        for c in changes:
            if c.new_path is not None and not same_file(c.new_path, c.path):
                c.path.unlink()
    except BaseException as e:   # an interrupt between two replaces must roll back too
        _unlink_all(t for t, _ in staged)
        failed = _restore(done)
        if failed:
            raise PortfolioError(9, f"write failed ({e}) and these could not be restored: {', '.join(failed)}; restore them from the mirror tag")
        if isinstance(e, FileExistsError):
            raise PortfolioError(7, f"{Path(e.filename or '?').name} appeared since the plan was made; the originals were restored, re-run")
        if isinstance(e, OSError):
            raise PortfolioError(4, f"write failed and the originals were restored: {e}")
        raise


def stage_text(target: Path, text: str, mode_from: Path | None) -> Path:
    """Write ``text`` to a fresh, uniquely named temp file beside ``target`` (never following a symlink), fsynced."""
    fd, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".portfolio-tmp", dir=str(target.parent))
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if mode_from is not None:
            shutil.copymode(mode_from, tmp)
        else:
            os.chmod(tmp, 0o666 & ~UMASK)
    except BaseException:
        _unlink_all([tmp])
        raise
    return tmp


def _unlink_all(paths) -> None:
    for p in paths:
        try:
            Path(p).unlink()
        except OSError:
            pass


def same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _restore(done: list[Change]) -> list[str]:
    """Put each written change back as it was, atomically; return the names that could not be restored."""
    failed = []
    for c in done:
        tmp = None
        try:
            if c.before is None:   # write_changes turned a missing file's "" into None, so "" here is a real empty file
                if c.path.exists():
                    c.path.unlink()   # the file did not exist before
            else:
                tmp = stage_text(c.path, c.before, c.path if c.path.exists() else None)
                os.replace(tmp, c.path)
            if c.new_path is not None and not same_file(c.new_path, c.path) and c.new_path.exists():
                c.new_path.unlink()
        except OSError:
            if tmp is not None:
                _unlink_all([tmp])
            failed.append(c.path.name)
    return failed



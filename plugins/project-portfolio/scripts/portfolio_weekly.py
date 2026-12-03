"""The weekly report (M3): week math, data collection, deterministic rendering, proposals, model slots.

One run of ``portfolio.py weekly`` collects a ``WeeklyData`` snapshot from the vault, the repos and an optional queue pack,
freezes it as ``pack.json``, renders every section from it, and (with ``--apply``) writes ``Weekly YYYY-Www.md`` under the
configured weekly dir, one daily-note line, the regenerated register and, last, the ledger that records the hash of every
proposal line so a ticked box can be checked against it later. The report is deterministic first: a model's four fragments
(``headline``, ``project_detail``, ``ideas_proposed``, ``next_week``) replace slot blocks, and ``--no-model`` leaves the
deterministic text. Nothing here reads a decision; that is ``portfolio_decisions`` (phase 6c). Stdlib only.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Callable

import unicodedata

from portfolio_core import (
    CONTROL_RX, CURRENT_STATE_HEADING, DATED_LINE_RX, Change, Config, FenceTracker, MirrorLock, NoFrontmatter, Page, PortfolioError, _is_invisible, ensure_daily_note, escape_cell,
    escape_untrusted, heading_level, insert_daily_line, iter_dated_lines, iter_history_rows, parse_date, parse_link_target,
    read_exact, resolve_daily_note_path, run_git, scrubbed_git_env, tag_mirror, verify_unchanged, write_changes,
)
from portfolio_lessons import PromotionDiff, key_comment, name_refusal, promotion_diffs, rule8, rule_refusal, target_label
from portfolio_report import Finding, collect_pages, lint_vault, plan_register, resolve_repo
from portfolio_structure import (
    SUPPRESS_REVIVE, SUPPRESS_STRUCTURE, TRACK_ID, Candidate, FoldBack, SignalRow, candidates, check_routed_rows, collect_signals, is_routed_id,
    is_suppressed_until, collect_structure_inputs, fold_back_candidates, load_store, name_only_programs, person_links, plan_store_change,
    rows_from_json, score, store_note, weeks_from_json, window_before,
)

DUE_HOUR = 18
SLOT_NAMES = ("headline", "project_detail", "ideas_proposed", "next_week")
SECTION_TITLES = {1: "Headline", 2: "Active projects", 3: "What moved", 4: "Blocked and waiting", 5: "Ideas review", 6: "Lessons",
                  7: "Next week", 8: "Unrouted and program inbox", 9: "Hygiene", 11: "Icebox and completed", 10: "Decisions and overrides"}
SECTION_ORDER = (1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 10)
MARKER_RX = re.compile(r"^<!-- decisions (\d{4}-W\d{2}) ([0-9a-f]{16}) -->\s*$")
SLOT_OPEN_RX = re.compile(r"^<!-- slot: (\w+) -->\s*$")
SLOT_CLOSE_RX = re.compile(r"^<!-- /slot: (\w+) -->\s*$")
CHECKBOX_RX = re.compile(r"^\s*([-*+•]|\d+[.)])\s+\[[ xX]\]")
ANY_CHECKBOX_RX = re.compile(r"^\s*([-*+•]|\d+[.)])\s+\[[^\]]\]")   # Obsidian draws any one character in the brackets as a task
CONTAINER_PREFIX_RX = re.compile(r"^\s{0,3}(?:>\s?|(?:[-*+•]|\d+[.)])\s+)")
PACK_LIMIT = 400_000
FRAGMENT_LIMIT = 4000
EXCLUDED_REASONS = ("m1 migration", "(recorded; value unchanged)")
EXCLUDED_COMMIT_RX = re.compile(r"^(portfolio: snapshot before|M1 Stream)")
GIT_TIMEOUT = 20
REPO_COMMIT_SUBJECTS = 40
IDEA_EXCERPT_LINES = 30
PACK_VERSION = 3   # 2 (M4 7b): signals, store_window, repo_dirs and the ProjectInfo signal fields; 3 (M4 7e): structure_suppressed and the candidate proposals
PROMOTE_TARGETS = ("project", "repo-agents", "vault-agents", "memory")
# Phase 6c sets this to the decisions grammar's recogniser so a model fragment can never carry a line the parser would read.
GRAMMAR_HOOK: Callable[[str], bool] | None = None


# ------------------------------------------------------------------ week ----
@dataclass(frozen=True)
class Week:
    iso: str              # 2026-W49
    monday: dt.date
    sunday: dt.date
    due: dt.datetime      # the Sunday at 18:00 local, naive

    @property
    def file_stem(self) -> str:
        return f"Weekly {self.iso}"


def week_of(day: dt.date) -> Week:
    y, w, _ = day.isocalendar()
    monday = dt.date.fromisocalendar(y, w, 1)
    sunday = dt.date.fromisocalendar(y, w, 7)
    return Week(f"{y}-W{w:02d}", monday, sunday, dt.datetime.combine(sunday, dt.time(DUE_HOUR, 0)))


def parse_week(s: str) -> Week:
    """``YYYY-Www`` to a Week; a week that does not exist in that ISO year is exit 2."""
    m = re.fullmatch(r"(\d{4})-W(\d{2})", s.strip())
    if not m:
        raise PortfolioError(2, f"not a week: {s!r} (expected YYYY-Www)")
    try:
        monday = dt.date.fromisocalendar(int(m.group(1)), int(m.group(2)), 1)
    except ValueError:
        raise PortfolioError(2, f"not a week: {s!r}")
    return week_of(monday)


def parse_now(s: str) -> dt.datetime:
    try:
        return dt.datetime.strptime(s.strip(), "%Y-%m-%dT%H:%M")
    except ValueError:
        raise PortfolioError(2, f"--now must be YYYY-MM-DDTHH:MM, got {s!r}")


def report_week(now: dt.datetime) -> Week:
    """The ISO week of the most recent Sunday whose 18:00 has passed."""
    this = week_of(now.date())
    if this.due <= now:
        return this
    return week_of(this.monday - dt.timedelta(days=1))


def is_monthly_review(week: Week) -> bool:
    """The first Sunday of a month closes that month: the report adds the icebox and completed review."""
    return week.sunday.day <= 7


# ------------------------------------------------------------------ data ----
@dataclass
class ProjectInfo:
    name: str
    type: str                  # project | program
    status: str | None
    area: str | None
    program: str | None
    milestone: str
    goal: str
    revive_when: str
    status_since: str | None
    repos: list[str]
    aliases: list[str]
    next_step: str             # first unchecked item under **Next steps:**, "" when none
    waiting: str               # the **Waiting on you:** line, "" when none
    path: str                  # vault-relative
    tasks: int = 0             # tasks naming the page whose status is not dropped (structure signals)
    state_lines: int = 0       # non-blank lines under ## Current State & Next Steps
    people: list[str] = field(default_factory=list)   # [[@Name]] links anywhere on the page


@dataclass
class MoveRow:
    page: str
    date: str
    field: str
    old: str
    new: str
    reason: str
    by: str


@dataclass
class InputLine:
    page: str
    date: str
    text: str


@dataclass
class Commit:
    short: str
    date: str
    subject: str


@dataclass
class CaptureLine:
    date: str
    cells: list[str]          # the cells after ``- capture |``


@dataclass
class IdeaInfo:
    name: str
    status: str
    project: str
    created: str | None
    revive_when: str
    promoted_to: str
    path: str
    why_drafted: str = ""         # M4 7d1: the date the Why and Why-not slots were written; defaulted so an earlier version 2 pack still loads
    why_slots: bool = False       # M4 7d1: the note already holds a ``<!-- slot: why`` block (drafted, whatever why_drafted says)


@dataclass
class LessonInfo:
    name: str
    status: str
    rule: str
    promote_to: str
    promoted_to: str
    created: str | None
    project: str
    path: str                     # vault-relative
    moment: str = ""              # M4 7c1; defaulted so a version 2 pack written before 7c1 still loads
    lands_as: str = ""            # M4 7c2: the first line of the diff for the proposed or approved target, or the refusal; frozen at collect


@dataclass
class TaskInfo:
    name: str
    status: str
    project: str
    project_status: str | None    # of the project page; None when unresolved
    last_change: str              # YYYY-MM-DD
    age_source: str               # commit | created | mtime
    path: str


@dataclass
class IceboxEntry:
    name: str
    status: str
    since: str                    # "YYYY-MM-DD" or "before YYYY-MM-DD" or ""
    revive_when: str
    tripped: bool                 # a YYYY-MM-DD in revive_when that has passed


@dataclass
class Proposal:
    n: int
    kind: str                     # idea | lesson | status | task | tasks
    line: str                     # the decision line, as the grammar reads it (no checkbox, no number)
    hash: str                     # sha256 of the normalised line


@dataclass
class WeeklyData:
    week: str
    monday: str
    sunday: str
    generated: str
    monthly: bool
    pack_version: int = PACK_VERSION
    projects: list[ProjectInfo] = field(default_factory=list)
    moved: list[MoveRow] = field(default_factory=list)
    inputs: list[InputLine] = field(default_factory=list)
    commits: dict[str, list[Commit]] = field(default_factory=dict)         # repo path -> commits in the week
    repo_pages: dict[str, list[str]] = field(default_factory=dict)         # repo path -> pages listing it
    repo_errors: list[str] = field(default_factory=list)
    repo_dirs: dict[str, list[str]] = field(default_factory=dict)          # repo path -> top-level directories its week's commits changed
    routed: list[CaptureLine] = field(default_factory=list)
    held: list[CaptureLine] = field(default_factory=list)
    ingests: list[str] = field(default_factory=list)
    ideas: list[IdeaInfo] = field(default_factory=list)
    lessons: list[LessonInfo] = field(default_factory=list)
    stale_tasks: list[TaskInfo] = field(default_factory=list)
    batch_tasks: dict[str, list[str]] = field(default_factory=dict)        # project -> frozen task paths
    program_inbox: list[dict] = field(default_factory=list)                # {kind, name, program, status}
    lint: list[str] = field(default_factory=list)
    lint_total: int = 0
    icebox: list[IceboxEntry] = field(default_factory=list)
    completed: list[str] = field(default_factory=list)
    revive_candidates: list[IceboxEntry] = field(default_factory=list)
    queue: dict | None = None
    decisions_pending: list = field(default_factory=list)                  # phase 6c
    applied_since_last: list[str] = field(default_factory=list)            # phase 6c
    excerpts: dict = field(default_factory=dict)
    waiting: list[dict] = field(default_factory=list)                      # {page, text}
    hygiene: list[str] = field(default_factory=list)
    proposals: list[Proposal] = field(default_factory=list)
    truncated: bool = False
    signals: dict[str, SignalRow] = field(default_factory=dict)                     # this week's structure rows, page -> row
    store_window: dict[str, dict[str, SignalRow]] = field(default_factory=dict)     # earlier stored rows, week -> page -> row
    routed_rows: list[dict] = field(default_factory=list)                           # the queue's routed captures resolved: {id, subject, pages, people}
    structure_suppressed: dict[str, str] = field(default_factory=dict)              # the structure: entries of suppressed.json, key -> until

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=1, ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> WeeklyData:
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as e:
            raise PortfolioError(2, f"pack is not valid JSON: {e}")
        if not isinstance(raw, dict) or "week" not in raw:
            raise PortfolioError(2, "pack is not a weekly pack (no week)")
        if raw.get("pack_version", 1) != PACK_VERSION:
            raise PortfolioError(2, f"pack version {raw.get('pack_version')!r} is not {PACK_VERSION}; re-collect")
        typed = {"projects": ProjectInfo, "moved": MoveRow, "inputs": InputLine, "routed": CaptureLine, "held": CaptureLine, "ideas": IdeaInfo,
                 "lessons": LessonInfo, "stale_tasks": TaskInfo, "icebox": IceboxEntry, "revive_candidates": IceboxEntry, "proposals": Proposal}

        def build(klass, item):
            if not isinstance(item, dict):
                raise TypeError(f"{klass.__name__} entry is not an object")
            obj = klass(**{k: v for k, v in item.items() if k in klass.__dataclass_fields__})   # unknown nested keys are dropped, missing ones fail
            check_field_types(obj)
            return obj

        try:
            kw: dict = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
            for key, klass in typed.items():
                kw[key] = [build(klass, item) for item in kw.get(key, [])]
            kw["commits"] = {k: [build(Commit, c) for c in v] for k, v in kw.get("commits", {}).items()}
            missing = [k for k in ("signals", "store_window", "routed_rows", "structure_suppressed") if k not in raw]
            if missing:
                raise TypeError(f"a version {PACK_VERSION} pack needs {', '.join(missing)}")
            kw["signals"] = rows_from_json(kw["signals"])
            kw["store_window"] = weeks_from_json(kw["store_window"])
            kw["routed_rows"] = check_routed_rows(kw["routed_rows"])
            for item in kw.get("waiting", []):
                if not isinstance(item, dict) or set(item) < {"page", "text"} or not all(isinstance(v, str) for v in item.values()):
                    raise TypeError("waiting entry needs page and text, as strings")
            for item in kw.get("program_inbox", []):
                if not isinstance(item, dict) or set(item) < {"kind", "name", "program", "status"} or not all(isinstance(v, str) for v in item.values()):
                    raise TypeError("program_inbox entry needs kind, name, program and status, as strings")
            if kw.get("queue") is not None:
                validate_queue_pack(kw["queue"])
            data = cls(**kw)
            check_field_types(data, skip=("queue", "commits", "excerpts", "decisions_pending", "program_inbox", "waiting"))
            for name in ("repo_pages", "batch_tasks", "repo_dirs"):
                if not all(isinstance(k, str) and isinstance(v, list) and all(isinstance(x, str) for x in v) for k, v in getattr(data, name).items()):
                    raise TypeError(f"{name} must map names to lists of strings")
            if not all(isinstance(k, str) and k.startswith(SUPPRESS_STRUCTURE) and isinstance(v, str) for k, v in data.structure_suppressed.items()):
                raise TypeError("structure_suppressed must map structure: keys to dates")
            if not isinstance(data.excerpts, dict) or not all(isinstance(x, dict) for x in data.decisions_pending):
                raise TypeError("excerpts must be an object and decisions_pending a list of objects")
        except (TypeError, AttributeError, ValueError) as e:
            raise PortfolioError(2, f"pack has an unexpected shape: {e}")
        week = parse_week(str(data.week))
        if (data.monday, data.sunday) != (week.monday.isoformat(), week.sunday.isoformat()) or parse_date(data.generated) is None:
            raise PortfolioError(2, "pack dates do not match its week")
        # a proposal line is printed verbatim in §10, so a pack may not smuggle a line break, a comment or a control character
        seen_n: set[int] = set()
        for p in data.proposals:
            if not is_safe_proposal_line(p.line) or not is_safe_proposal_line(p.kind):
                raise PortfolioError(2, f"pack proposal {p.n} is not one safe line")
            if p.n < 1 or p.n in seen_n:
                raise PortfolioError(2, f"pack proposal numbers must be unique and positive (saw {p.n})")
            seen_n.add(p.n)
            p.hash = proposal_hash(p.line)
        return data


SIMPLE_TYPES = {"str": (str,), "int": (int,), "bool": (bool,), "str | None": (str, type(None)), "list[str]": (list,)}


def check_field_types(obj, skip: tuple[str, ...] = ()) -> None:
    """Every annotated scalar field of a dataclass read from a pack carries the declared type; a bool is never an int."""
    for f in fields(obj):
        if f.name in skip:
            continue
        ann = f.type if isinstance(f.type, str) else getattr(f.type, "__name__", str(f.type))
        allowed = SIMPLE_TYPES.get(ann)
        if allowed is None:
            continue   # nested or generic: checked by the caller
        value = getattr(obj, f.name)
        if not isinstance(value, allowed) or (ann in ("int", "str") and isinstance(value, bool)):
            raise TypeError(f"{type(obj).__name__}.{f.name} must be {ann}")
        if ann == "list[str]" and not all(isinstance(x, str) for x in value):
            raise TypeError(f"{type(obj).__name__}.{f.name} must be a list of strings")


def is_in_week(d: dt.date | None, week: Week) -> bool:
    return d is not None and week.monday <= d <= week.sunday


def safe_get(page: Page, key: str, hygiene: list[str]) -> str | None:
    try:
        return page.get(key)
    except PortfolioError as e:
        hygiene.append(f"{page.basename}: {e}")
        return None


def safe_list(page: Page, key: str, hygiene: list[str]) -> list[str]:
    try:
        return page.get_list(key)
    except PortfolioError as e:
        hygiene.append(f"{page.basename}: {e}")
        return []


def section_lines(page: Page, heading: str) -> list[str]:
    """Body lines under ``heading`` up to the next heading of the same or a higher level, fences respected for headings."""
    idx = page.find_heading(heading)
    if idx is None:
        return []
    level, fence, out = heading_level(heading), FenceTracker(), []
    for ln in page.lines[idx + 1:]:
        ln = ln.rstrip("\r")
        if not fence.feed(ln):
            lvl = heading_level(ln)
            if lvl and lvl <= level:
                break
        out.append(ln)
    return out


NEXT_STEP_RX = re.compile(r"^\s*- \[ \] (.+?)\s*$")
WAITING_RX = re.compile(r"^\*\*Waiting on you:\*\*\s*(.*?)\s*$")


def text_outside(page: Page, heading: str) -> str:
    """The page's text without the lines of the section under ``heading`` (an author linked in ``## Inputs`` is a source, not a stakeholder)."""
    idx = page.find_heading(heading)
    if idx is None:
        return page.text
    skip = len(section_lines(page, heading))
    return "\n".join(page.lines[:idx] + page.lines[idx + 1 + skip:])


def unquote_git_path(name: str) -> str:
    """A path as git prints it with core.quotePath=false: one with a quote, a backslash or a control character comes C-quoted."""
    if len(name) < 2 or not (name.startswith('"') and name.endswith('"')):
        return name
    body, out, i = name[1:-1], bytearray(), 0
    escapes = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
                continue
            if re.fullmatch(r"[0-7]{3}", body[i + 1:i + 4]):
                out.append(int(body[i + 1:i + 4], 8))
                i += 4
                continue
        out += ch.encode()
        i += 1
    return out.decode("utf-8", "replace")   # a non-UTF-8 name becomes U+FFFD, never a lone surrogate that cannot be written


def collect_projects(cfg: Config, data: WeeklyData) -> tuple[list[Page], dict[str, Page]]:
    pages, _ = collect_pages(cfg)   # its findings (unreadable, duplicate) are lint's, reported once in §9 by lint_vault
    by_name: dict[str, Page] = {}
    for page in pages:
        h: list[str] = []   # schema errors on project pages are lint findings; §9 shows them once through lint_vault
        ptype = safe_get(page, "type", h) or "project"
        body = section_lines(page, CURRENT_STATE_HEADING)
        next_step = next((m.group(1) for ln in body if (m := NEXT_STEP_RX.match(ln))), "")
        waiting = next((m.group(1) for ln in body if (m := WAITING_RX.match(ln))), "")
        info = ProjectInfo(
            name=page.basename, type=ptype, status=safe_get(page, "status", h), area=safe_get(page, "area", h),
            program=parse_link_target(safe_get(page, "program", h)) or None, milestone=safe_get(page, "milestone", h) or "",
            goal=safe_get(page, "goal", h) or "", revive_when=safe_get(page, "revive_when", h) or "",
            status_since=safe_get(page, "status_since", h), repos=safe_list(page, "repos", h), aliases=safe_list(page, "aliases", h),
            next_step=next_step, waiting=waiting, path=str(page.path.relative_to(cfg.vault)),
            state_lines=sum(1 for ln in body if ln.strip()), people=sorted(person_links(text_outside(page, cfg.inputs_heading))))
        if info.type == "project" and info.area and info.area not in cfg.areas:
            data.hygiene.append(f"{page.basename}: area {info.area!r} is not in vocab.areas; listed under unclassified")
        data.projects.append(info)
        by_name[page.basename] = page
        if waiting:
            data.waiting.append({"page": page.basename, "text": waiting})
    return pages, by_name


def is_reason_excluded(reason: str) -> bool:
    r = reason.casefold()
    return any(x in r for x in EXCLUDED_REASONS)


def split_field(cell: str) -> tuple[str, str]:
    """``field: value`` → (field, value); ``—`` and a missing value are empty."""
    if ":" in cell:
        f, v = cell.split(":", 1)
        v = v.strip()
        return f.strip(), "" if v in ("—", "-", "") else v
    return "", "" if cell.strip() in ("—", "-") else cell.strip()


def collect_moves_and_inputs(cfg: Config, pages: list[Page], week: Week, data: WeeklyData) -> None:
    for page in pages:
        for row in iter_history_rows(page, cfg.history_heading):
            d = parse_date(row.get("date"))
            if not is_in_week(d, week) or is_reason_excluded(row.get("reason", "")):
                continue
            f_from, v_from = split_field(row.get("from", ""))
            f_to, v_to = split_field(row.get("to", ""))
            if v_from == v_to:
                continue
            data.moved.append(MoveRow(page.basename, row["date"], f_to or f_from, v_from, v_to, row.get("reason", ""), row.get("by", "")))
        malformed = 0
        fence = FenceTracker()
        for ln in section_lines(page, cfg.inputs_heading):
            if fence.feed(ln):
                continue
            m = DATED_LINE_RX.match(ln)
            if ln.startswith("- ") and ln.strip() != "-" and (m is None or parse_date(m.group(1)) is None):
                malformed += 1
        if malformed:
            data.hygiene.append(f"{page.basename}: {malformed} undated line(s) under {cfg.inputs_heading}")
        for d, text in iter_dated_lines(page, cfg.inputs_heading):
            if is_in_week(d, week):
                data.inputs.append(InputLine(page.basename, d.isoformat(), text))


def git_run(args: list[str], cwd: Path, timeout: int = GIT_TIMEOUT) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(["git", "-c", "core.fsmonitor=", "-c", "core.hooksPath=/dev/null", *args], cwd=str(cwd),
                              capture_output=True, text=True, encoding="utf-8", errors="replace", env=scrubbed_git_env(), timeout=timeout)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None


def collect_commits(week: Week, data: WeeklyData) -> None:
    for info in data.projects:
        for entry in info.repos:
            repo = resolve_repo(entry)
            if repo is None:
                continue
            key = os.path.realpath(repo)   # one key per directory: a symlinked alias or a trailing slash is the same repo
            data.repo_pages.setdefault(key, [])
            if info.name not in data.repo_pages[key]:
                data.repo_pages[key].append(info.name)
    for key in sorted(data.repo_pages):
        repo = Path(key)
        if not repo.is_dir():
            data.repo_errors.append(f"{key}: not a directory")
            data.commits[key] = []
            continue
        top = git_run(["rev-parse", "--show-toplevel"], repo)
        if top is None or top.returncode != 0:
            data.repo_errors.append(f"{key}: not a git repo or git did not finish in {GIT_TIMEOUT}s")
            data.commits[key] = []
            continue
        try:
            if not Path(top.stdout.strip()).resolve() == repo.resolve():
                data.repo_errors.append(f"{key}: inside another repo ({top.stdout.strip()})")
                data.commits[key] = []
                continue
        except OSError as e:
            data.repo_errors.append(f"{key}: {e}")
            data.commits[key] = []
            continue
        r = git_run(["-c", "core.quotePath=false", "log", "--no-merges", "--no-show-signature", f"--after={week.monday.isoformat()}T00:00:00",
                     f"--before={week.sunday.isoformat()}T23:59:59", "--date=format-local:%Y-%m-%d", "--format=%x1e%h%x09%cd%x09%s", "--name-only"], repo)
        if r is None or r.returncode != 0:
            data.repo_errors.append(f"{key}: git log failed or did not finish in {GIT_TIMEOUT}s")
            data.commits[key] = []
            continue
        commits, dirs, counted = [], set(), False
        for ln in r.stdout.split("\n"):
            if ln.startswith("\x1e"):   # a commit header; the sentinel keeps a file named like a header from being read as one
                parts = ln[1:].split("\t", 2)
                counted = len(parts) == 3 and parse_date(parts[1]) is not None and is_in_week(parse_date(parts[1]), week)
                if counted:
                    commits.append(Commit(parts[0], parts[1], parts[2]))
            elif counted and ln:
                top = unicodedata.normalize("NFC", unquote_git_path(ln)).split("/")
                if len(top) > 1:   # a root file (Makefile, PROJECT.md) names no directory: it is no stream
                    dirs.add(top[0])
        data.commits[key] = commits
        if dirs:
            data.repo_dirs[key] = sorted(dirs)


def collect_daily(cfg: Config, week: Week, data: WeeklyData) -> None:
    for i in range(7):
        day = week.monday + dt.timedelta(days=i)
        path = resolve_daily_note_path(cfg, day.isoformat())
        if not path.is_file():
            continue
        try:
            text = read_exact(path)
        except (OSError, PortfolioError) as e:
            data.hygiene.append(f"{path.name}: unreadable: {e}")
            continue
        for ln in text.split("\n"):
            ln = ln.rstrip("\r")
            if ln.startswith("- capture | "):
                cells = [c.strip() for c in ln[len("- capture | "):].split(" | ")]
                (data.held if cells and cells[0] == "held" else data.routed).append(CaptureLine(day.isoformat(), cells))
            elif ln.startswith("- ingest | "):
                data.ingests.append(ln[len("- ingest | "):].strip())


def iter_notes(cfg: Config, rel_dir: str, note_type: str, data: WeeklyData):
    base = cfg.vault / rel_dir
    if not base.is_dir():
        return
    try:
        os.listdir(base)   # rglob swallows PermissionError and would read as "no notes"
        paths = sorted(base.rglob("*.md"))
    except OSError as e:
        raise PortfolioError(4, f"cannot read {base}: {e} (Full Disk Access?)")
    root = cfg.vault.resolve()
    for path in paths:
        if not path.resolve().is_relative_to(root):
            continue   # a symlink out of the vault is not a note
        try:
            page = Page.read(path)
        except NoFrontmatter:
            continue
        except (PortfolioError, OSError) as e:
            data.hygiene.append(f"{path.relative_to(cfg.vault)}: {e}")
            continue
        try:
            if page.get("type") != note_type:
                continue
        except PortfolioError as e:
            data.hygiene.append(f"{page.basename}: {e}")
            continue
        yield page


def idea_from_page(cfg: Config, page: Page, hygiene: list[str]) -> IdeaInfo:
    """An idea note as the report and ``idea-why`` read it; a malformed key is a hygiene line and reads as empty."""
    h = hygiene
    status = safe_get(page, "status", h)
    if not status:
        status = "inbox"
        h.append(f"{page.basename}: idea without status, read as inbox")
    return IdeaInfo(page.basename, status, parse_link_target(safe_get(page, "project", h)), safe_get(page, "created", h),
                    safe_get(page, "revive_when", h) or "", parse_link_target(safe_get(page, "promoted_to", h)),
                    str(page.path.relative_to(cfg.vault)), (safe_get(page, "why_drafted", h) or "").strip(),
                    any(ln.lstrip().startswith("<!-- slot: why") for ln in page.lines[page.fm_end + 1:]))


def ideas_to_draft(ideas: list[IdeaInfo], week: Week, per_week: int) -> tuple[list[IdeaInfo], list[IdeaInfo]]:
    """(the ideas whose Why is drafted this week, the ones that wait): ``exploring`` ideas without ``why_drafted``, oldest
    ``created`` first, up to ``per_week`` less the ideas already drafted in ``week``."""
    done = sum(1 for i in ideas if is_in_week(parse_date(i.why_drafted), week))
    todo = sorted((i for i in ideas if i.status == "exploring" and not i.why_drafted and not i.why_slots), key=lambda i: (parse_date(i.created or "") or dt.date.max, i.name))
    room = max(per_week - done, 0)
    return todo[:room], todo[room:]


def waiting_line(waiting: list[IdeaInfo]) -> str:
    n = len(waiting)
    return f"{n} idea{'' if n == 1 else 's'} wait{'s' if n == 1 else ''} for next week"


def collect_ideas(cfg: Config, week: Week, data: WeeklyData) -> None:
    for page in iter_notes(cfg, cfg.triage.ideas_dir, "idea", data):
        info = idea_from_page(cfg, page, data.hygiene)
        data.ideas.append(info)
        if info.status == "parked":
            d = parse_date(info.revive_when)
            if d is not None and d <= week.sunday:
                data.revive_candidates.append(IceboxEntry(page.basename, "parked idea", info.created or "", info.revive_when, True))
    for i in data.ideas:
        if i.why_slots and not i.why_drafted:
            data.hygiene.append(f"{i.name}: holds Why and why not slots but no why_drafted; set why_drafted, or remove the slots to draft again")
    _, waiting = ideas_to_draft(data.ideas, week, cfg.ideas.why_per_week)
    if waiting:
        data.hygiene.append(waiting_line(waiting))


def lesson_from_page(cfg: Config, page: Page, hygiene: list[str]) -> LessonInfo:
    """A lesson note as the report and ``promote-lesson`` read it; a malformed key is a hygiene line and reads as empty."""
    h = hygiene
    return LessonInfo(page.basename, safe_get(page, "status", h) or "inbox", safe_get(page, "rule", h) or "",
                      safe_get(page, "promote_to", h) or "", parse_link_target(safe_get(page, "promoted_to", h)),
                      safe_get(page, "created", h), parse_link_target(safe_get(page, "project", h)), str(page.path.relative_to(cfg.vault)),
                      safe_get(page, "moment", h) or "")


def collect_lessons(cfg: Config, data: WeeklyData) -> None:
    for page in iter_notes(cfg, cfg.triage.lessons_dir, "lesson", data):
        lesson = lesson_from_page(cfg, page, data.hygiene)
        target = proposed_target(lesson) if lesson.status in ("inbox", "proposed") else lesson.promote_to if lesson.status == "approved" else ""
        if target:
            lesson.lands_as = lands_as(cfg, lesson, target)
        data.lessons.append(lesson)


def diff_first_line(d: PromotionDiff) -> str:
    """The first line of a diff as the user reads it: the bullet without its key comment, or a memory file's first body line."""
    if d.kind != "memory":
        return d.line.removesuffix(" " + key_comment(d.key))
    lines = d.line.split("\n")
    closing = lines.index("---", 1) if "---" in lines[1:] else 0
    return next((ln for ln in lines[closing + 1:] if ln.strip()), "")


def lands_where(cfg: Config, lesson: LessonInfo, target: str) -> tuple[str, str]:
    """Where promoting ``lesson`` to ``target`` would write and the first line of its diff: (``under <heading> in <file>``,
    line), or (``not applied: <refusal>``, ""). Derived from the page as it is now; the apply derives the targets again."""
    diffs = promotion_diffs(cfg, replace(lesson, promote_to=target))
    refused = next((d for d in diffs if d.refusal), None)   # one refused target refuses the whole promotion
    if refused is not None:
        return f"not applied: {refused.refusal}", ""
    first = diffs[0]
    heading = f"under {first.heading} " if first.heading else ""
    more = f" (and {len(diffs) - 1} more file(s))" if len(diffs) > 1 else ""
    return f"{heading}in {target_label(first)}{more}", diff_first_line(first)


def lands_as(cfg: Config, lesson: LessonInfo, target: str) -> str:
    """What promoting ``lesson`` to ``target`` would write, as one line of plain text (page links kept): the first line of the
    diff, its heading and file, or ``not applied: <refusal>``. Shown beside the proposal; the live refusals (visibility,
    branch, dirty file) are checked at apply only."""
    where, line = lands_where(cfg, lesson, target)
    return f"{line} → {where}" if line else where


def task_commit_dates(cfg: Config, git_dir: Path | None, data: WeeklyData) -> dict[str, dt.date]:
    """Newest qualifying mirror commit per task file (vault-relative path), from one ``git log --name-only`` pass."""
    if git_dir is None:
        return {}
    try:
        roots = run_git(git_dir, cfg.vault, "rev-list", "--max-parents=0", "HEAD")
        log = run_git(git_dir, cfg.vault, "-c", "core.quotePath=false", "log", "--no-show-signature", "--format=%x1e%H%x09%ct%x09%s",
                      "--name-only", "--", cfg.triage.tasks_dir)
    except PortfolioError as e:
        data.hygiene.append(f"mirror git log over {cfg.triage.tasks_dir} failed: {e}; task ages fall back to created or mtime")
        return {}
    if roots.returncode != 0 or log.returncode != 0:
        data.hygiene.append(f"mirror git log over {cfg.triage.tasks_dir} failed; task ages fall back to created or mtime")
        return {}
    root_hashes = set(roots.stdout.split())
    out: dict[str, dt.date] = {}
    skip, when = True, None
    for ln in log.stdout.split("\n"):
        if not ln.strip():
            continue
        if ln.startswith("\x1e"):   # a commit header; the sentinel keeps a file named like a header from being read as one
            parts = ln[1:].split("\t", 2)
            if len(parts) == 3 and parts[1].isdigit():
                skip = parts[0] in root_hashes or bool(EXCLUDED_COMMIT_RX.match(parts[2]))
                when = dt.datetime.fromtimestamp(int(parts[1])).date()
                continue
        if skip or when is None:
            continue
        rel = unicodedata.normalize("NFC", ln)
        if rel not in out or out[rel] < when:
            out[rel] = when
    return out


def collect_tasks(cfg: Config, week: Week, git_dir: Path | None, data: WeeklyData) -> None:
    status_of = {p.name: p.status for p in data.projects}
    types_of = {p.name: p.type for p in data.projects}
    commit_dates = task_commit_dates(cfg, git_dir, data)
    open_tasks: list[TaskInfo] = []
    counts: dict[str, int] = {}
    for page in iter_notes(cfg, cfg.triage.tasks_dir, "task", data):
        h = data.hygiene
        status = safe_get(page, "status", h) or "inbox"
        project = parse_link_target(safe_get(page, "project", h))
        if status != "dropped" and project:
            counts[project] = counts.get(project, 0) + 1   # the weight signal counts every task but a dropped one
        if status not in ("inbox", "todo"):
            continue
        rel = str(page.path.relative_to(cfg.vault))
        created = parse_date(safe_get(page, "created", h))
        commit = commit_dates.get(unicodedata.normalize("NFC", rel))
        candidates = [(d, src) for d, src in ((commit, "commit"), (created, "created")) if d is not None]
        if candidates:
            last, source = max(candidates)
        else:
            try:
                last, source = dt.datetime.fromtimestamp(page.path.stat().st_mtime).date(), "mtime"
            except OSError:
                last, source = week.sunday, "mtime"
        info = TaskInfo(page.basename, status, project, status_of.get(project), last.isoformat(), source, rel)
        if types_of.get(project) == "program":
            data.program_inbox.append({"kind": "task", "name": page.basename, "program": project, "status": status})
        if info.project_status in ("icebox", "archived"):
            data.batch_tasks.setdefault(project, []).append(rel)
            continue
        open_tasks.append(info)
    for idea in data.ideas:
        if idea.status == "inbox" and types_of.get(idea.project) == "program":
            data.program_inbox.append({"kind": "idea", "name": idea.name, "program": idea.project, "status": idea.status})
    stale = [t for t in open_tasks if (week.sunday - dt.date.fromisoformat(t.last_change)).days > cfg.weekly.stale_task_days]
    stale.sort(key=lambda t: (t.last_change, t.name))
    data.stale_tasks = stale[:cfg.weekly.proposal_cap]
    for project in data.batch_tasks:
        data.batch_tasks[project].sort()
    for info in data.projects:
        info.tasks = counts.get(info.name, 0)


def collect_lint(cfg: Config, git_dir: Path | None, data: WeeklyData) -> list[Finding]:
    """Every lint finding, uncapped; ``settle_lint`` caps them once the structure review knows which it already covers."""
    try:
        return lint_vault(cfg, git_dir)
    except PortfolioError as e:
        data.hygiene.append(f"lint did not run: {e}")
        return []


def is_program_children_warning(f: Finding) -> bool:
    return f.level == "WARN" and f.check == "program" and f.message.startswith("program with ")


def settle_lint(cfg: Config, found: list[Finding], data: WeeklyData) -> None:
    """The lint list and total the report, the headline, the daily line and ``--json`` all read: every finding except a
    program's "program with N active child" warning that §9 already covers (a program in name only, or one a ``structure:``
    key holds), so one line and one proposal remain and one ``no`` silences both; then capped at ``hygiene_cap``."""
    covered = structure_lint_dupes(data)
    kept = [f for f in found if not (is_program_children_warning(f) and f.page in covered)]
    data.lint_total = len(kept)
    data.lint = [f.format() for f in kept[:cfg.weekly.hygiene_cap]]


def find_pause_start(cfg: Config, page: Page) -> str:
    """When the current paused or icebox spell began: the date of the oldest row of the newest unbroken run of rows into
    paused or icebox; ``before YYYY-MM-DD`` when even that row came from paused or icebox (the M1 rows restate a pause)."""
    start = None
    for row in iter_history_rows(page, cfg.history_heading):   # newest first
        f_to, v_to = split_field(row.get("to", ""))
        d = parse_date(row.get("date"))
        if f_to != "status" or d is None:
            continue
        if v_to not in ("paused", "icebox"):
            break   # the row before the spell: it ended an active stretch
        _, v_from = split_field(row.get("from", ""))
        start = (d, v_from in ("paused", "icebox"))
        if not start[1]:
            break   # this row entered the spell from an active status
    if start is None:
        return ""
    return f"before {start[0].isoformat()}" if start[1] else start[0].isoformat()


def collect_icebox(cfg: Config, pages: list[Page], week: Week, data: WeeklyData) -> None:
    by_name = {p.basename: p for p in pages}
    for info in data.projects:
        if info.type != "project":
            continue
        if info.status == "completed":
            data.completed.append(info.name)
        if info.status not in ("paused", "icebox"):
            continue
        tripped = (d := parse_date(info.revive_when)) is not None and d <= week.sunday
        entry = IceboxEntry(info.name, info.status, find_pause_start(cfg, by_name[info.name]), info.revive_when, tripped)
        data.icebox.append(entry)
        if tripped:
            data.revive_candidates.append(entry)


def collect_waiting(cfg: Config, pages: list[Page], data: WeeklyData) -> None:
    for info in data.projects:
        if info.status != "paused":
            continue
        page = next((p for p in pages if p.basename == info.name), None)
        if page is None:
            continue
        newest = next((r for r in iter_history_rows(page, cfg.history_heading) if split_field(r.get("to", "")) == ("status", "paused")), None)
        if newest and "waiting" in newest.get("reason", "").casefold() and not any(w["page"] == info.name for w in data.waiting):
            data.waiting.append({"page": info.name, "text": newest["reason"]})


def collect_excerpts(cfg: Config, pages: list[Page], data: WeeklyData) -> None:
    by_name = {p.basename: p for p in pages}
    n = cfg.weekly.excerpt_lines
    ex: dict = {"projects": {}, "ideas": {}, "commits": {}}   # inputs are already in data.inputs
    for name in sorted(find_moved_pages(data)):
        page = by_name.get(name)
        if page is None:
            continue
        body = section_lines(page, CURRENT_STATE_HEADING)
        while body and not body[0].strip():
            body = body[1:]
        ex["projects"][name] = body[:n] + (["(truncated)"] if len(body) > n else [])
    for idea in data.ideas:
        if idea.status != "inbox":
            continue
        try:
            page = Page.read(cfg.vault / idea.path)
        except (PortfolioError, OSError):
            continue
        body = [ln.rstrip("\r") for ln in page.lines[page.fm_end + 1:]]
        ex["ideas"][idea.name] = body[:IDEA_EXCERPT_LINES] + (["(truncated)"] if len(body) > IDEA_EXCERPT_LINES else [])
    for repo, commits in data.commits.items():
        ex["commits"][repo] = [c.subject for c in commits[:REPO_COMMIT_SUBJECTS]] + (["(truncated)"] if len(commits) > REPO_COMMIT_SUBJECTS else [])
    data.excerpts = ex


# The pack fields the narration never reads: the weekly agent strips them (and the queue pack's raw `routed` rows) from the copy it puts in
# the model's prompt, and keeps them in the pack file that --from-pack renders from. PACK_LIMIT bounds that model-facing copy only.
MODEL_OMITTED_KEYS = ("signals", "store_window", "routed_rows", "repo_dirs")
MODEL_OMITTED_QUEUE_KEYS = ("routed",)


def model_view(pack: dict) -> dict:
    """The pack as the narration model sees it: ``MODEL_OMITTED_KEYS`` and the queue's ``MODEL_OMITTED_QUEUE_KEYS`` left out."""
    view = {k: v for k, v in pack.items() if k not in MODEL_OMITTED_KEYS}
    if isinstance(view.get("queue"), dict):
        view["queue"] = {k: v for k, v in view["queue"].items() if k not in MODEL_OMITTED_QUEUE_KEYS}
    return view


def model_pack_bytes(data: WeeklyData) -> int:
    """The size PACK_LIMIT bounds: the model-facing copy, serialised as ``to_json`` serialises the whole pack."""
    return len(json.dumps(model_view(asdict(data)), indent=1, ensure_ascii=False, sort_keys=True).encode())


def shrink_pack(data: WeeklyData) -> None:
    """Keep the model-facing copy of the frozen pack (``model_view``) under PACK_LIMIT: excerpts go first (projects, then ideas, then commits),
    then the commit lists. The structure signals ride in the pack file whatever their size; the narration never reads them."""
    if model_pack_bytes(data) <= PACK_LIMIT:
        return
    data.truncated = True
    for key in ("projects", "ideas", "commits"):
        data.excerpts[key] = {}
        if model_pack_bytes(data) <= PACK_LIMIT:
            return
    for cap in (REPO_COMMIT_SUBJECTS, 1):   # a page moved through commits stays moved: at least one commit per repo survives
        data.commits = {k: v[:cap] for k, v in data.commits.items()}
        if model_pack_bytes(data) <= PACK_LIMIT:
            return
    data.hygiene.append(f"pack still over {PACK_LIMIT} bytes after truncation")


def collect(cfg: Config, week: Week, queue_pack: dict | None, today: str, git_dir: Path | None) -> WeeklyData:
    data = WeeklyData(week.iso, week.monday.isoformat(), week.sunday.isoformat(), today, is_monthly_review(week))
    pages, _ = collect_projects(cfg, data)
    collect_moves_and_inputs(cfg, pages, week, data)
    collect_commits(week, data)
    collect_daily(cfg, week, data)
    collect_ideas(cfg, week, data)
    collect_lessons(cfg, data)
    collect_tasks(cfg, week, git_dir, data)
    found = collect_lint(cfg, git_dir, data)
    collect_icebox(cfg, pages, week, data)
    collect_waiting(cfg, pages, data)
    collect_decisions(cfg, week, data)
    drop_suppressed(cfg, today, data)
    data.queue = queue_pack
    if queue_pack is None:
        data.hygiene.append("queue not read")
    collect_structure(cfg, week, data)
    settle_lint(cfg, found, data)
    collect_excerpts(cfg, pages, data)
    data.proposals = build_proposals(cfg, week, data)
    shrink_pack(data)
    return data


def collect_structure(cfg: Config, week: Week, data: WeeklyData) -> None:
    """This week's structure rows and the stored rows before them, both frozen in the pack. A malformed store is one hygiene
    line and an empty window; the rows are still collected, and the render leaves the file alone."""
    type_words = {w for t, ws in cfg.triage.type_aliases.items() for w in (t, *ws)}
    collect_structure_inputs(cfg, data)
    data.signals = collect_signals(data, week.iso, type_words)
    try:
        weeks, _ = load_store(cfg)
    except PortfolioError as e:
        data.hygiene.append(store_note(e))
        return
    data.store_window = window_before(weeks, week.iso, max(cfg.structure.weeks, cfg.structure.idle_weeks) - 1)


def collect_decisions(cfg: Config, week: Week, data: WeeklyData) -> None:
    """s12: what the decisions runs applied since the week began, and what they could not read (the headline's counts)."""
    ledger, _ = load_ledger(cfg)
    since = week.monday - dt.timedelta(days=1)   # the previous report's Sunday: a decision typed after it is news
    prev = resolve_weekly_file(cfg, week_of(week.monday - dt.timedelta(days=1)))
    if prev.is_file():
        try:
            head = re.split(r"\r?\n---\r?\n", read_exact(prev), maxsplit=1)[0]
        except PortfolioError as e:
            data.hygiene.append(f"{prev.name}: cannot be read ({e}); decisions counted from the week's Monday")
            head = ""
        m = re.search(r"^generated:\s*(\d{4}-\d{2}-\d{2})\s*\r?$", head, re.M)
        generated = parse_date(m.group(1)) if m else None
        if generated is not None:
            since = generated
    for key, entry in sorted(ledger.get("keys", {}).items(), key=lambda kv: (str(kv[1].get("applied_on", "")), kv[0])):
        if not isinstance(entry, dict):
            continue
        when = parse_date(str(entry.get("applied_on", "")))
        if when is None or when < since:
            continue
        line, result = str(entry.get("line", "")), str(entry.get("result", ""))
        if result == "applied" and line:
            data.applied_since_last.append(f"{line} ({when.isoformat()})")
        elif result == "not understood":
            data.decisions_pending.append({"kind": "unknown", "line": line, "message": str(entry.get("detail", "")), "when": when.isoformat()})


SUPPRESSED_FILE = "suppressed.json"


def read_suppressed(cfg: Config) -> tuple[dict[str, str], str | None]:
    """``suppressed.json`` read (see ``load_suppressed``) with the exact text it came from, None when absent. A file that
    cannot be read, is not UTF-8 or not that shape is exit 4: the vault, not a decision line, is at fault."""
    path = cfg.vault / cfg.weekly.weekly_dir / SUPPRESSED_FILE
    try:
        if not path.exists() and not path.is_symlink():
            return {}, None
        text = read_exact(path)
    except (OSError, PortfolioError) as e:
        raise PortfolioError(4, f"{path.name} cannot be read ({e}); fix it by hand")
    return load_suppressed(cfg, text), text


def load_suppressed(cfg: Config, text: str | None = None) -> dict[str, str]:
    """``suppressed.json``: a namespaced key → the date a ``candidate [[X]] no`` holds until. ``structure:X`` silences the
    structure candidates (an active leaf, a program), ``revive:X`` the revive candidates (an icebox or paused page, a parked
    idea). A key with neither prefix predates the namespaces and only ever silenced a revive candidate: it is read as
    ``revive:X``, the later date winning when both are present. Exit 4 when the file is not that shape."""
    path = cfg.vault / cfg.weekly.weekly_dir / SUPPRESSED_FILE
    if text is None:
        return read_suppressed(cfg)[0]
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise PortfolioError(4, f"{path.name} is not valid JSON ({e}); fix it by hand")
    if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
        raise PortfolioError(4, f"{path.name} must map page names to dates")
    out: dict[str, str] = {}
    for key, until in data.items():
        if not key.startswith((SUPPRESS_STRUCTURE, SUPPRESS_REVIVE)):
            key = SUPPRESS_REVIVE + key
        if key not in out or (parse_date(until) or dt.date.min) > (parse_date(out[key]) or dt.date.min):
            out[key] = until
    return out


def drop_suppressed(cfg: Config, today: str, data: WeeklyData) -> None:
    """d15: a revive candidate the user answered ``candidate [[X]] no`` stays out of the proposals until its date; the
    ``structure:`` entries ride in the pack, so a ``--from-pack`` render silences the same structure candidates."""
    try:
        suppressed = load_suppressed(cfg)
    except PortfolioError as e:
        data.hygiene.append(f"{SUPPRESSED_FILE}: {e}; no candidate suppressed")
        return
    data.revive_candidates = [c for c in data.revive_candidates if not is_suppressed_until(suppressed, SUPPRESS_REVIVE + c.name, today)]
    data.structure_suppressed = {k: v for k, v in sorted(suppressed.items()) if k.startswith(SUPPRESS_STRUCTURE)}


@dataclass
class StructureFindings:
    """§9's structure review, a function of the pack alone: the scored pages, the candidates, the fold-back candidates and
    the programs in name only, each list without the pages a ``structure:`` suppression silences on the report's date."""
    scores: dict
    candidates: list[Candidate]
    fold_backs: list[FoldBack]
    name_only: list[tuple[str, list[str]]]


def structure_findings(cfg: Config, data: WeeklyData) -> StructureFindings:
    window = dict(data.store_window)
    window[data.week] = data.signals   # this week is the newest, even with no rows: a page gone today is never scored from last week
    quiet = lambda page: is_suppressed_until(data.structure_suppressed, SUPPRESS_STRUCTURE + page, data.generated)   # noqa: E731
    scores = score(window, cfg)
    return StructureFindings(scores, candidates(scores, data.structure_suppressed, data.generated, cfg.structure.min_signals),
                             [f for f in fold_back_candidates(window, cfg) if not quiet(f.program)],
                             [(p, kids) for p, kids in name_only_programs(data) if not quiet(p)])


def structure_proposal(page: str) -> str:
    return f"candidate [[{clean_proposal_text(page)}]] no"


# ------------------------------------------------------------- proposals ----
OUTCOME_MARKER_RX = re.compile(r"\s·\s(?:applied \d{4}-\d{2}-\d{2}(?:\s·\s(?:ready: lesson \[\[[^\]]+\]\] apply [0-9a-f]{8}; lands as: .*|(?:structure|revive) suppressed until \d{4}-\d{2}-\d{2}(?: \(page is [a-z ]+ now\))?))?|(?:not understood|not applied):.*|duplicate|already so)\s*$")   # a marker is a line's suffix; an applied one may carry a detail (a lesson's ready apply line, a suppression's list)
OUTCOME_WORD_RX = re.compile(r"\s·\s(applied|not understood|duplicate|already so|not applied)\b")   # anywhere: a proposal line must not read like one
UNSAFE_LINE_RX = re.compile(r"<|%%|\$\$")


def is_safe_proposal_line(line: object) -> bool:
    """A proposal line or kind read from a pack or the ledger: one line with no control or invisible character, nothing that
    opens a tag, comment or math block, and no outcome marker of its own. ``build_proposals`` never produces any of these."""
    return (isinstance(line, str) and not CONTROL_RX.search(line) and not any(_is_invisible(ch) for ch in line)
            and not UNSAFE_LINE_RX.search(line) and not OUTCOME_WORD_RX.search(line))


def proposal_hash(line: str) -> str:
    """sha256 of a proposal's decision text: checkbox state, number and any ``·`` outcome marker removed, whitespace collapsed.

    A proposal line never contains `` · `` itself (``clean_proposal_text``), so the marker split can only remove what 6c appended.
    """
    s = line.strip()
    s = re.sub(r"^([-*+•]|\d+[.)])\s+", "", s)
    s = re.sub(r"^\[[ xX]\]\s*", "", s)
    s = re.sub(r"^\d+\s*·\s*", "", s)
    s = OUTCOME_MARKER_RX.split(s, maxsplit=1)[0]
    s = re.sub(r"\s+", " ", s).strip()
    return hashlib.sha256(s.encode()).hexdigest()


def format_month(d: str | None) -> str:
    dd = parse_date(d)
    return dd.strftime("%B %Y") if dd else "an unknown date"


def proposed_target(lesson: LessonInfo) -> str:
    """The target an inbox lesson's ``promote to`` proposal names: its own ``promote_to`` when valid, else the project page."""
    return lesson.promote_to if lesson.promote_to in PROMOTE_TARGETS else "project"


def apply_line(lesson: LessonInfo) -> str:
    """The decision that lands an approved lesson; ``rule8`` names the rule the report showed."""
    return f"lesson [[{clean_proposal_text(lesson.name)}]] apply {rule8(lesson.rule)}"


def can_propose_apply(cfg: Config, lesson: LessonInfo) -> bool:
    """An approved lesson gets an apply proposal unless the lesson and the config alone refuse it (no valid target, no rule, no
    project for a page or repo target, no memory_dir), so the proposals stay a function of the pack. A refusal that depends on
    the vault (no repos, a public repo, a dirty file) is answered at apply as ``not applied``."""
    if lesson.promote_to not in PROMOTE_TARGETS or name_refusal(lesson.name) or rule_refusal(lesson.rule):
        return False
    if lesson.promote_to in ("project", "repo-agents") and not lesson.project:
        return False
    return not (lesson.promote_to == "memory" and not cfg.lessons.memory_dir)


def build_proposals(cfg: Config, week: Week, data: WeeklyData) -> list[Proposal]:
    """The proposal lines the user ticks. Every page name goes through clean_proposal_text, like every other link in the report;
    a page whose name needs cleaning will not resolve when the line is applied (6c reports it as not understood)."""
    lines: list[tuple[str, str]] = []
    park_until = (week.sunday + dt.timedelta(days=90)).isoformat()
    for idea in data.ideas:
        if idea.status != "inbox":
            continue
        created = parse_date(idea.created)
        age = (week.sunday - created).days if created is not None else None
        if age is not None and age > cfg.weekly.stale_task_days:
            lines.append(("idea", f"idea [[{clean_proposal_text(idea.name)}]] park until {park_until}: in inbox since {format_month(idea.created)}"))
        else:
            lines.append(("idea", f"idea [[{clean_proposal_text(idea.name)}]] keep"))
    for lesson in data.lessons:
        if lesson.status == "inbox":
            lines.append(("lesson", f"lesson [[{clean_proposal_text(lesson.name)}]] promote to {proposed_target(lesson)}"))
        elif lesson.status == "approved" and can_propose_apply(cfg, lesson):
            lines.append(("lesson", apply_line(lesson)))
    for cand in data.revive_candidates:
        if cand.status == "parked idea":
            lines.append(("idea", f"idea [[{clean_proposal_text(cand.name)}]] keep"))
        else:
            lines.append(("status", f"status [[{clean_proposal_text(cand.name)}]] active: revive condition passed ({clean_proposal_text(escape_untrusted(cand.revive_when), link=False)})"))
    for task in data.stale_tasks:
        lines.append(("task", f"task [[{clean_proposal_text(task.name)}]] drop: untouched since {task.last_change}"))
    if data.monthly:
        for project, paths in sorted(data.batch_tasks.items()):
            lines.append(("tasks", f"tasks [[{clean_proposal_text(project)}]] drop: {len(paths)} open task(s) of an icebox or archived project"))
    found = structure_findings(cfg, data)
    pages = [c.page for c in found.candidates] + [f.program for f in found.fold_backs] + [p for p, _ in found.name_only]
    for page in dict.fromkeys(pages):
        lines.append(("candidate", structure_proposal(page)))
    out = []
    for n, (kind, line) in enumerate(lines, 1):
        line = escape_cell(line.replace("\n", " ").replace("\r", " "))
        out.append(Proposal(n, kind, line, proposal_hash(line)))
    return out


# ------------------------------------------------------------- rendering ----
def escape_text(s: str | None) -> str:
    return escape_untrusted(s or "")


def format_cell(s: str | None) -> str:
    return escape_cell(escape_untrusted(s or ""))


WIKILINK_RX = re.compile(r"\[\[([^\]\n|#]+)(\|[^\]\n]*)?\]\]")


def escape_text_keeping_links(s: str | None) -> str:
    """``escape_untrusted`` that keeps ``[[Page]]`` links whole: for Inputs and ingest lines, which are lists of references.

    The link target is a page name (control characters and pipes removed), the display alias is escaped like any text.
    """
    def seg(text: str) -> str:   # escape_untrusted strips; keep one space at each boundary so links stay separated from words
        if not text:
            return ""
        if not text.strip():
            return " "
        return (" " if text[0].isspace() else "") + escape_untrusted(text) + (" " if text[-1].isspace() else "")

    out: list[str] = []
    pos = 0
    for m in WIKILINK_RX.finditer(s or ""):
        before = seg((s or "")[pos:m.start()])
        if before.endswith("!"):   # after escaping, which strips invisibles: "!\u200b[[X]]" must not become an embed
            before = before[:-1] + "&#33;"
        out.append(before)
        target = clean_link_target(m.group(1))
        alias = m.group(2)
        out.append("[[" + target + (("|" + escape_untrusted(alias[1:])) if alias else "") + "]]")
        pos = m.end()
    out.append(seg((s or "")[pos:]))
    return "".join(out).strip()


LINK_TARGET_UNSAFE_RX = re.compile(r"[\x00-\x1f\x7f|<>`\\#^\[\]]|\$\$+|%%+")


def clean_link_target(name: str) -> str:
    """A wikilink target: a vault basename with nothing that renders removed: comment openers, ``$$`` and ``%%`` runs (math and
    Obsidian comments; a single ``$`` stays, the vault names tickers ``$BTC``), pipes, backticks, and the heading and block anchors
    ``#`` and ``^`` (Obsidian forbids ``# ^ [ ] |`` in note names, so a real page loses nothing)."""
    return re.sub(r"\s+", " ", LINK_TARGET_UNSAFE_RX.sub(" ", name)).strip()


def clean_proposal_text(text: str, link: bool = True) -> str:
    """Text inside a proposal line: a link target or a value, with the ``·`` separator replaced so the line can never carry
    an outcome marker of its own and two different lines can never hash alike."""
    return (clean_link_target(text) if link else text).replace("·", "-")


def format_link(name: str) -> str:
    """A wikilink to a vault page. A filename can carry ``<!--`` or ``$$``, so the target is cleaned like any link target."""
    return "[[" + escape_cell(clean_link_target(name)) + "]]"


def deterministic_headline(data: WeeklyData) -> str:
    active = [p for p in data.projects if p.type == "project" and p.status == "active"]
    moved_names = find_moved_pages(data)
    moved_active = len([p for p in active if p.name in moved_names])
    return (f"moved {moved_active} of {len(active)} projects · waiting on you {len(data.waiting)} · proposals {len(data.proposals)} · "
            f"not understood {len([d for d in data.decisions_pending if d.get('kind') == 'unknown']) if data.decisions_pending else 0} · "
            f"captures held {count_held(data)} · hygiene {data.lint_total}")


def count_held(data: WeeklyData) -> int:
    """Held captures this week, one per item id across the daily notes and the queue pack."""
    ids: set[str] = set()
    unnumbered = 0
    for h in data.held:
        m = next((re.match(r"^item (\S+)$", c) for c in h.cells if re.match(r"^item (\S+)$", c)), None)
        if m:
            ids.add(m.group(1))
        else:
            unnumbered += 1
    if isinstance(data.queue, dict):
        for item in data.queue.get("held", []):
            ids.add(str(item.get("id", f"queue-{unnumbered}")))
    return len(ids) + unnumbered


def find_moved_pages(data: WeeklyData) -> dict[str, str]:
    """Page → how it moved: ``rows``, ``inputs``, ``commits`` or ``(shared)`` when only shared-repo commits."""
    out: dict[str, str] = {}
    for m in data.moved:
        out[m.page] = "rows"
    for i in data.inputs:
        out.setdefault(i.page, "inputs")
    for repo, pages in data.repo_pages.items():
        if not data.commits.get(repo):
            continue
        for p in pages:
            label = "(shared)" if len(pages) > 1 else "commits"
            if p not in out or (out[p] == "(shared)" and label == "commits"):
                out[p] = label
    return out


def wrap_slot(name: str, body: list[str]) -> list[str]:
    return [f"<!-- slot: {name} -->", *body, f"<!-- /slot: {name} -->"]


def render_active(cfg: Config, data: WeeklyData) -> list[str]:
    out: list[str] = []
    moved = find_moved_pages(data)
    waiting = {w["page"]: w["text"] for w in data.waiting}
    for area in cfg.areas + ["unclassified"]:
        rows = [p for p in data.projects if p.type == "project" and p.status == "active"
                and ((p.area if p.area in cfg.areas else "unclassified") == area)]
        if not rows:
            continue
        out += [f"### {area}", "", "| Program | Project | Status | Moved this week | Waiting on you |", "|---|---|---|---|---|"]
        for p in sorted(rows, key=lambda p: (p.program or "", p.name)):
            out.append(f"| {format_link(p.program) if p.program else '—'} | {format_link(p.name)} | {format_cell(p.status)} | {format_cell(moved.get(p.name, '—'))} | {format_cell(waiting.get(p.name, '—'))} |")
        out.append("")
    return out or ["No active projects.", ""]


def render_moved(data: WeeklyData) -> list[str]:
    out: list[str] = []
    pages = sorted(find_moved_pages(data))
    if not pages:
        out.append("Nothing moved this week.")
    for name in pages:
        out += [f"### {format_link(name)}", ""]
        rows = [m for m in data.moved if m.page == name]
        if rows:
            out += ["| Date | Field | From | To | Reason | By |", "|---|---|---|---|---|---|"]
            out += [f"| {format_cell(m.date)} | {format_cell(m.field)} | {format_cell(m.old or '—')} | {format_cell(m.new or '—')} | {format_cell(m.reason)} | {format_cell(m.by)} |" for m in rows]
            out.append("")
        inputs = [i for i in data.inputs if i.page == name]
        if inputs:
            out += [f"- {format_cell(i.date)} · {escape_text_keeping_links(i.text)}" for i in inputs] + [""]
        for repo, pages_ in sorted(data.repo_pages.items()):
            if name in pages_ and len(pages_) == 1 and data.commits.get(repo):
                out += [f"Commits in `{escape_text(Path(repo).name)}`:", ""]
                out += [f"- {format_cell(c.date)} `{escape_text(c.short)}` {escape_text(c.subject)}" for c in data.commits[repo]] + [""]
    shared = [(r, ps) for r, ps in sorted(data.repo_pages.items()) if len(ps) > 1 and data.commits.get(r)]
    if shared:
        out += ["### Shared repos", ""]
        for repo, ps in shared:
            out += [f"`{escape_text(Path(repo).name)}` (" + ", ".join(format_link(p) for p in ps) + "):", ""]
            out += [f"- {format_cell(c.date)} `{escape_text(c.short)}` {escape_text(c.subject)}" for c in data.commits[repo]] + [""]
    if data.repo_errors:
        out += ["Repos not read: " + "; ".join(escape_text(e) for e in data.repo_errors), ""]
    return out


def render_blocked(data: WeeklyData) -> list[str]:
    out: list[str] = []
    if data.waiting:
        out += ["| Project | Waiting on you |", "|---|---|"] + [f"| {format_link(w['page'])} | {format_cell(w['text'])} |" for w in data.waiting] + [""]
    paused = [p for p in data.projects if p.type == "project" and p.status == "paused"]
    if paused:
        out += ["| Paused | Since | Revive when |", "|---|---|---|"]
        out += [f"| {format_link(p.name)} | {format_cell(p.status_since or '—')} | {format_cell(p.revive_when or '—')} |" for p in sorted(paused, key=lambda p: p.name)] + [""]
    return out or ["Nothing blocked.", ""]


def idea_status_cell(idea: IdeaInfo) -> str:
    return f"{idea.status}; Why and why not drafted {idea.why_drafted}" if idea.why_drafted else idea.status


def render_ideas(data: WeeklyData) -> list[str]:
    out: list[str] = []
    live = [i for i in data.ideas if i.status in ("inbox", "exploring")]
    if live:
        out += ["| Idea | Status | Project | Created |", "|---|---|---|---|"]
        out += [f"| {format_link(i.name)} | {format_cell(idea_status_cell(i))} | {format_link(i.project) if i.project else '—'} | {format_cell(i.created or '—')} |" for i in sorted(live, key=lambda i: (i.status, i.name))] + [""]
    else:
        out += ["No ideas in inbox or exploring.", ""]
    revived = [c for c in data.revive_candidates if c.status == "parked idea"]
    if revived:
        out += ["Parked ideas whose revive date has passed: " + ", ".join(f"{format_link(c.name)} ({format_cell(c.revive_when)})" for c in revived), ""]
    return out


def render_lands_as(lesson: LessonInfo) -> str:
    return escape_cell(escape_text_keeping_links(lesson.lands_as)) if lesson.lands_as else "—"


def render_lessons(cfg: Config, data: WeeklyData) -> list[str]:
    inbox = [l for l in data.lessons if l.status in ("inbox", "proposed")]
    ready = [l for l in data.lessons if l.status == "approved" and can_propose_apply(cfg, l)]   # the rows §10 proposes
    if not inbox and not ready:
        return ["No lessons waiting.", ""]
    out: list[str] = []
    if inbox:
        out += ["| Lesson | Status | Rule | Promote to | Lands as |", "|---|---|---|---|---|"]
        out += [f"| {format_link(l.name)} | {format_cell(l.status)} | {format_cell(l.rule)} | {format_cell(proposed_target(l))} "
                f"| {render_lands_as(l)} |" for l in inbox] + [""]
    if ready:
        out += ["Ready to land (one `apply` proposal each in §10; its code names the rule shown here):", "",
                "| Lesson | Target | Lands as |", "|---|---|---|"]
        out += [f"| {format_link(l.name)} | {format_cell(l.promote_to or '—')} | {render_lands_as(l)} |" for l in ready] + [""]
    return out


def render_next_week(data: WeeklyData) -> list[str]:
    out: list[str] = []
    for p in sorted((p for p in data.projects if p.type == "project" and p.status == "active"), key=lambda p: p.name):
        if p.milestone:
            out.append(f"- {format_link(p.name)}: {escape_text_keeping_links(p.milestone)}")
        elif p.next_step:
            out.append(f"- {format_link(p.name)}: {escape_text_keeping_links(p.next_step)} (from next steps)")
        else:
            out.append(f"- {format_link(p.name)}: no milestone set")
    return out or ["No active projects."]


def render_unrouted(data: WeeklyData) -> list[str]:
    out: list[str] = []
    q = data.queue if isinstance(data.queue, dict) else None
    held = [h for h in (q.get("held", []) if q else []) if str(h.get("reason", "")) != "sender"]   # sender holds are a count, not rows (s11)
    if held:
        out += ["| Item | Subject | Held because | Age |", "|---|---|---|---|"]
        for h in held:
            out.append(f"| {format_cell(str(h.get('id', '?')))} | {format_cell(str(h.get('subject', '')))} | {format_cell(str(h.get('reason', h.get('last_error', ''))))} | {format_cell(str(h.get('age', '')))} |")
        out.append("")
    if q and q.get("needs_login"):
        out += [f"Behind a login wall: {len(q['needs_login'])} item(s).", ""]
    if q and q.get("sender_holds"):
        out += [f"Sender holds (not routed): {int(q['sender_holds'])}.", ""]
    if q and isinstance(q.get("metrics"), dict):
        m = q["metrics"]
        out += ["Capture metrics this week: " + ", ".join(f"{escape_text(str(k))} {escape_text(str(m[k]))}" for k in
                                                          ("received", "routed", "median_route_minutes", "needs_login", "dropped") if k in m)
                + (f"; replies {int(q['replies'])}" if isinstance(q.get("replies"), int) else "") + ".", ""]
    if data.held:
        out += ["Held in the daily notes this week:", ""] + [f"- {format_cell(h.date)} · " + " · ".join(format_cell(c) for c in h.cells[1:]) for h in data.held] + [""]
    if not q:
        out += ["Queue not read.", ""]
    if data.ingests:
        out += [f"Ingested this week: {len(data.ingests)}", ""] + [f"- {escape_text_keeping_links(i)}" for i in data.ingests] + [""]
    if data.program_inbox:
        out += ["Program inbox (items parked on a program page, not a leaf):", "", "| Kind | Item | Program | Status |", "|---|---|---|---|"]
        out += [f"| {format_cell(i['kind'])} | {format_link(i['name'])} | {format_link(i['program'])} | {format_cell(i['status'])} |" for i in data.program_inbox] + [""]
    return out


def stream_label(sid: str, sig) -> str:
    if sid == TRACK_ID and sig.milestones:
        return "milestone (" + " → ".join(escape_text(m) for m in sig.milestones) + ")"
    return escape_text(sid)


def signal_evidence(sig) -> list[str]:
    """One evidence phrase per signal at threshold, in the order the scorer names them."""
    out = []
    for name in sig.fired:
        if name == "streams":
            out.append(f"streams: {len(sig.streams)} (" + " | ".join(", ".join(stream_label(i, sig) for i in c) for c in sig.streams) + ")")
        elif name == "homes":
            out.append(f"homes: {sig.homes} repos")
        elif name == "stakeholders":
            out.append("stakeholders: " + ", ".join(format_link(x) for x in sig.stakeholders))
        elif name == "captures":
            top = max(sig.captures.values())
            out.append("captures: " + ", ".join(f"{escape_text(t)} ×{n}" for t, n in sig.captures.items() if n == top))
        elif name == "weight":
            out.append(f"weight: {sig.tasks} tasks, {sig.state_lines} state lines")
        elif name == "pause":
            out.append("pause: " + "; ".join(escape_text(m) for m in sig.parked))
    return out


def proposal_ref(data: WeeklyData, page: str) -> str:
    line = escape_cell(structure_proposal(page))   # the form build_proposals stores
    n = next((p.n for p in data.proposals if p.line == line), None)
    return f" Proposal {n} in §10 (`{line}`) silences it for 90 days." if n is not None else ""


def render_structure(cfg: Config, data: WeeklyData) -> list[str]:
    """§9's structure review: candidates with their evidence, fold-back candidates and programs in name only. Each is a line
    and a ``candidate [[X]] no`` proposal; a yes is the user's own ``set-program`` work. Nothing when no page was scored and no
    program is in name only."""
    found = structure_findings(cfg, data)
    out: list[str] = []
    if found.candidates:
        out += ["Structure candidates:", ""]
        for c in found.candidates:
            sig = c.signals
            split = (" Proposed split: " + " and ".join("{" + ", ".join(stream_label(i, sig) for i in cl) + "}" for cl in sig.streams) + "."
                     if len(sig.streams) >= 2 else "")
            out.append(f"- {format_link(c.page)} looks like a program ({len(sig.fired)} signals over {sig.weeks[0]} to {sig.weeks[-1]}): "
                       + "; ".join(signal_evidence(sig)) + "." + split + proposal_ref(data, c.page))
        out.append("")
    elif found.scores:
        weeks = sorted({w for sig in found.scores.values() for w in sig.weeks})
        out += [f"Structure review: no structure candidate ({len(found.scores)} page(s) scored over {weeks[0]} to {weeks[-1]}).", ""]
    if found.fold_backs:
        out += ["Fold-back candidates:", ""]
        for f in found.fold_backs:
            out.append(f"- {format_link(f.program)}: only {format_link(f.active)} moved or committed over {f.weeks[0]} to {f.weeks[-1]}; "
                       + ", ".join(format_link(x) for x in f.idle) + " did neither. Fold back into one project?" + proposal_ref(data, f.program))
        out.append("")
    if found.name_only:
        out += ["Programs in name only:", ""]
        for prog, kids in found.name_only:
            has = f"one child, {format_link(kids[0])}" if kids else "no children"
            out.append(f"- {format_link(prog)} has {has}." + proposal_ref(data, prog))
        out.append("")
    return out


def structure_lint_dupes(data: WeeklyData) -> set[str]:
    """Programs whose lint "program with N active child(ren)" warning §9 already covers: those listed as in name only, and
    those a ``structure:`` suppression silences, so one line and one proposal remain and one ``no`` silences both."""
    quiet = {k[len(SUPPRESS_STRUCTURE):] for k in data.structure_suppressed if is_suppressed_until(data.structure_suppressed, k, data.generated)}
    return {p for p, _ in name_only_programs(data)} | {p for p in quiet if any(x.name == p and x.type == "program" for x in data.projects)}


def render_hygiene(cfg: Config, data: WeeklyData) -> list[str]:
    out: list[str] = render_structure(cfg, data)
    if data.lint:
        out += [f"Lint: {data.lint_total} finding(s)" + (f", first {len(data.lint)}:" if data.lint_total > len(data.lint) else ":"), ""]
        out += [f"- {escape_text(l)}" for l in data.lint] + [""]
    if data.hygiene:
        out += ["Report notes (not counted in the headline):", ""] + [f"- {escape_text(h)}" for h in data.hygiene] + [""]
    return out or ["Clean.", ""]


def render_icebox(data: WeeklyData) -> list[str]:
    if not data.monthly:
        return ["Monthly review; next on the first Sunday of the month.", ""]
    out: list[str] = []
    if data.icebox:
        out += ["| Project | Status | Since | Revive when |", "|---|---|---|---|"]
        out += [f"| {format_link(e.name)} | {format_cell(e.status)} | {format_cell(e.since or '—')} | {format_cell(e.revive_when or '—')}{' ⚠️ passed' if e.tripped else ''} |" for e in sorted(data.icebox, key=lambda e: e.name)] + [""]
    if data.completed:
        out += ["Completed: " + ", ".join(format_link(n) for n in sorted(data.completed)), ""]
    parked = [i for i in data.ideas if i.status == "parked"]
    if parked:
        out += ["| Parked idea | Revive when |", "|---|---|"] + [f"| {format_link(i.name)} | {format_cell(i.revive_when or '—')} |" for i in sorted(parked, key=lambda i: i.name)] + [""]
    if data.batch_tasks:
        out += ["Open tasks of icebox or archived projects (one batch proposal each in §10): " +
                ", ".join(f"{format_link(p)} {len(ps)}" for p, ps in sorted(data.batch_tasks.items())), ""]
    return out or ["Nothing in the icebox.", ""]


def render_decisions(data: WeeklyData, marker: str) -> list[str]:
    applied = "; ".join(escape_text_keeping_links(a) for a in data.applied_since_last) if data.applied_since_last else "none"
    out = [f"> Applied since last report: {applied}", "", "Proposed (tick a box, or reply `ok 1,3` / `2 drop: reason`):", ""]
    out += [f"- [ ] {p.n} · {p.line}" for p in data.proposals] or ["(no proposals this week)"]
    out += ["", marker, "", "Your lines (one decision per line; `status|milestone|archive|idea|task|tasks|lesson|plan|move|route|candidate`):", "", "- "]
    return out


def new_marker(week: Week) -> str:
    return f"<!-- decisions {week.iso} {secrets.token_hex(8)} -->"


def render_report(cfg: Config, data: WeeklyData, model: dict | None, decisions_block: list[str] | None, marker: str,
                  applied: int = 0, unknown: int = 0) -> str:
    """The whole file. ``model`` fragments fill their slots; ``decisions_block`` replaces §10's body (``--force``)."""
    week = parse_week(data.week)
    narrated = bool(model)
    fm = ["---", "type: weekly-report", f"week: {data.week}", f"from: {data.monday}", f"to: {data.sunday}", f"generated: {data.generated}",
          f"narrated: {'true' if narrated else 'false'}", f"proposals: {len(data.proposals)}", f"decisions_applied: {applied}",
          f"decisions_unknown: {unknown}", "---", ""]
    body: list[str] = [f"# {week.file_stem} ({data.monday} to {data.sunday})", ""]
    sections = {
        1: wrap_slot("headline", [deterministic_headline(data)]),
        2: render_active(cfg, data),
        3: wrap_slot("project_detail", render_moved(data)),
        4: render_blocked(data),
        5: wrap_slot("ideas_proposed", render_ideas(data)),
        6: render_lessons(cfg, data),
        7: wrap_slot("next_week", render_next_week(data)),
        8: render_unrouted(data),
        9: render_hygiene(cfg, data),
        11: render_icebox(data),
        10: decisions_block if decisions_block is not None else render_decisions(data, marker),
    }
    for n in SECTION_ORDER:
        body += [f"## {n}. {SECTION_TITLES[n]}", ""] + sections[n]
        if body[-1] != "":
            body.append("")
    text = "\n".join(fm + body)
    if model:
        text = fill_slots(text, model)
    check_headings(text)   # a field from a pack or a page can never add or hide a section
    return text


# ----------------------------------------------------- model pack and slots ----
REMOTE_REF_RX = re.compile(r"!?\[[^\]]*\]\s*\(|<[a-z][a-z0-9+.-]*:|\b[a-z][a-z0-9+.-]*://", re.I)   # inline link or image, autolink, bare URL


STRICT_FRAGMENT_LIMIT = 1200   # [ideas].fragment_chars default
STRICT_TAG_RX = re.compile(r"(?<!\w)#(?=[\w/-]*[^\W\d])")   # a tag after any non-word character, e.g. (#tag): one non-digit anywhere
BLOCK_ID_RX = re.compile(r"(?:^|\s)\^[A-Za-z0-9-]+\s*$", re.MULTILINE)
FOOTNOTE_RX = re.compile(r"\[\^[^\]]*\]|\^\[")
# $x$ math: an unescaped dollar (any even run of backslashes before it), no space inside either dollar, one line break allowed
INLINE_MATH_RX = re.compile(r"(?:^|[^\\$])(?:\\\\)*\$(?=[^\s$])(?:[^$\n]|\n(?!\s*\n))*?(?<=[^\s$\\])\$(?!\$)")
LIST_LINE_RX = re.compile(r"^\s*(?:[-*+•]|\d+[.)])(?:\s|$)")
FENCE_LINE_RX = re.compile(r"^\s*(?:`{3,}|~{3,})")   # matched against every container depth of a line
INLINE_FIELD_RX = re.compile(r"::")   # a Dataview inline field: `key:: value` on a line, or bracketed anywhere, [key:: v] or (key:: v)
BIDI_CHARS = set("\u061c\u200e\u200f") | {chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A))}
ZERO_WIDTH_CHARS = set("\u200b\u200c\u200d\u2060\ufeff")


def strict_char_reasons(fragment: str) -> set[str]:
    """Characters strict mode refuses: every control character (``CONTROL_RX``, line and paragraph separators included) but a
    line feed and a tab, bidi controls, zero-width characters and every other invisible one (Unicode tag characters too)."""
    why: set[str] = set()
    for ch in set(fragment):
        if ch in "\n\t":
            continue
        if CONTROL_RX.match(ch):
            why.add("control character")
        elif ch in BIDI_CHARS:
            why.add("bidi control")
        elif ch in ZERO_WIDTH_CHARS:
            why.add("zero-width character")
        elif _is_invisible(ch):
            why.add("invisible character")
    return why


def find_refusal_reasons(fragment: str, recognised: Callable[[str], bool] | None = None, strict: bool = False,
                         limit: int | None = None) -> list[str]:
    """Why a model fragment is refused (§5.1); empty when it is acceptable.

    ``strict`` (an idea's Why and Why-not, M4 7d1) adds: no control, bidi or invisible character, wikilink, tag, block id,
    footnote, math, backtick, fence line, Dataview inline field or list line (at any blockquote or list depth), and a length
    limit of ``limit`` (default 1,200) instead of the report's 4,000: the text is prose in a note, never vault syntax.
    """
    why: list[str] = []
    cap = (limit or STRICT_FRAGMENT_LIMIT) if strict else (limit or FRAGMENT_LIMIT)
    if len(fragment) > cap:
        why.append(f"over {cap} characters")
    if strict:
        why += strict_char_reasons(fragment)
        if "[[" in fragment:
            why.append("wikilink")
        if STRICT_TAG_RX.search(fragment):
            why.append("tag")
        if BLOCK_ID_RX.search(fragment):
            why.append("block id")
        if FOOTNOTE_RX.search(fragment):
            why.append("footnote")
        if INLINE_MATH_RX.search(fragment):
            why.append("math")
        if "`" in fragment:
            why.append("backtick")
        if INLINE_FIELD_RX.search(fragment):
            why.append("inline field")
    if "\r" in fragment:
        why.append("carriage return")
    if "\x00" in fragment:
        why.append("NUL")
    if "<!--" in fragment:
        why.append("HTML comment")
    if "%%" in fragment:
        why.append("Obsidian comment")
    if "$$" in fragment:
        why.append("math block")
    if re.search(r"<[A-Za-z!/?]", fragment):
        why.append("HTML tag")
    if REMOTE_REF_RX.search(fragment):
        why.append("link or image with a URL")   # a rendered remote image or a click-through would carry the vault's text off the machine
    if "![[" in fragment:
        why.append("embed")
    fence = FenceTracker()
    for raw in fragment.split("\n"):
        # a heading, checkbox or HTML block inside a blockquote or a (nested) list item still renders as one: test the innermost line
        probes, ln = [raw], raw
        while (m := CONTAINER_PREFIX_RX.match(ln)) and m.end() > 0:
            ln = ln[m.end():]
            probes.append(ln)   # every container depth: `> - [ ] x` is a checkbox one level in
        for probe in probes:
            if re.match(r"^\s{0,3}#{1,6}(\s|$)", probe):
                why.append("ATX heading")
            if re.match(r"^\s{0,3}(=+|-+)\s*$", probe):
                why.append("setext underline")
            if re.match(r"^\s{0,3}<", probe):
                why.append("HTML block")
            if re.match(r"^\s{0,3}\[[^\]]+\]:", probe):
                why.append("reference definition")
            if ANY_CHECKBOX_RX.match(probe):
                why.append("checkbox line")
            if recognised is not None and recognised(probe):
                why.append("a line the decisions grammar recognises")
            if strict and LIST_LINE_RX.match(probe):
                why.append("list line")
            if strict and FENCE_LINE_RX.match(probe):
                why.append("fence line")   # a fence inside a blockquote or callout still renders, e.g. `> ~~~dataviewjs`
        fence.feed(raw)
    if fence.open:
        why.append("unbalanced fence")
    return sorted(set(why))


def load_model_pack(text: str, recognised: Callable[[str], bool] | None = None) -> dict[str, str]:
    """The model's JSON object → the usable fragments. Invalid JSON or any refused fragment is exit 8 (the whole pack).

    A missing key is allowed: that slot keeps its deterministic text. ``recognised`` defaults to GRAMMAR_HOOK (phase 6c).
    """
    if recognised is None:
        recognised = GRAMMAR_HOOK
    if recognised is None:
        from portfolio_decisions import looks_like_decision   # a fragment that reads as a decision is refused; the import is lazy to avoid a cycle
        recognised = looks_like_decision
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as e:
        raise PortfolioError(8, f"model pack is not valid JSON: {e}")
    if not isinstance(raw, dict):
        raise PortfolioError(8, "model pack is not a JSON object")
    out: dict[str, str] = {}
    for name in SLOT_NAMES:
        if name not in raw:
            continue
        frag = raw[name]
        if not isinstance(frag, str):
            raise PortfolioError(8, f"model pack: {name} is not a string")
        why = find_refusal_reasons(frag, recognised)
        if why:
            raise PortfolioError(8, f"model pack refused: {name}: {', '.join(why)}")
        out[name] = frag.strip("\n")
    unknown = set(raw) - set(SLOT_NAMES)
    if unknown:
        raise PortfolioError(8, f"model pack has unknown keys: {', '.join(sorted(unknown))}")
    return out


def numbered_headings(text: str) -> list[int]:
    """The ``## n.`` headings of a report in order, outside fences.

    ATX only: a setext form cannot carry the number, because ``n. Title`` is a list item in CommonMark and the line under it a
    thematic break, so counting it would let a user's numbered line break the heading check.
    """
    out: list[int] = []
    fence = FenceTracker()
    for ln in text.split("\n"):
        ln = ln.rstrip("\r")
        if fence.feed(ln):
            continue
        m = re.match(r"^## (\d+)\.\s", ln)
        if m:
            out.append(int(m.group(1)))
    return out


def check_headings(text: str) -> None:
    got = numbered_headings(text)
    if got != list(SECTION_ORDER):
        raise PortfolioError(8, f"heading check failed: expected sections {list(SECTION_ORDER)}, found {got}; nothing written")


def fill_slots(text: str, model: dict[str, str]) -> str:
    """Replace each ``<!-- slot: name -->`` … ``<!-- /slot: name -->`` block with the model's fragment; then check the headings.

    A slot the pack lacks keeps its deterministic text and its slot lines.
    """
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    seen: dict[str, int] = {}
    while i < len(lines):
        m = SLOT_OPEN_RX.match(lines[i].rstrip("\r"))
        if not m:
            out.append(lines[i])
            i += 1
            continue
        name = m.group(1)
        seen[name] = seen.get(name, 0) + 1
        j = next((k for k in range(i + 1, len(lines)) if (mc := SLOT_CLOSE_RX.match(lines[k].rstrip("\r"))) and mc.group(1) == name), None)
        if j is None:
            raise PortfolioError(8, f"slot {name} has no closing line; nothing written")
        if name in model:
            out += model[name].split("\n")
        else:
            out += lines[i:j + 1]
        i = j + 1
    for name in model:
        if seen.get(name, 0) != 1:
            raise PortfolioError(8, f"slot {name}: expected exactly one slot block, found {seen.get(name, 0)}; nothing written")
    result = "\n".join(out)
    check_headings(result)
    return result


def set_frontmatter_flag(text: str, key: str, value: str) -> str:
    return re.sub(rf"^{re.escape(key)}: .*$", f"{key}: {value}", text, count=1, flags=re.M)


# ---------------------------------------------------------------- ledger ----
LEDGER_NAME = ".decisions-ledger.json"


def ledger_path(cfg: Config) -> Path:
    return cfg.vault / cfg.weekly.weekly_dir / LEDGER_NAME


def load_ledger(cfg: Config) -> tuple[dict, str | None]:
    """The ledger and the exact text it was read from (None when absent). A ledger that fails to parse is exit 4."""
    path = ledger_path(cfg)
    if not path.is_file():
        return {"version": 1, "keys": {}, "proposals": {}, "batches": {}}, None
    before = read_exact(path)
    try:
        data = json.loads(before)
    except json.JSONDecodeError as e:
        raise PortfolioError(4, f"{path.name} is not valid JSON ({e}); fix it by hand, nothing is applied until then")
    if not isinstance(data, dict):
        raise PortfolioError(4, f"{path.name} is not a JSON object")
    for key in ("keys", "proposals", "batches"):
        data.setdefault(key, {})
    for key in ("keys", "proposals", "batches", "replies"):   # replies is optional (6c), so an older ledger keeps its bytes
        if key in data and (not isinstance(data[key], dict) or not all(isinstance(v, dict) for v in data[key].values())):
            raise PortfolioError(4, f"{path.name}: {key} must be an object of objects; fix it by hand")
    for wk, entry in data["proposals"].items():
        if not isinstance(entry, dict) or not all(re.fullmatch(r"[1-9][0-9]*", k) and isinstance(v, dict) and isinstance(v.get("line"), str)
                                                 and isinstance(v.get("hash"), str) and isinstance(v.get("kind", "?"), str) for k, v in entry.items()):
            raise PortfolioError(4, f"{path.name}: proposals[{wk!r}] must map numbers to objects with line and hash; fix it by hand")
        for k, v in entry.items():
            if not is_safe_proposal_line(v["line"]) or v["hash"] != proposal_hash(v["line"]) or not is_safe_proposal_line(v.get("kind", "?")):
                raise PortfolioError(4, f"{path.name}: proposals[{wk!r}][{k}] is not a safe line with its own hash; fix it by hand")
    data.setdefault("version", 1)
    return data, before


def load_recorded_proposals(ledger: dict, week: Week) -> list[Proposal] | None:
    """The proposals the ledger recorded for the week, numbered as mailed; None when the week was never written."""
    recorded = ledger["proposals"].get(week.iso)
    if recorded is None:
        return None
    return [Proposal(int(k), str(v.get("kind", "?")), v["line"], v["hash"]) for k, v in sorted(recorded.items(), key=lambda kv: int(kv[0]))]


def dump_ledger(ledger: dict) -> str:
    return json.dumps(ledger, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


# ------------------------------------------------------------- the command ----
def resolve_weekly_file(cfg: Config, week: Week) -> Path:
    return cfg.vault / cfg.weekly.weekly_dir / f"{week.file_stem}.md"


def extract_decisions_block(text: str) -> list[str] | None:
    """The §10 body of an existing report (everything after its heading line), for ``--force``."""
    lines = text.split("\n")
    idx = next((i for i, ln in enumerate(lines) if ln.rstrip("\r") == f"## 10. {SECTION_TITLES[10]}"), None)
    if idx is None:
        return None
    body = lines[idx + 1:]
    if body and body[0] == "":
        body = body[1:]
    return body


def find_marker(text: str) -> str | None:
    found = [ln for ln in text.split("\n") if MARKER_RX.match(ln.rstrip("\r"))]
    return found[-1].rstrip("\r") if found else None


def build_headline_text(data: WeeklyData, model: dict | None) -> str:
    parts = [model["headline"] if model and "headline" in model else deterministic_headline(data), ""]
    if data.proposals:
        parts += ["Proposed:"] + [f"{p.n}. {p.line}" for p in data.proposals] + [""]
    if data.waiting:
        parts += ["Waiting on you:"] + [f"- {w['page']}: {w['text']}" for w in data.waiting] + [""]
    return "\n".join(parts)


def run_weekly(cfg: Config, args, today: str, git_dir: Path | None, out) -> int:
    """``portfolio.py weekly``; returns the exit code. ``args`` carries the §5.1 flags."""
    now = parse_now(args.now) if args.now else dt.datetime.now()
    if args.week:
        week = parse_week(args.week)
        if week.due > now and (args.apply or not args.from_pack):
            raise PortfolioError(2, f"{week.iso} is not due until {week.due:%Y-%m-%d %H:%M}")
    else:
        week = report_week(now)
    target = resolve_weekly_file(cfg, week)
    model: dict[str, str] | None = None
    if args.model_pack:
        if not args.fill_slots and not args.from_pack:
            raise PortfolioError(2, "--model-pack needs --from-pack (the narrative and the tables must come from one frozen pack) or --fill-slots")
        model = load_model_pack(read_exact(Path(args.model_pack)))
    if args.fill_slots:
        return fill_slots_in_place(cfg, target, model, args.apply, git_dir, out, args.json)
    existing = read_exact(target) if target.is_file() else None
    if existing is not None and args.apply and not args.force:
        raise PortfolioError(3, f"up to date: {target.name} exists; --force re-renders it")
    if args.headline_out and args.force:
        raise PortfolioError(2, "--headline-out with --force: the headline was mailed when the report was first written")
    block: list[str] | None = None
    marker_in_block: str | None = None
    if existing is not None and args.force:
        block = extract_decisions_block(existing)
        marker_in_block = find_marker("\n".join(block)) if block is not None else None
        marker_match = MARKER_RX.match(marker_in_block) if marker_in_block is not None else None
        if block is None or marker_match is None or marker_match.group(1) != week.iso:
            raise PortfolioError(8, f"{target.name} has no '## 10. {SECTION_TITLES[10]}' block with this week's marker; --force would lose the user's lines, nothing written")
    queue_pack = load_queue_pack(Path(args.queue_pack)) if args.queue_pack else None
    if args.apply and not args.from_pack and not args.force:   # step 1 of the run: pending decisions land before the data is collected; --force never applies
        from portfolio_decisions import apply_pending
        applied_now = apply_pending(cfg, today, now, git_dir, True, sys.stderr)   # its routes wait for the decisions agent's next hourly run
        if applied_now.done or applied_now.unknown:
            print(f"decisions before the report: {len(applied_now.done)} applied, {len(applied_now.unknown)} not understood", file=sys.stderr)
        for note in applied_now.hygiene:
            print(f"decisions: {note}", file=sys.stderr)
        if applied_now.rolled_back:   # the vault moved under a decision: rendering now would show it undone and propose it again
            raise PortfolioError(7, f"{len(applied_now.rolled_back)} decision set(s) rolled back because a file changed; nothing rendered, re-run")
    daily = ensure_daily_note(cfg, today) if args.apply else None
    if args.from_pack:
        data = WeeklyData.from_json(read_exact(Path(args.from_pack)))
        if data.week != week.iso:
            raise PortfolioError(2, f"pack is for {data.week}, not {week.iso}")
        check_batch_paths(cfg, data)
        rebuilt = build_proposals(cfg, week, data)   # the proposals are a function of the pack's typed data: a pack whose lines say otherwise was edited
        if [(p.n, p.kind, p.line) for p in rebuilt] != [(p.n, p.kind, p.line) for p in data.proposals]:
            raise PortfolioError(2, "pack proposals do not match the pack's data; render the pack again")
        data.proposals = rebuilt
    else:
        data = collect(cfg, week, queue_pack, today, git_dir)
    ledger, ledger_before = load_ledger(cfg)
    recorded = load_recorded_proposals(ledger, week)
    if block is not None:   # --force: §10 and the proposal numbers stay what the ledger recorded when the report was first written
        if recorded is None and any(CHECKBOX_RX.match(ln) for ln in block):
            raise PortfolioError(8, f"{target.name} lists proposals but the ledger has none for {week.iso}; a reply could not be verified, nothing written")
        data.proposals = recorded or []
    elif recorded is not None:   # the file is gone but the mail went out: the numbers it carried stay valid
        data.proposals = recorded
    marker = marker_in_block or new_marker(week)
    applied, unknown = read_decision_counters(existing) if existing else (0, 0)
    # the store row rides in the report's change set; a malformed store is a hygiene line in this render, never an abort
    store_change = plan_store_change(cfg, week.iso, data.signals, data.hygiene)
    text = render_report(cfg, data, model, block, marker, applied, unknown)
    if not args.apply:
        if args.pack_out:
            Path(args.pack_out).write_text(data.to_json(), encoding="utf-8")
        if args.headline_out:
            Path(args.headline_out).write_text(build_headline_text(data, model), encoding="utf-8")
        if args.json:
            print(json.dumps(build_summary(data, target, cfg, model, [])), file=out)
        else:
            out.write(text)
        return 0
    assert daily is not None
    register_change, register_notes = None, []
    try:
        register_change, register_notes = plan_register(cfg, today, apply=True, force=False)
    except PortfolioError as e:
        register_notes.append(f"register not regenerated: {e}")
    if recorded is None:   # first write of the week: record what was proposed, so a reply can be verified against it
        ledger["proposals"][week.iso] = {str(p.n): {"hash": p.hash, "line": p.line, "kind": p.kind} for p in data.proposals}
        ledger["batches"][week.iso] = dict(sorted(data.batch_tasks.items()))
    daily_line = f"- weekly | {format_link(week.file_stem)} | moved {len(find_moved_pages(data))} | decisions 0 applied, 0 not understood | hygiene {data.lint_total}"
    already_logged = any(ln.rstrip("\r").startswith(f"- weekly | {format_link(week.file_stem)} |") for ln in daily.text.split("\n"))
    if not already_logged:
        insert_daily_line(daily.text, cfg.daily_notes_heading, daily_line)   # a daily note without the heading refuses here (4), before the mirror is tagged
    daily_change = Change(daily.path, daily.before, daily.text)
    changes = [Change(target, existing, text), daily_change]
    if register_change is not None:
        changes.append(register_change)
    changes.append(Change(ledger_path(cfg), ledger_before, dump_ledger(ledger)))
    if store_change is not None:   # before the report: the row lands exactly when the report does, in one write_changes
        changes.insert(0, store_change)
    for note_ in register_notes:
        print(f"register: {note_}", file=sys.stderr)
    tag = None
    if git_dir is None:
        if not already_logged:
            daily_change.after = insert_daily_line(daily.text, cfg.daily_notes_heading, daily_line)
        write_changes(changes)
    else:
        with MirrorLock(git_dir):
            verify_unchanged(changes)
            tag = tag_mirror(cfg, "weekly", [c.path for c in changes])
            print(f"restore point: tag {tag} on the mirror", file=sys.stderr)
            if not already_logged:   # the line names the restore point, so it is built after the tag, as run_plan does
                daily_change.after = insert_daily_line(daily.text, cfg.daily_notes_heading, f"{daily_line} | tag {tag}")
            write_changes(changes)
    if args.pack_out:   # the mail body and the pack exist only for a report that was written
        Path(args.pack_out).write_text(data.to_json(), encoding="utf-8")
    if args.headline_out:
        Path(args.headline_out).write_text(build_headline_text(data, model), encoding="utf-8")
    if args.json:
        print(json.dumps(build_summary(data, target, cfg, model, register_notes, tag)), file=out)
    else:
        print(f"wrote {target.relative_to(cfg.vault)}", file=sys.stderr)
    return 0


def check_batch_paths(cfg: Config, data: WeeklyData) -> None:
    """A frozen batch names task files 6c will drop: each must be a task note under the tasks dir, nothing a pack could point elsewhere."""
    tasks_dir = (cfg.vault / cfg.triage.tasks_dir).resolve()
    for project, paths in data.batch_tasks.items():
        for rel in paths:
            if "\x00" in rel:
                raise PortfolioError(2, f"pack batch for {project}: path contains NUL")
            p = Path(rel)
            if p.is_absolute() or ".." in p.parts or not (cfg.vault / p).resolve().is_relative_to(tasks_dir):
                raise PortfolioError(2, f"pack batch for {project}: {rel} is not under {cfg.triage.tasks_dir}")
            try:
                if Page.read(cfg.vault / p).get("type") != "task":
                    raise PortfolioError(2, f"pack batch for {project}: {rel} is not a task note")
            except (OSError, NoFrontmatter) as e:
                raise PortfolioError(2, f"pack batch for {project}: {rel} is not a readable task note ({e})")


def read_decision_counters(text: str) -> tuple[int, int]:
    """``decisions_applied`` and ``decisions_unknown`` from an existing report's frontmatter; a re-render keeps them."""
    fm = text.split("\n---\n", 1)[0]
    vals = []
    for key in ("decisions_applied", "decisions_unknown"):
        m = re.search(rf"^{key}:\s*(\d+)\s*$", fm, re.M)
        vals.append(int(m.group(1)) if m else 0)
    return vals[0], vals[1]


def validate_queue_pack(pack: object) -> dict:
    if not isinstance(pack, dict):
        raise PortfolioError(2, "queue pack is not a JSON object")
    # a pack written before the M3.5 queue (2026-12-02) names the state `needs_mac`; it is read as `needs_login`, and the old key never kept
    legacy = pack.pop("needs_mac", None)
    if legacy is not None and "needs_login" not in pack:
        pack["needs_login"] = legacy
    if isinstance(pack.get("metrics"), dict):
        legacy_metric = pack["metrics"].pop("needs_mac", None)
        if legacy_metric is not None and "needs_login" not in pack["metrics"]:
            pack["metrics"]["needs_login"] = legacy_metric
    for key in ("held", "needs_login"):
        if not isinstance(pack.get(key, []), list) or not all(isinstance(x, dict) for x in pack.get(key, [])):
            raise PortfolioError(2, f"queue pack: {key} must be a list of objects")
    routed = pack.get("routed", [])   # M4 7b': captures routed in the last 7 days, {id, subject, scope, note}; absent in older packs, note optional
    if not isinstance(routed, list) or not all(isinstance(x, dict) and is_routed_id(x.get("id")) and isinstance(x.get("subject", ""), str)
                                               and all(isinstance(x.get(k), (str, type(None))) for k in ("scope", "note")) for x in routed):
        raise PortfolioError(2, "queue pack: routed must be a list of objects with an id (string or integer) and string subject, scope and note")
    for key in ("sender_holds", "replies"):
        if key in pack and (not isinstance(pack[key], int) or isinstance(pack[key], bool)):
            raise PortfolioError(2, f"queue pack: {key} must be an integer")
    if "metrics" in pack and not isinstance(pack["metrics"], dict):
        raise PortfolioError(2, "queue pack: metrics must be an object")
    return pack


def load_queue_pack(path: Path) -> dict:
    try:
        pack = json.loads(read_exact(path))
    except (OSError, PortfolioError, json.JSONDecodeError) as e:
        raise PortfolioError(2, f"queue pack unreadable: {e}")
    return validate_queue_pack(pack)


def build_summary(data: WeeklyData, target: Path, cfg: Config, model: dict | None, register_notes: list[str], tag: str | None = None) -> dict:
    return {"week": data.week, "path": str(target.relative_to(cfg.vault)), "narrated": bool(model), "proposals": [asdict(p) for p in data.proposals],
            "hygiene": data.hygiene, "lint_total": data.lint_total, "register_notes": register_notes, "tag": tag,
            "stale_tasks": [{"path": t.path, "last_change": t.last_change, "age_source": t.age_source} for t in data.stale_tasks],
            "batch_tasks": data.batch_tasks, "moved": sorted(find_moved_pages(data)), "truncated": data.truncated}


def fill_slots_in_place(cfg: Config, target: Path, model: dict[str, str] | None, apply: bool, git_dir: Path | None, out, as_json: bool = False) -> int:
    """Replace the slot blocks of the existing report with the model's fragments; under the mirror lock and a tag, like every write."""
    if not target.is_file():
        raise PortfolioError(2, f"{target.name} does not exist; render it first")
    if not model or not any(k in SLOT_NAMES for k in model):
        raise PortfolioError(2, "--fill-slots needs --model-pack with at least one slot fragment")
    before = read_exact(target)
    if "narrated: true" in before.split("\n---\n", 1)[0] or not any(SLOT_OPEN_RX.match(ln) for ln in before.split("\n")):
        raise PortfolioError(3, f"up to date: {target.name} is already narrated")
    after = set_frontmatter_flag(fill_slots(before, model), "narrated", "true")
    changes = [Change(target, before, after)]
    tag = None
    if apply:
        if git_dir is None:
            write_changes(changes)
        else:
            with MirrorLock(git_dir):
                verify_unchanged(changes)
                tag = tag_mirror(cfg, "weekly-fill", [target])
                print(f"restore point: tag {tag} on the mirror", file=sys.stderr)
                write_changes(changes)
        print(f"filled slots in {target.relative_to(cfg.vault)}", file=sys.stderr)
    if as_json:
        print(json.dumps({"path": str(target.relative_to(cfg.vault)), "narrated": True, "applied": apply, "tag": tag,
                          "slots": sorted(k for k in model if k in SLOT_NAMES)}), file=out)
    elif not apply:
        out.write(after)
    return 0

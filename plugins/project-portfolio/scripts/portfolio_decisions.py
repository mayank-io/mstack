"""Weekly decisions (plan §4.3, §5.1): the grammar, the scan of quiet weekly files and replies, the ledger-keyed application,
and ``portfolio.py decisions``.

A decision is one ``- `` line the user typed after the marker of a weekly report, a ticked proposal checkbox between the
``Proposed`` paragraph and the marker, or a line of a reply to the weekly mail. Every decision carries an idempotency key
(``sha256(week, normalised line, nth occurrence of that line after the marker)`` for a typed line, ``sha256(week, "proposal",
n, hash)`` for a ticked box or an ``ok n``, ``sha256(reply id, line index)`` for a reply line; marking or inserting other lines
cannot change a key); the ledger
``.decisions-ledger.json`` records ``keys[key] = {applied_on, result, line, week, source}`` and is written last in every
change set, so a run killed between two writes re-applies nothing: the page edits are idempotent (a status already so is
exit 3, a plan line already listed is exit 3, a kept row once a day) and a marked line is never read again. A line that
stands for several decisions (``ok 1,3``) is marked once, after its last one, so the sub-keys in the ledger carry a re-run.
A crash between the page write and the daily-note write of one set leaves the page's history row as the record and no daily
line; the re-run marks the line ``already so``.

Nothing here reads the vault for anything but names: a line's text is the user's, and its outcome is appended to that very
line as `` · applied YYYY-MM-DD`` (for an applied ``lesson … promote to``, followed by `` · ready: lesson [[X]] apply <rule8>; lands
as: …``), `` · not understood: why``, `` · duplicate``, `` · already so`` or `` · not applied: status``. A set whose write finds a
file changed since its plan (exit 7) is rolled back in memory and its line left unmarked and unledgered; the other sets
land, and the run exits 7 so the caller keeps its replies and runs again.
"""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TextIO

import unicodedata

import triage
from portfolio_core import (
    CONTROL_RX, NOTE_TYPES, Change, Config, FenceTracker, MirrorLock, NoteIndex, Page, PortfolioError, _is_invisible, ensure_daily_note,
    ensure_projects_readable, escape_cell, escape_untrusted, find_note, find_page, insert_daily_line, norm_name, note_dirs_for, parse_date, parse_link_target, read_exact,
    tag_mirror, verify_unchanged,
    write_changes,
)
from portfolio_lessons import VAULT_AGENTS, plan_promotion, promotion_diffs, promotion_record, rule8
from portfolio_structure import SUPPRESS_REVIVE, SUPPRESS_STRUCTURE
from portfolio_transitions import PROMOTE_TARGETS, REVIVE_STATUSES, Plan, WorkingSet, plan_next_step, transition, transition_note
from portfolio_weekly import (
    MARKER_RX, OUTCOME_MARKER_RX, OUTCOME_WORD_RX, SECTION_TITLES, SUPPRESSED_FILE, LessonInfo, Proposal, clean_link_target, dump_ledger,
    escape_text_keeping_links, format_link, lands_where, ledger_path, lesson_from_page, load_ledger, load_recorded_proposals, read_suppressed,
    parse_now, parse_week, proposal_hash,
)

VERBS = ("status", "milestone", "archive", "idea", "task", "tasks", "lesson", "plan", "move", "route", "candidate", "ok")
NOTE_VERBS = {"idea": "idea", "task": "task", "lesson": "lesson"}
BULLET_RX = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+")
TICKED_RX = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+\[([ xX])\]\s*(\d+)\s*·\s*(.*?)\s*$")
PROPOSAL_SHAPE_RX = re.compile(r"^(\w+) \[\[([^\]]+)\]\]\s*(.*)$")
WIKI_RX = re.compile(r"^\[\[([^\]|#]+)(?:\|[^\]]*)?\]\]\s*(.*)$")
STATUS_TAIL_RX = re.compile(r"^(?P<st>[a-z][a-z-]*)(?:\s+until\s+(?P<until>[^:]+?))?\s*(?::\s*(?P<reason>.*))?$", re.I)
PROPOSED_LINE = "Proposed (tick a box"
DEFAULT_REASON = "weekly decision"
DEFAULT_BY = "user via weekly"
SUPPRESS_DAYS = 90
NEWEST_FILES = 8
COMMON_WORD_VERBS = ("plan", "task", "idea", "status", "move")
ECHO_LIMIT = 200
STATUS_WORDS = ("active", "paused", "icebox", "completed")
RULE8_RX = re.compile(r"^[0-9a-fA-F]{8}$")
ACTION_WORDS = ("keep", "drop", "done", "todo", "park", "promote")   # a model's prose may start with these; alone they are not a decision
RESULT_APPLIED, RESULT_UNKNOWN, RESULT_DUPLICATE, RESULT_ALREADY, RESULT_NOT_APPLIED, RESULT_ROUTED = (
    "applied", "not understood", "duplicate", "already so", "not applied", "routed")
SETTLED = (RESULT_APPLIED, RESULT_ALREADY, RESULT_DUPLICATE)   # outcomes that count as done when a line's decisions are combined
FINAL = SETTLED + (RESULT_NOT_APPLIED,)   # ledger results never retried; only ``not understood`` (and ``routed``) are read again


# ------------------------------------------------------------------ results ----
@dataclass
class Source:
    kind: str              # "file" or "reply"
    name: str              # the weekly file stem, or the reply id
    week: str | None       # the ISO week the line resolves proposals against; None for a reply to an unknown mail
    path: Path | None      # the weekly file (None for a reply)
    line_no: int           # 0-based line index in the file or the reply body


@dataclass
class Decision:
    kind: str              # status | milestone | archive | note | plan | move | route | suppress | batch
    page: str              # the resolved page or note basename ("" for route)
    args: dict
    line: str              # the normalised line as typed (or the proposal line a tick or `ok n` stands for)
    key: str
    source: Source
    ordinal: int


@dataclass
class UnparsedLine:
    line: str
    message: str
    key: str
    source: Source
    ordinal: int


@dataclass
class SkippedLine:
    line: str
    reason: str            # unticked | empty | marked | duplicate | ledger | hygiene
    key: str
    source: Source
    ordinal: int
    note: str = ""         # a hygiene note when the skip is worth listing


Result = Decision | UnparsedLine | SkippedLine


@dataclass
class Context:
    cfg: Config
    week: str | None
    proposals: dict[int, Proposal]
    index: NoteIndex
    source: Source
    pages: dict[str, list[str]] | None = None   # norm_name(stem, stem without prefix, alias) -> basenames; built on first use


def build_page_index(cfg: Config) -> dict[str, list[str]]:
    """Project and program pages by case-folded stem, prefix-less stem and alias, the way find_note keys notes."""
    out: dict[str, list[str]] = {}
    ensure_projects_readable(cfg)
    for p in sorted(cfg.projects.rglob("*.md")):
        try:
            page = Page.read(p)
            if page.get("type") not in ("project", "program"):
                continue
            keys = {norm_name(p.stem)}
            for prefix in (cfg.project_prefix, cfg.program_prefix):
                if p.stem.startswith(prefix):
                    keys.add(norm_name(p.stem[len(prefix):]))
            keys |= {norm_name(a) for a in page.get_list("aliases")}
        except (PortfolioError, OSError):
            continue
        for k in keys:
            if k and p.stem not in out.setdefault(k, []):
                out[k].append(p.stem)
    return out


@dataclass
class DecisionReport:
    done: list[dict] = field(default_factory=list)
    unknown: list[dict] = field(default_factory=list)
    not_applied: list[dict] = field(default_factory=list)   # understood, refused by the target (code 10); final for the week
    rolled_back: list[dict] = field(default_factory=list)   # sets whose write found a file changed (7): unmarked, unledgered, read again
    skipped: list[dict] = field(default_factory=list)
    routes: list[dict] = field(default_factory=list)
    touched: list[str] = field(default_factory=list)
    reply_ids: list[str] = field(default_factory=list)
    hygiene: list[str] = field(default_factory=list)
    tag: str | None = None

    def to_json(self) -> dict:
        d = asdict(self)
        d["applied"], d["not_understood"], d["not_applied_count"] = len(self.done), len(self.unknown), len(self.not_applied)
        return d


# ------------------------------------------------------------------ grammar ----
def normalise_line(line: str) -> str:
    """NFC, smart quotes and dashes to ASCII, invisible characters (zero-width, bidi, BOM) removed, whitespace collapsed, bullet removed."""
    s = unicodedata.normalize("NFC", line.replace("\r", ""))
    s = CONTROL_RX.sub(" ", s)
    s = "".join(ch for ch in s if not _is_invisible(ch))
    s = s.replace("‘", "'").replace("’", "'").replace("“", '"').replace("”", '"').replace("–", "-").replace("—", "-")
    s = BULLET_RX.sub("", s, count=1)
    return re.sub(r"\s+", " ", s).strip()


def clip_echo(text: str, limit: int = ECHO_LIMIT) -> str:
    """A line or message echoed back to the user is cut, so a pasted page cannot fill a marker, the ledger or the next report."""
    return text if len(text) <= limit else text[:limit - 1] + "…"


def make_key(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def looks_like_decision(line: str) -> bool:
    """The cheap recogniser the model-pack refusal uses: does the line start like a decision? No vault lookups.

    A verb that is also an everyday word (``plan``, ``status`` ...) counts only with a wikilink or three or more words after it,
    so a model's narration is not refused for starting with one."""
    if TICKED_RX.match(line):
        return True
    s = normalise_line(line).lower()
    if not s:
        return False
    words = s.split(" ")
    if words[0] in VERBS:
        if words[0] not in COMMON_WORD_VERBS or "[[" in s:
            return True
        if words[0] in ("plan",):
            return ":" in s
        if words[0] == "move":
            return " to " in s
        if words[0] == "status":
            return any(w.rstrip(":") in STATUS_WORDS for w in words[1:])
        return any(w.rstrip(":") in ACTION_WORDS for w in words[1:])
    second = words[1].rstrip(":") if len(words) > 1 else ""
    return is_number(words[0]) and (second in VERBS or second in ACTION_WORDS or second in STATUS_WORDS or second == "apply")   # ``5 apply <code>`` retargets a lesson


def is_number(word: str) -> bool:
    """ASCII digits only: ``"²".isdigit()`` is True and ``int("²")`` raises."""
    return word.isascii() and word.isdigit()


def split_reason(tail: str) -> tuple[str, str]:
    """``head: reason`` → (head, reason); no colon → (tail, "")."""
    head, sep, reason = tail.partition(":")
    return head.strip(), reason.strip() if sep else ""


class Resolver:
    """Resolve a name as ``[[X]]`` or as the longest prefix of the text that names a page or note."""

    def __init__(self, ctx: Context):
        self.ctx = ctx

    def take(self, text: str, kind: str, stop_words: tuple[str, ...] = (), arg_stops: tuple[str, ...] = ()) -> tuple[str, str] | UnparsedLine:
        """(page basename, remainder) from ``text``; ``kind`` is 'page' (project or program) or a note type tuple key.

        A bare name never ends in a stop word when the stop word ends the line, and never ends in an ``arg_stops`` word followed
        by an 8-hex code (``apply 71015efb``: a note named "X apply" cannot win over the note X with its action); "When to apply"
        followed by anything else stays a name."""
        m = WIKI_RX.match(text)
        if m:
            name, rest = m.group(1).strip(), m.group(2)
            resolved = self.resolve(name, kind)
            if isinstance(resolved, str):
                return resolved, rest
            return resolved
        words = text.split(" ")
        for n in range(len(words), 0, -1):
            raw = " ".join(words[:n])
            had_colon = raw.endswith(":")
            name = (raw[:-1] if had_colon else raw).strip("\"'")   # a quoted name, smart quotes already straightened
            last = words[n - 1].lower()
            takes_code = n > 1 and n < len(words) and last.rstrip(":") in arg_stops and bool(RULE8_RX.match(words[n].rstrip(":")))
            if not name or (last in stop_words and n == len(words)) or takes_code:
                continue
            resolved = self.resolve(name, kind)
            if isinstance(resolved, str):
                return resolved, (":" if had_colon else "") + " ".join(words[n:])
            if resolved.message.startswith("ambiguous"):
                return resolved   # a longer prefix that names two pages is never read as a shorter one plus a tail
        return self.unknown(f"page not found: {text}")

    def resolve(self, name: str, kind: str) -> str | UnparsedLine:
        cfg = self.ctx.cfg
        if kind == "page":
            if self.ctx.pages is None:
                self.ctx.pages = build_page_index(cfg)
            hits = self.ctx.pages.get(norm_name(name), [])
            if not hits:
                return self.unknown(f"page not found: no project or program page named {name!r}")
            if len(hits) > 1:
                return self.unknown("ambiguous: " + ", ".join(sorted(hits)))
            return hits[0]
        try:
            types = (kind,) if kind in NOTE_TYPES else NOTE_TYPES
            return find_note(cfg, name, types, index=self.ctx.index).basename
        except PortfolioError as e:
            msg = str(e)
            if "ambiguous" in msg:
                return self.unknown("ambiguous: " + msg.split("ambiguous:", 1)[-1].strip())
            return self.unknown(("page not found: " if msg.startswith("no ") else "") + msg)

    def unknown(self, message: str) -> UnparsedLine:
        return UnparsedLine("", message, "", self.ctx.source, 0)


def parse_decision(line: str, ctx: Context, key: str = "", ordinal: int = 0) -> Result | list[Result]:
    """One typed line → a Decision, an UnparsedLine with the reason, or a SkippedLine. ``ok 1,3`` expands to a list, one per proposal."""
    src = ctx.source

    def unknown(msg: str) -> UnparsedLine:
        return UnparsedLine(clip_echo(norm), msg, key, src, ordinal)

    def decision(kind: str, page: str, **args) -> Decision:
        return Decision(kind, page, args, norm, key, src, ordinal)

    if OUTCOME_MARKER_RX.search(line):
        return SkippedLine(normalise_line(line), "marked", key, src, ordinal)
    norm = normalise_line(line)
    if not norm or norm == "-":
        return SkippedLine(norm, "empty", key, src, ordinal)
    words = norm.split(" ")
    verb = words[0].lower()
    rest = " ".join(words[1:])
    if verb == "ok":
        return expand_ok(rest, ctx, key, ordinal, norm)
    if is_number(verb):
        return retarget_proposal(int(verb), rest, ctx, key, ordinal, norm)
    if verb not in VERBS:
        return unknown("line shape not recognised")
    res = Resolver(ctx)
    if verb == "route":
        m = re.match(r"^([0-9]+)\s+to\s+(.+)$", rest, re.I | re.A)
        if not m or int(m.group(1)) <= 0:
            return unknown("route needs: route <item> to <scope>")
        scope = m.group(2).strip()
        corr = triage.parse_correction(scope, ctx.cfg.triage.type_aliases)
        if corr.mode != "scope":
            return unknown(f"not a scope: {scope}")
        return decision("route", "", item=int(m.group(1)), scope=corr.value)
    if verb == "candidate":
        taken = take_candidate_target(res, rest)
        if isinstance(taken, UnparsedLine):
            return rebind_unknown(taken, norm, key, ordinal)
        target, page, tail = taken
        if tail.strip().lower() == "yes":
            return unknown("a split is done by hand with set-program; say no to suppress")
        if tail.strip().lower() != "no":
            return unknown("candidate takes only: candidate [[X]] no")
        return decision("suppress", page, target=target)
    if verb == "move":
        m = WIKI_RX.match(rest)
        if m:   # the note is a wikilink: its name may itself contain " to "
            head, sep, target = f"[[{m.group(1)}]]", "to", re.sub(r"^to\s+", "", m.group(2).strip(), flags=re.I) if re.match(r"^to\s", m.group(2).strip(), re.I) else ""
        elif re.search(r" to \[\[", rest, re.I):
            head, sep, t = re.split(r" to \[\[", rest, maxsplit=1, flags=re.I)[0], "to", re.split(r" to \[\[", rest, maxsplit=1, flags=re.I)[1]   # a bare note name, a wikilink target: the target's name may hold " to "
            target = "[[" + t
        else:
            head, sep, target = "", "", ""
        if m or sep:
            resolved = resolve_move(res, head.strip(), target.strip())
            if isinstance(resolved, UnparsedLine):
                return rebind_unknown(resolved, norm, key, ordinal)
            return decision("move", resolved[0], project=resolved[1])
        splits = [m_.start() for m_ in re.finditer(r" to ", rest, re.I)]   # both names bare: the split where both resolve
        found = [resolve_move(res, rest[:i].strip(), rest[i + 4:].strip()) for i in splits]
        hits = [f for f in found if not isinstance(f, UnparsedLine)]
        if len(hits) == 1:
            return decision("move", hits[0][0], project=hits[0][1])
        if len(hits) > 1:
            return unknown("ambiguous: " + "; ".join(f"{n} to {p}" for n, p in hits))
        if not splits:
            return unknown("move needs: move [[X]] to [[Project - Y]]")
        return rebind_unknown(found[-1], norm, key, ordinal)   # type: ignore[arg-type]
    if verb in ("status", "milestone", "archive", "plan", "tasks"):
        stops = tuple(ctx.cfg.statuses) + ("keep", "drop") if verb in ("status", "tasks") else ()
        taken = res.take(rest, "page", stops)
        if isinstance(taken, UnparsedLine):
            return rebind_unknown(taken, norm, key, ordinal)
        page, tail = taken
        tail = tail.strip()
        if verb == "status":
            m = STATUS_TAIL_RX.match(tail)
            if not m or not tail:
                return unknown("status needs: status [[X]] <status>[ until <date or condition>][: reason]")
            st = m.group("st").lower()
            if st not in ctx.cfg.statuses or st == "archived":
                return unknown(f"not a status: {m.group('st')}")
            until = (m.group("until") or "").strip()
            if st in REVIVE_STATUSES and not until:
                return unknown(f"status {st} needs until <date or condition>")
            if st not in REVIVE_STATUSES and until:
                return unknown(f"until goes with {' or '.join(REVIVE_STATUSES)}, not {st}")
            return decision("status", page, status=st, until=until, reason=(m.group("reason") or "").strip() or DEFAULT_REASON)
        if verb == "milestone":
            head, reason = split_reason(tail)
            if head or not reason:
                return unknown("milestone needs: milestone [[X]]: text")
            return decision("milestone", page, text=reason)
        if verb == "archive":
            head, reason = split_reason(tail)
            if head or not reason:
                return unknown("archive needs a reason: archive [[X]]: reason")
            return decision("archive", page, reason=reason)
        if verb == "plan":
            head, text = split_reason(tail)
            if head or not text:
                return unknown("plan needs: plan [[X]]: text")
            return decision("plan", page, text=text)
        head, reason = split_reason(tail)
        if head.lower() == "keep" and not reason:
            return decision("batch", page, status="keep", reason=DEFAULT_REASON)
        if head.lower() == "drop" and reason:
            return decision("batch", page, status="drop", reason=reason)
        return unknown("tasks needs: tasks [[Project - X]] keep, or tasks [[Project - X]] drop: reason")
    # idea, task, lesson
    ntype = NOTE_VERBS[verb]
    stops = ("keep", "drop", "park", "promote", "done", "todo") + (("apply",) if verb == "lesson" else ())
    taken = res.take(rest, ntype, stops, ("apply",) if verb == "lesson" else ())
    if isinstance(taken, UnparsedLine):
        return rebind_unknown(taken, norm, key, ordinal)
    note, tail = taken
    head, reason = split_reason(tail.strip())
    hw = head.split(" ")
    action = hw[0].lower() if hw and hw[0] else ""
    if verb == "idea":
        if action == "why":
            return unknown("Why and why not are drafted by the weekly for exploring ideas")
        if action == "keep" and len(hw) == 1:
            return decision("note", note, status="exploring", reason=reason or "kept in weekly")
        if action == "park":
            m = re.match(r"^park\s+until\s+(.+)$", head, re.I)
            if not m:
                return unknown("park needs: idea [[X]] park until <date or condition>[: reason]")
            return decision("note", note, status="parked", revive_when=m.group(1).strip(), reason=reason or DEFAULT_REASON)
        if action == "drop":
            if not reason or len(hw) != 1:
                return unknown("drop needs a reason: idea [[X]] drop: reason")
            return decision("note", note, status="dropped", reason=reason)
        if action == "promote":
            m = re.match(r"^\[\[([^\]|#]+)(?:\|[^\]]*)?\]\]\s*(?:milestone\s+(.+))?$", reason, re.I)
            if len(hw) != 1 or not m:
                return unknown("promote needs: idea [[X]] promote: [[Project - Y]][ milestone <text>]")
            dest = res.resolve(m.group(1).strip(), "page")
            if isinstance(dest, UnparsedLine):
                return rebind_unknown(dest, norm, key, ordinal)
            return decision("note", note, status="promoted", project=dest, promoted_to=f"[[{dest}]]", milestone=(m.group(2) or "").strip(),
                            reason="promoted in weekly")
        return unknown("idea takes: keep | park until <text>[: reason] | drop: reason | promote: [[Project - Y]]")
    if verb == "task":
        if action == "drop":
            if not reason or len(hw) != 1:
                return unknown("drop needs a reason: task [[X]] drop: reason")
            return decision("note", note, status="dropped", reason=reason)
        if action in ("done", "todo") and len(hw) == 1:
            return decision("note", note, status=action, reason=reason or DEFAULT_REASON)
        if action == "keep" and len(hw) == 1:
            return decision("note", note, keep=True, reason=reason or "kept in weekly")
        return unknown("task takes: drop: reason | done | todo | keep")
    if action == "promote":
        m = re.match(r"^promote\s+to\s+([a-z-]+)$", head, re.I)
        if not m or m.group(1).lower() not in PROMOTE_TARGETS:
            return unknown(f"lesson promote needs: lesson [[X]] promote to {' | '.join(PROMOTE_TARGETS)}")
        return decision("note", note, status="approved", promote_to=m.group(1).lower(), reason=reason or "approved in weekly")
    if action == "drop":
        if not reason or len(hw) != 1:
            return unknown("drop needs a reason: lesson [[X]] drop: reason")
        return decision("note", note, status="dropped", reason=reason)
    if action == "apply":
        if len(hw) > 1 and hw[1].lower() == "to":
            return unknown("the target was chosen with promote to")
        if len(hw) != 2 or reason or not RULE8_RX.match(hw[1]):
            return unknown("apply needs the 8-character code shown in the report")
        return decision("promote", note, rule8=hw[1].lower())
    return unknown("lesson takes: promote to <target> | apply <code> | drop: reason")


def resolve_move(res: Resolver, note_text: str, target_text: str) -> tuple[str, str] | UnparsedLine:
    """(note basename, page basename) for a move, or why not."""
    if not note_text or not target_text:
        return res.unknown("move needs: move [[X]] to [[Project - Y]]")
    taken = res.take(note_text, "note")
    if isinstance(taken, UnparsedLine):
        return taken
    if taken[1].strip():
        return res.unknown(f"text after the note name: {taken[1].strip()}")
    dest = res.take(target_text, "page")
    if isinstance(dest, UnparsedLine):
        return dest
    if dest[1].strip():
        return res.unknown(f"text after the project name: {dest[1].strip()}")
    return taken[0], dest[0]


def typed_name(rest: str, tail: str) -> str:
    """The name a ``take`` consumed from ``rest``: the wikilink's target, or the words before ``tail``."""
    m = WIKI_RX.match(rest)
    if m:
        return m.group(1).strip()
    return rest[:len(rest) - len(tail.lstrip(":"))].strip().rstrip(":").strip("\"'")


def take_candidate_target(res: Resolver, rest: str) -> tuple[str, str, str] | UnparsedLine:
    """``(kind, name, tail)`` for ``candidate X``: a project or program page (``page``) or a parked idea's note (``idea``).
    When both resolve, the one whose basename is the typed name wins (Obsidian resolves a link by basename), over a
    prefix-stripped stem or an alias; when neither or both are exact, or either is ambiguous, the line is not understood and
    names what it matched."""
    hits = {kind: res.take(rest, kind, ("no", "yes")) for kind in ("page", "idea")}
    for t in hits.values():
        if isinstance(t, UnparsedLine) and t.message.startswith("ambiguous"):
            return t
    found = {k: t for k, t in hits.items() if not isinstance(t, UnparsedLine)}
    if not found:
        return hits["page"]
    if len(found) == 2:
        exact = {k: t for k, t in found.items() if norm_name(typed_name(rest, t[1])) == norm_name(t[0])}
        if len(exact) != 1:
            return res.unknown(f"ambiguous: {found['page'][0]} (page), {found['idea'][0]} (idea)")
        found = exact
    kind, (name, tail) = next(iter(found.items()))
    return kind, name, tail


def rebind_unknown(u: UnparsedLine, norm: str, key: str, ordinal: int) -> UnparsedLine:
    return UnparsedLine(norm, u.message, key, u.source, ordinal)


def expand_ok(rest: str, ctx: Context, key: str, ordinal: int, norm: str) -> list[Result]:
    """``ok 1,3`` / ``ok all`` → the named proposals of the context's week, each parsed as its own line.

    Each proposal's key is ``proposal_key``, the same key a ticked box gets, so ticking box 1 and typing ``ok 1`` is one decision.
    """
    src = ctx.source
    if ctx.week is None:
        return [UnparsedLine(norm, "reply to an unknown mail: numbered lines cannot be resolved", key, src, ordinal)]
    if rest.strip().lower() == "all":
        numbers = sorted(ctx.proposals)
    else:
        parts = [x for x in re.split(r"[,\s]+", rest.strip()) if x]
        if not parts or not all(is_number(x) and int(x) > 0 for x in parts):
            return [UnparsedLine(norm, "ok takes numbers or all", key, src, ordinal)]
        numbers = list(dict.fromkeys(int(x) for x in parts))
    if not numbers:
        return [UnparsedLine(norm, "ok takes numbers or all" if rest.strip().lower() != "all" else f"no proposals in {ctx.week}", key, src, ordinal)]
    out: list[Result] = []
    for n in numbers:
        p = ctx.proposals.get(n)
        if p is None:
            out.append(UnparsedLine(norm, f"no proposal {n} in {ctx.week}", make_key(key, str(n)), src, ordinal))
            continue
        r = parse_decision(p.line, ctx, proposal_key(ctx.week, n, p.hash), ordinal)
        out.extend(r if isinstance(r, list) else [r])
    return out


def proposal_key(week_iso: str, n: int, proposal_hash_value: str) -> str:
    return make_key(week_iso, "proposal", str(n), proposal_hash_value)


def retarget_proposal(n: int, rest: str, ctx: Context, key: str, ordinal: int, norm: str) -> Result | list[Result]:
    """``2 drop: duplicate`` → proposal 2's verb and page with the new tail."""
    if ctx.week is None:
        return UnparsedLine(norm, "reply to an unknown mail: numbered lines cannot be resolved", key, ctx.source, ordinal)
    p = ctx.proposals.get(n)
    if p is None:
        return UnparsedLine(norm, f"no proposal {n} in {ctx.week}", key, ctx.source, ordinal)
    m = PROPOSAL_SHAPE_RX.match(p.line)
    if not m:
        return UnparsedLine(norm, f"proposal {n} has no retargetable shape", key, ctx.source, ordinal)
    return parse_decision(f"{m.group(1)} [[{m.group(2)}]] {rest}".strip(), ctx, key, ordinal)


# ------------------------------------------------------------------- scanning ----
@dataclass
class ScannedFile:
    path: Path
    week: str
    marker_index: int | None
    results: list[Result]
    hygiene: list[str]


def scan_weekly_text(cfg: Config, path: Path, text: str, ledger: dict, index: NoteIndex, pages: dict[str, list[str]] | None = None) -> ScannedFile:
    """The decisions a weekly file holds: ticked proposals between ``Proposed`` and the marker, and ``- `` lines after the marker.

    Lines before the marker, inside fences, already marked, or whose key the ledger holds are not decisions (d24, d25, d28, d29).
    A typed line's key counts the nth occurrence of its text after the marker, marked lines included, so marking one line or
    inserting another never moves a key. ``pages`` is the project-page index, built once per run.
    """
    stem = path.stem
    week_iso = stem.split(" ", 1)[1] if " " in stem else ""
    lines = text.split("\n")
    hygiene: list[str] = []
    marker_index = None
    markers = 0
    fence = FenceTracker()
    for i, ln in enumerate(lines):
        if fence.feed(ln.rstrip("\r")):
            continue   # a marker pasted into a code block is text
        m = MARKER_RX.match(ln.rstrip("\r"))
        if m and m.group(1) == week_iso:
            marker_index = i
            markers += 1
    if marker_index is None:
        hygiene.append(f"{path.name}: unmarked block (no marker for {week_iso}); nothing read")
        return ScannedFile(path, week_iso, None, [], hygiene)
    if markers > 1:
        hygiene.append(f"{path.name}: {markers} markers for {week_iso}; remove the copies, nothing read until then")
        return ScannedFile(path, week_iso, None, [], hygiene)
    try:
        week = parse_week(week_iso)
    except PortfolioError:
        hygiene.append(f"{path.name}: not a weekly file name; nothing read")
        return ScannedFile(path, week_iso, None, [], hygiene)
    recorded = load_recorded_proposals(ledger, week) or []
    proposals = {p.n: p for p in recorded}
    results: list[Result] = []
    occurrences: dict[str, int] = {}
    fence = FenceTracker()
    section_at = None
    heading = f"## 10. {SECTION_TITLES[10]}"
    for i in range(marker_index):
        if fence.feed(lines[i].rstrip("\r")):
            continue
        if lines[i].rstrip("\r") == heading:
            section_at = i
    fence = FenceTracker()
    proposed_at = None
    if section_at is not None:   # the Proposed paragraph counts only inside §10 and outside fences: an excerpt cannot open a tick block
        for i in range(section_at, marker_index):
            if fence.feed(lines[i].rstrip("\r")):
                continue
            if lines[i].startswith(PROPOSED_LINE):
                proposed_at = i
    fence = FenceTracker()   # restarted: the block scan tracks fences on its own
    if pages is None:
        pages = build_page_index(cfg)
    for i, raw in enumerate(lines):
        ln = raw.rstrip("\r")
        if fence.feed(ln):
            continue
        src = Source("file", stem, week_iso, path, i)
        ticked = TICKED_RX.match(ln)
        if proposed_at is not None and proposed_at < i < marker_index:
            if not ticked:
                continue
            state, n = ticked.group(1), int(ticked.group(2))
            if OUTCOME_MARKER_RX.search(ln):
                continue   # already decided
            if state == " ":
                continue   # d18
            p = proposals.get(n)
            if p is None or proposal_hash(ln) != p.hash:
                hygiene.append(f"{path.name} line {i + 1}: ticked proposal {n} does not match the ledger (edited?); ignored")
                continue
            key = proposal_key(week_iso, n, p.hash)
            if is_settled(ledger, key):
                results.append(SkippedLine(p.line, "ledger", key, src, n))
                continue
            r = parse_decision(p.line, Context(cfg, week_iso, proposals, index, src, pages), key, n)
            results.extend(skip_ledgered(r if isinstance(r, list) else [r], ledger))
            continue
        if i <= marker_index:
            continue
        if ticked:
            hygiene.append(f"{path.name} line {i + 1}: a checkbox outside the Proposed block is ignored")
            continue
        if not ln.startswith("- "):
            continue   # indented text under a decision is the user's note, not a decision
        norm, marked = split_marker(ln, week_iso, occurrences, ledger)
        if not norm or norm == "-":
            continue   # d20
        nth = occurrences.get(norm.lower(), 0) + 1
        occurrences[norm.lower()] = nth
        if marked:
            continue   # d24
        key = make_key(week_iso, norm, str(nth))
        if is_settled(ledger, key):
            results.append(SkippedLine(norm, "ledger", key, src, nth))   # d28: marker written from the ledger
            continue
        if nth > 1:
            results.append(SkippedLine(norm, "duplicate", key, src, nth))   # d26: the same text again, whether or not the first is marked
            continue
        r = parse_decision(ln, Context(cfg, week_iso, proposals, index, src, pages), key, nth)
        results.extend(skip_ledgered(r if isinstance(r, list) else [r], ledger))
    return ScannedFile(path, week_iso, marker_index, results, hygiene)


def is_settled(ledger: dict, key: str) -> bool:
    """A key the ledger holds with an outcome that needs no second look. A ``not applied`` entry is final for its week (the
    proposal comes back the next week); a ``not understood`` one is retried when the user fixes the line."""
    entry = ledger["keys"].get(key)
    return isinstance(entry, dict) and entry.get("result") in FINAL


def skip_ledgered(results: list[Result], ledger: dict) -> list[Result]:
    """A sub-result whose key the ledger already settled (an ``ok 1,3`` interrupted after 1) is a ledger skip, not a decision."""
    return [SkippedLine(r.line, "ledger", r.key, r.source, r.ordinal) if is_settled(ledger, r.key) and not isinstance(r, SkippedLine) else r
            for r in results]


def split_marker(ln: str, week_iso: str, occurrences: dict[str, int], ledger: dict) -> tuple[str, bool]:
    """(normalised text, marked?) for a typed line. A marker is the line's suffix; text typed after one (a trailing note) must
    not turn the line into a new decision, so every outcome word in the line is tried: if the text before it keys a ledger
    entry, that is where the line ends."""
    marker = OUTCOME_MARKER_RX.search(ln)
    if marker:
        return normalise_line(ln[:marker.start()]), True
    for m in OUTCOME_WORD_RX.finditer(ln):
        head = normalise_line(ln[:m.start()])
        first = head.split(" ")[0].lower() if head else ""
        if head and (first == "ok" or is_number(first)):
            return head, True   # an ``ok`` or numbered line is keyed by its proposals; an outcome word after it can only be a marker
        if head and make_key(week_iso, head, str(occurrences.get(head.lower(), 0) + 1)) in ledger["keys"]:
            return head, True
    return normalise_line(ln), False


def list_weekly_files(cfg: Config) -> list[Path]:
    d = cfg.vault / cfg.weekly.weekly_dir
    if not d.is_dir():
        return []
    files = sorted((p for p in d.glob("Weekly *.md") if p.is_file()), key=lambda p: p.name, reverse=True)
    return files[:NEWEST_FILES]


def list_quiet_files(cfg: Config, now: dt.datetime) -> tuple[list[Path], list[str]]:
    """The newest eight weekly files whose mtime is at least quiet_minutes old; the others are listed, not read."""
    quiet, notes = [], []
    cutoff = now.timestamp() - cfg.weekly.quiet_minutes * 60
    for p in list_weekly_files(cfg):
        try:
            mtime = p.stat().st_mtime
        except OSError as e:
            notes.append(f"{p.name}: cannot stat: {e}")
            continue
        if mtime <= cutoff:
            quiet.append(p)
        else:
            notes.append(f"{p.name}: edited less than {cfg.weekly.quiet_minutes} minutes ago; read next hour")
    return quiet, notes


def scan_replies(cfg: Config, replies: list[dict], ledger: dict, index: NoteIndex, pages: dict[str, list[str]]) -> tuple[list[Result], list[str], list[str]]:
    """Reply bodies → results. A reply in the journal (written once every line of it is ledgered) is skipped; a line that does
    not start like a decision (a greeting, a signature) is listed as hygiene, not recorded. Returns (results, reply ids read, hygiene)."""
    results: list[Result] = []
    ids: list[str] = []
    hygiene: list[str] = []
    for r in replies:
        if not isinstance(r, dict) or "id" not in r or not isinstance(r.get("body", ""), str):
            raise PortfolioError(2, "replies file: each entry needs id and body")
        rid = str(r["id"])
        if rid in ids:
            hygiene.append(f"reply {rid}: listed twice in the replies file; the second copy is ignored")
            continue
        if rid in ledger.get("replies", {}):
            hygiene.append(f"reply {rid}: already processed on {ledger['replies'][rid].get('processed_on')}")
            continue
        week_iso = str(r["week"]) if r.get("week") is not None else None
        proposals: dict[int, Proposal] = {}
        if week_iso is not None:
            try:
                proposals = {p.n: p for p in (load_recorded_proposals(ledger, parse_week(week_iso)) or [])}
            except PortfolioError:
                hygiene.append(f"reply {rid}: week {week_iso!r} is not a week; numbered lines will not resolve")
                week_iso = None
        ids.append(rid)
        body = triage.strip_reply(r.get("body", ""))
        if not body.strip():
            hygiene.append(f"reply {rid}: no unquoted lines")
        for i, ln in enumerate(body.split("\n")):
            if not ln.strip():
                continue
            if not starts_like_decision(ln):
                hygiene.append(f"reply {rid} line {i + 1}: not a decision line, left alone: {normalise_line(ln)[:60]}")
                continue
            src = Source("reply", rid, week_iso, None, i)
            key = make_key("reply", rid, str(i))
            if is_settled(ledger, key):
                results.append(SkippedLine(normalise_line(ln), "ledger", key, src, i))
                continue
            res = parse_decision(ln, Context(cfg, week_iso, proposals, index, src, pages), key, i)
            results.extend(skip_ledgered(res if isinstance(res, list) else [res], ledger))
    return results, ids, hygiene


def starts_like_decision(line: str) -> bool:
    """A reply line worth parsing: it begins with a verb of the grammar or a proposal number (a typo in the verb still reaches the user as not understood)."""
    s = normalise_line(line).lower()
    words = s.split(" ")
    return bool(words[0]) and (words[0] in VERBS or is_number(words[0]) or words[0].rstrip(":") in VERBS or "[[" in s)


# --------------------------------------------------------------- application ----
def suppress_key(cfg: Config, name: str, index: NoteIndex | None = None, target: str = "page") -> tuple[str, str]:
    """The ``suppressed.json`` key a ``candidate [[X]] no`` writes and the state it was chosen from, read when the line is
    applied from the kind the line resolved to (``target``): ``structure:X`` for a program or an active leaf (the structure
    candidates, fold-back and name-only lines), ``revive:X`` for a paused or icebox leaf or a parked idea (the revive
    candidates). Anything else has no candidate list to silence: exit 2, ``not understood``. A page or note that cannot be
    read raises its own error."""
    if target == "idea":
        idea = find_note(cfg, name, ("idea",), index=index)
        if idea.get("status") == "parked":
            return SUPPRESS_REVIVE + idea.basename, "parked idea"
        raise PortfolioError(2, f"{idea.basename} is a {idea.get('status') or 'status-less'} idea: only a parked idea has a revive line")
    page = find_page(cfg, name)
    kind, status = page.get("type"), page.get("status")
    if kind == "program":
        return SUPPRESS_STRUCTURE + page.basename, "program"
    if kind == "project" and status == "active":
        return SUPPRESS_STRUCTURE + page.basename, "active"
    if kind == "project" and status in ("paused", "icebox"):
        return SUPPRESS_REVIVE + page.basename, status
    raise PortfolioError(2, f"{name} is {status or 'without a status'}: no candidate list proposes it")


def suppress_detail(key: str, until: str, state: str) -> str:
    """What the outcome line and the daily line say: the list silenced and until when. Every proposed ``candidate … no`` is a
    structure line, so a ``revive:`` key also names the state that chose it (the page was paused or iceboxed since, or the
    line was typed for a revive candidate)."""
    ns = key.split(":", 1)[0]
    return f"{ns} suppressed until {until}" + (f" (page is {state} now)" if ns == "revive" else "")


def plan_decision(cfg: Config, d: Decision, today: str, by: str, ledger: dict, index: NoteIndex) -> tuple[list[Change], str]:
    """The vault changes one decision makes (pages and the daily note) and the result word.

    A transition that refuses with exit 3 is ``already so``; a refusal with exit 2 is ``not understood`` with its message; any
    other error (a missing daily-note heading, an unreadable page) is raised, because it is the vault's fault, not the line's.
    """
    a = d.args
    if d.kind == "route":
        return [], RESULT_ROUTED
    if d.kind == "suppress":
        path = cfg.vault / cfg.weekly.weekly_dir / SUPPRESSED_FILE
        data, before = read_suppressed(cfg)   # exit 4 on a bad file, never "not understood"; a legacy key is written back as revive:
        key, state = suppress_key(cfg, d.page, index, d.args.get("target", "page"))
        until = (dt.date.fromisoformat(today) + dt.timedelta(days=SUPPRESS_DAYS)).isoformat()
        if data.get(key) == until:
            raise PortfolioError(3, f"{d.page}: already suppressed until {until}")
        t = dt.date.fromisoformat(today)
        data = {k: v for k, v in data.items() if (parse_date(v) or dt.date.min) >= t}   # an expired entry silences nothing: dropped on the rewrite
        data[key] = until
        daily = ensure_daily_note(cfg, today)
        detail = suppress_detail(key, until, state)
        line = f"- project-portfolio | {format_link(d.page)} | candidate: {detail} | {DEFAULT_REASON} | {escape_cell(by)}"
        return [Change(path, before, json.dumps(data, indent=1, sort_keys=True) + "\n"),
                Change(daily.path, daily.before, insert_daily_line(daily.text, cfg.daily_notes_heading, line))], RESULT_APPLIED
    ws = WorkingSet(cfg, today)
    a = {k: (clean_decision_text(v) if isinstance(v, str) and k in ("reason", "text", "until", "revive_when", "milestone") else v) for k, v in a.items()}
    if d.kind == "status":
        plan = transition(cfg, "set-status", d.page, a["status"], a["reason"], by, today, ws, revive_when=a.get("until") or None)
    elif d.kind == "milestone":
        plan = transition(cfg, "set-milestone", d.page, a["text"], DEFAULT_REASON, by, today, ws)
    elif d.kind == "archive":
        plan = transition(cfg, "archive", d.page, "", a["reason"], by, today, ws)
    elif d.kind == "plan":
        plan = plan_next_step(cfg, d.page, a["text"], by, today, ws)
    elif d.kind == "move":
        plan = transition_note(cfg, d.page, None, DEFAULT_REASON, by, today, ws, project=f"[[{a['project']}]]", index=index)
    elif d.kind == "note":
        note_done: PortfolioError | None = None
        plan: Plan | None = None
        try:
            plan = transition_note(cfg, d.page, a.get("status"), a["reason"], by, today, ws, revive_when=a.get("revive_when"),
                                   project=f"[[{a['project']}]]" if a.get("project") else None, promote_to=a.get("promote_to"),
                                   promoted_to=a.get("promoted_to"), keep=bool(a.get("keep")), index=index)
        except PortfolioError as e:
            if e.code != 3 or not (a.get("milestone") and a.get("project")):
                raise
            note_done = e   # the note already reads promoted (a set interrupted after its first write): the milestone may still be owed
        if a.get("milestone") and a.get("project"):
            try:
                plan = transition(cfg, "set-milestone", a["project"], a["milestone"], "promoted idea", by, today, ws)
            except PortfolioError as e:
                if e.code != 3:
                    raise
                if note_done is not None:
                    raise note_done   # both already so
    elif d.kind == "batch":
        plan = plan_batch(cfg, d, today, by, ledger, ws)
    else:
        raise PortfolioError(2, f"unknown decision kind {d.kind}")
    if plan is None:
        raise PortfolioError(2, f"{d.page}: nothing planned")
    return plan.changes, RESULT_APPLIED


def read_lesson(cfg: Config, name: str, index: NoteIndex) -> LessonInfo:
    """The lesson note as the report read it. A malformed key is ``not applied`` (code 10): the line is understood, the note is
    what refuses it."""
    hygiene: list[str] = []
    lesson = lesson_from_page(cfg, find_note(cfg, name, ("lesson",), index=index), hygiene)
    if hygiene:
        raise PortfolioError(10, "; ".join(hygiene))
    return lesson


def plan_lesson_apply(cfg: Config, d: Decision, today: str, by: str, index: NoteIndex) -> tuple[list[Change], str, dict]:
    """``lesson [[X]] apply <rule8>``: the changes, the result word and the ledger fields of the promotion (``promotion_record``:
    the target paths, and the undo copy of a memory target). The code binds the rule only: the targets are derived again here
    from the project page as it is now. An edited rule is ``not applied`` (code 10) and the next report proposes the new code; a
    lesson already promoted is exit 3 (``already so``) and one not approved code 10, both from ``plan_promotion``."""
    lesson = read_lesson(cfg, d.page, index)
    if lesson.status == "approved" and rule8(lesson.rule) != d.args["rule8"]:
        raise PortfolioError(10, "rule changed since the diff")
    diffs = promotion_diffs(cfg, lesson, index)
    changes, word = plan_promotion(cfg, lesson, diffs, today, by, WorkingSet(cfg, today), index)
    return changes, RESULT_ALREADY if word == RESULT_ALREADY else RESULT_APPLIED, promotion_record(cfg, diffs, changes)


def clip_rule(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters with an ellipsis, never inside a wikilink: an unclosed ``[[`` is cut away whole."""
    if len(text) <= limit:
        return text
    cut = text[:max(limit - 1, 0)]
    if cut.rfind("[[") > cut.rfind("]]"):
        cut = cut[:cut.rfind("[[")]
    return cut.rstrip() + "…"


def ready_apply_detail(cfg: Config, name: str, target: str, index: NoteIndex) -> str:
    """The acknowledgement of an applied ``promote to``: the ready apply line, where it would land (heading and file, or why not),
    then the first line of the diff. The rule is cut first to keep the whole within ``ECHO_LIMIT``, a long path after it."""
    try:
        lesson = read_lesson(cfg, name, index)
    except PortfolioError:
        return ""
    where, line = lands_where(cfg, lesson, target)
    prefix = f"ready: lesson [[{clean_link_target(lesson.name)}]] apply {rule8(lesson.rule)}; lands as: "
    if len(prefix) + 2 > ECHO_LIMIT:
        return ""   # a name too long to acknowledge whole: the next report shows the proposal
    head = prefix + clip_rule(where, ECHO_LIMIT - len(prefix))   # a long repo path is cut before the rule is dropped
    room = ECHO_LIMIT - len(head) - 2
    return head + (f": {clip_rule(line, room)}" if line and room > 1 else "")


def clean_decision_text(s: str) -> str:
    """Free text typed in a decision (a reason, a plan step, a milestone, an until) before it lands on a page: comments, embeds,
    tags and HTML neutralised, wikilinks kept, length bounded."""
    return clip_echo(escape_text_keeping_links(s))


def plan_batch(cfg: Config, d: Decision, today: str, by: str, ledger: dict, ws: WorkingSet):
    """d16: every task frozen for the page in that week's ledger, read by its frozen path and checked to still be that page's task."""
    a = d.args
    week = d.source.week or ""
    paths = ledger.get("batches", {}).get(week, {}).get(d.page)
    if paths is None:
        raise PortfolioError(2, f"no task batch frozen for {d.page} in {week}")
    counts = {"missing": 0, "moved": 0, "settled": 0, "refused": 0}
    done = 0
    tasks_root = (cfg.vault / cfg.triage.tasks_dir).resolve()
    for rel in paths:
        if not isinstance(rel, str) or "\x00" in rel or Path(rel).is_absolute() or ".." in Path(rel).parts:
            raise PortfolioError(4, f"ledger batch path {rel!r} is not a relative vault path; fix the ledger by hand")
        page_path = cfg.vault / rel
        if not page_path.is_file():
            counts["missing"] += 1
            continue
        if not page_path.resolve().is_relative_to(tasks_root):
            counts["moved"] += 1   # a link or a move took it outside the tasks folder: not touched
            continue
        try:
            note = Page.read(page_path)
            if note.get("type") != "task" or parse_link_target(note.get("project")) != d.page:
                counts["moved"] += 1   # no longer this page's task: the frozen list is not a licence to touch it
                continue
            if a["status"] == "drop" and (note.get("status") or "") in ("done", "dropped"):
                counts["settled"] += 1   # finished since the report: a drop must not undo that
                continue
            if a["status"] == "keep":
                transition_note(cfg, note.basename, None, a["reason"], by, today, ws, keep=True, path=page_path)
            else:
                transition_note(cfg, note.basename, "dropped", a["reason"], by, today, ws, path=page_path)
            done += 1
        except PortfolioError as e:
            if e.code == 2:
                counts["refused"] += 1   # one malformed note does not sink the batch
            elif e.code != 3:
                raise
    extra = "".join(f", {n} {what}" for what, n in counts.items() if n)
    if done == 0:
        state = "dropped" if a["status"] == "drop" else "kept today"
        raise PortfolioError(3, f"{d.page}: every task in the batch is already {state}" + (f" ({extra[2:]})" if extra else ""))
    verb = "kept" if a["status"] == "keep" else "dropped"
    ws.daily_lines = [f"- project-portfolio | tasks | {format_link(d.page)} | {verb} {done}{extra} | {escape_cell(a['reason'])} | {escape_cell(by)}"]
    return ws.plan()


def mark_line(text: str, line_no: int, result: str, today: str, detail: str = "") -> str:
    """Append the outcome marker to one line of a weekly file."""
    lines = text.split("\n")
    if line_no >= len(lines):
        return text
    ln = lines[line_no].rstrip("\r")
    cr = "\r" if lines[line_no].endswith("\r") else ""
    if result == RESULT_APPLIED:
        suffix = f" · applied {today}" + (f" · {escape_text_keeping_links(clip_rule(detail, ECHO_LIMIT))}" if detail else "")   # a lesson's ready apply line
    elif result in (RESULT_UNKNOWN, RESULT_NOT_APPLIED):
        suffix = f" · {result}: {escape_untrusted(clip_echo(detail))}"   # a message may quote a page name; it must not open a comment or an embed
    else:
        suffix = f" · {result}"
    lines[line_no] = ln + suffix + cr
    return "\n".join(lines)


def materialise(cfg: Config, r: Result, today: str, by: str, ledger: dict, index: NoteIndex) -> tuple[list[Change], str, str, dict]:
    """One result → its vault changes (none for a skip or an unknown), the result word, the detail and the extra ledger fields
    (a lesson apply's ``targets`` and ``undo``; empty otherwise). Planned against the disk as it is now."""
    if isinstance(r, SkippedLine) and r.reason == "ledger":
        entry = ledger["keys"].get(r.key, {})
        return [], str(entry.get("result", RESULT_APPLIED)), str(entry.get("detail", "")), {}
    if isinstance(r, SkippedLine):
        return [], RESULT_DUPLICATE if r.reason == "duplicate" else r.reason, r.note, {}
    if isinstance(r, UnparsedLine):
        return [], RESULT_UNKNOWN, r.message, {}
    extra: dict = {}
    try:
        if r.kind == "promote":
            changes, result, extra = plan_lesson_apply(cfg, r, today, by, index)
        else:
            changes, result = plan_decision(cfg, r, today, by, ledger, index)
    except PortfolioError as e:
        if e.code == 3:
            return [], RESULT_ALREADY, str(e), {}
        if e.code == 2:
            return [], RESULT_UNKNOWN, str(e), {}
        if e.code == 10:   # the decision is understood and refused by its target (a public repo, a changed rule): said on the line, the run goes on
            return [], RESULT_NOT_APPLIED, str(e), {}
        raise   # the vault, not the line, is at fault: nothing is recorded against the decision
    if result == RESULT_APPLIED and r.kind == "note" and r.args.get("status") == "approved" and r.args.get("promote_to"):
        return changes, result, ready_apply_detail(cfg, r.page, r.args["promote_to"], index), extra
    if result == RESULT_APPLIED and r.kind == "suppress":
        key, state = suppress_key(cfg, r.page, index, r.args.get("target", "page"))
        return changes, result, suppress_detail(key, (dt.date.fromisoformat(today) + dt.timedelta(days=SUPPRESS_DAYS)).isoformat(), state), extra
    return changes, result, "", extra


def apply_results(cfg: Config, results: list[Result], files: dict[Path, str], ledger: dict, ledger_before: str | None, today: str,
                  by: str, git_dir: Path | None, apply: bool, index: NoteIndex, out: TextIO, report: DecisionReport, reply_ids: list[str]) -> None:
    """Write each decision as its own change set (pages, daily note, the marked weekly line, ledger last), under one lock and one tag.

    Every set is planned right before it is written, so the daily note and the ledger it builds on are what the previous set
    left. A line that stands for several decisions is marked once, with its last one. The reply journal is written in the final
    ledger write, so a reply interrupted half-way is read again and its ledgered lines are skipped one by one.
    """
    texts = dict(files)   # the weekly files as they stand, updated as markers land
    if not apply:
        sets = [(r, *materialise(cfg, r, today, by, ledger, index)) for r in results]
        for r, changes, result, detail, _ in sets:
            kind = r.kind if isinstance(r, Decision) else type(r).__name__.lower()
            print(f"{result:<14} {r.source.name}:{r.source.line_no + 1} {kind} {r.line}" + (f" ({detail})" if detail else ""), file=out)
            for c in changes:
                out.write(c.diff())
        record(report, [(r, result, detail) for r, _, result, detail, _ in sets], reply_ids)
        return
    touched: set[Path] = set(texts) | {ledger_path(cfg), ensure_daily_note(cfg, today).path}
    planned: set[str] = set()
    for r in results:   # a planning pass for the restore tag: the paths each decision would write, as the vault stands now
        if r.key in planned:
            continue   # a tick and an ``ok n`` for one proposal: one plan
        planned.add(r.key)
        changes, _, _, _ = materialise(cfg, r, today, by, ledger, index)
        touched |= {c.path for c in changes} | {c.new_path for c in changes if c.new_path is not None}
        if isinstance(r, Decision) and r.page:   # and the page itself, even when the plan refused now (an earlier set may unblock it)
            try:
                touched.add(find_page(cfg, r.page).path if r.kind in ("status", "milestone", "archive", "plan", "batch", "suppress")
                            else find_note(cfg, r.page, NOTE_TYPES, index=index).path)
            except PortfolioError:
                pass
        if isinstance(r, Decision) and r.args.get("project"):
            try:
                touched.add(find_page(cfg, str(r.args["project"])).path)
            except PortfolioError:
                pass
        if isinstance(r, Decision) and (r.kind == "promote" or r.args.get("promote_to")):   # an earlier set may approve it: its vault targets too
            touched.add(cfg.vault / VAULT_AGENTS)
            try:
                project = parse_link_target(find_note(cfg, r.page, ("lesson",), index=index).get("project"))
                if project:
                    touched.add(find_page(cfg, project).path)
            except PortfolioError:
                pass
    line_of = lambda r: (r.source.path, r.source.line_no)   # noqa: E731
    marker_lines = [line_of(r) for r in results if r.source.kind == "file" and not (isinstance(r, Decision) and r.kind == "route")]
    last_of_line = {ln: i for i, ln in enumerate(marker_lines)}   # index within marker_lines of the last result of each line
    pos = {id(r): i for i, r in enumerate(r for r in results if r.source.kind == "file" and not (isinstance(r, Decision) and r.kind == "route"))}
    last_of_file: dict[str, int] = {r.source.name: id(r) for r in results if r.source.kind == "file" and not (isinstance(r, Decision) and r.kind == "route")}
    outcomes: dict[tuple, list[tuple[str, str, str]]] = {}   # line -> [(result, detail, applied_on)]
    wrote_today: set[str] = set()   # files that got a new ledger entry in this run (the summary line rides with the last one)
    done: list[tuple[Result, str, str]] = []
    ledger_text = [ledger_before]

    def ledger_change() -> Change:
        new = dump_ledger(ledger)
        change = Change(ledger_path(cfg), ledger_text[0], new)
        ledger_text[0] = new
        return change

    rolled_back: set[tuple] = set()       # weekly lines with a set refused by write_changes (7): never marked in this run
    rolled_back_replies: set[str] = set()  # replies with such a line: no journal entry in this run

    def restore_set(r: Result, ln: tuple, snapshot: tuple) -> None:
        entry, ledger_text_before, text, line_outcomes, n_done, wrote = snapshot
        if entry is None:
            ledger["keys"].pop(r.key, None)
        else:
            ledger["keys"][r.key] = entry
        ledger_text[0] = ledger_text_before
        if r.source.path is not None and text is not None:
            texts[r.source.path] = text
        if line_outcomes:
            outcomes[ln] = line_outcomes
        else:
            outcomes.pop(ln, None)
        del done[n_done:]
        wrote_today.clear()
        wrote_today.update(wrote)
        if r.source.kind == "reply":
            rolled_back_replies.add(r.source.name)
        else:
            rolled_back.add(ln)

    summarised: set[str] = set()   # files whose daily summary line landed in this run
    from_scan: set[int] = set()     # decisions the scan found settled in the ledger, on a line not yet marked
    acked: set[int] = set()         # results reported as done (or not applied) though they wrote nothing new in this set

    def roll_back_reply(rid: str, e: PortfolioError, r: Result | None = None) -> None:
        rolled_back_replies.add(rid)
        report.hygiene.append(f"reply {rid}: {e}; the reply is read again on the next run")
        report.rolled_back.append({"source": f"reply:{rid}", "line_no": r.source.line_no + 1 if r else 0, "line": r.line if r else "",
                                   "key": r.key if r else ""})

    def with_summary(name: str, changes: list[Change]) -> list[Change]:
        a_n, u_n, n_n = count_today(ledger, name, today)   # from the ledger, so a run resumed after a crash counts the whole day
        link = format_link(name)
        refused = f", {n_n} not applied" if n_n else ""   # only when there is one: the documented shape stays as it was
        return add_daily_line(cfg, changes, today, f"- weekly | decisions | {a_n} applied, {u_n} not understood{refused} | {link}",
                              replaces=r"^- weekly \| decisions \| \d+ applied, \d+ not understood(?:, \d+ not applied)? \| " + re.escape(link) + r"[ \t]*")

    def write_all() -> None:
        for r in results:
            if isinstance(r, Decision) and r.kind == "route":
                done.append((r, RESULT_ROUTED, ""))
                if r.source.kind == "reply" and r.key not in ledger["keys"]:   # a reply line has no marker to re-read: the ledger holds it as routed until --mark
                    ledger["keys"][r.key] = {"applied_on": today, "result": RESULT_ROUTED, "detail": "", "line": clip_echo(r.line), "week": r.source.week,
                                             "source": f"{r.source.kind}:{r.source.name}"}
                    text_before = ledger_text[0]
                    try:
                        write_changes([ledger_change()])
                    except PortfolioError as e:
                        if e.code != 7:
                            raise
                        ledger["keys"].pop(r.key, None)   # the reply is read again next hour, this route with it
                        ledger_text[0] = text_before
                        done.pop()
                        roll_back_reply(r.source.name, e, r)
                continue   # marked by --mark after the queue answered
            from_ledger = (isinstance(r, SkippedLine) and r.reason == "ledger") or is_settled(ledger, r.key)   # the latter: a tick and an ``ok n`` for the same proposal, settled earlier in this run
            ln = line_of(r)
            summary_in = ""
            marks_line = False
            snapshot = (ledger["keys"].get(r.key), ledger_text[0], texts.get(r.source.path) if r.source.path is not None else None,
                        list(outcomes.get(ln, [])), len(done), set(wrote_today))   # what one set changes in memory, put back when its write is refused with 7
            if from_ledger:
                entry = ledger["keys"][r.key]
                changes, result, detail, applied_on = [], str(entry.get("result", RESULT_APPLIED)), str(entry.get("detail", "")), str(entry.get("applied_on", today))
                replayed = SkippedLine(r.line, "ledger", r.key, r.source, r.ordinal)
                done.append((replayed, result, detail))
                if isinstance(r, SkippedLine) and r.source.kind == "file":
                    from_scan.add(id(replayed))   # settled in an earlier run whose line was not marked: reported with the line when it is
            else:
                changes, result, detail, extra = materialise(cfg, r, today, by, ledger, index)
                done.append((r, result, detail))
                if result == RESULT_ALREADY and changes:
                    acked.add(id(r))   # a heal wrote the lesson's status: it is reported like an applied decision
                applied_on = today
                detail = clip_rule(detail, ECHO_LIMIT)
                ledger["keys"][r.key] = {**extra, "applied_on": today, "result": result, "detail": detail, "line": clip_echo(r.line), "week": r.source.week,
                                         "source": f"{r.source.kind}:{r.source.name}"}
                if r.source.kind == "file":
                    wrote_today.add(r.source.name)
            if r.source.kind == "file" and r.source.path is not None:
                outcomes.setdefault(ln, []).append((result, detail, applied_on))
                if last_of_line[ln] == pos[id(r)] and ln not in rolled_back:   # a line with a set rolled back is marked next hour, once
                    text = texts[r.source.path]
                    if not OUTCOME_MARKER_RX.search(text.split("\n")[r.source.line_no].rstrip("\r")):   # the scan already excluded marked lines
                        word, det, when = combine_outcomes(outcomes[ln])
                        marked = mark_line(text, r.source.line_no, word, when, det)
                        changes.append(Change(r.source.path, text, marked))
                        texts[r.source.path] = marked
                        marks_line = True
                if last_of_file[r.source.name] == id(r) and r.source.name in wrote_today and any(count_today(ledger, r.source.name, today)):
                    changes = with_summary(r.source.name, changes)
                    summary_in = r.source.name
            if from_ledger and not changes:
                continue   # nothing new to write for a line the ledger already settled
            changes.append(ledger_change())
            try:
                verify_unchanged(changes)
                write_changes(changes)
            except PortfolioError as e:
                if e.code != 7:
                    raise
                restore_set(r, ln, snapshot)   # a file changed under this set (the vault AGENTS.md, a page): this line is retried next hour, the run goes on
                report.hygiene.append(f"{r.source.name}:{r.source.line_no + 1}: {e}; the line is read again on the next run")
                report.rolled_back.append({"source": f"{r.source.kind}:{r.source.name}", "line_no": r.source.line_no + 1, "line": r.line, "key": r.key})
                continue
            if summary_in:
                summarised.add(summary_in)
            if marks_line:   # the line is acknowledged now, with the decisions an earlier run settled
                acked.update(id(d[0]) for d in done if id(d[0]) in from_scan and d[0].source.kind == "file" and line_of(d[0]) == ln)
        for name in sorted(wrote_today - summarised):   # the set that carried a file's summary was rolled back: the summary of the sets that landed
            if any(count_today(ledger, name, today)):
                change = with_summary(name, [])
                try:
                    verify_unchanged(change)
                    write_changes(change)
                except PortfolioError as e:
                    if e.code != 7:
                        raise
                    report.hygiene.append(f"daily note: {e}; the summary of {name} is written on the next run")
        # a line with a rolled-back set is reported once, next hour, with all its decisions: the ones that landed leave this run's report
        done[:] = [d for d in done if not (d[0].source.kind == "file" and line_of(d[0]) in rolled_back)]
        replies_before = copy.deepcopy(ledger.get("replies"))
        journalled: list[str] = []
        for rid in reply_ids:   # the journal, once every line of the reply is settled (a route waits for --mark)
            if rid in rolled_back_replies:
                continue   # a line of it was rolled back: the reply is read again, its settled lines skipped by the ledger
            mine = [(r, res) for r, res, _ in done if r.source.kind == "reply" and r.source.name == rid]
            if any(res == RESULT_ROUTED and ledger["keys"].get(r.key, {}).get("result") == RESULT_ROUTED for r, res in mine):
                continue
            counts = [str(e.get("result")) for e in ledger["keys"].values() if isinstance(e, dict) and e.get("source") == f"reply:{rid}"]
            entry = {"processed_on": today, "applied": counts.count(RESULT_APPLIED), "not_understood": counts.count(RESULT_UNKNOWN)}
            if counts.count(RESULT_NOT_APPLIED):   # only when there is one, so the journal's shape is unchanged otherwise
                entry["not_applied"] = counts.count(RESULT_NOT_APPLIED)
            ledger.setdefault("replies", {})[rid] = entry
            journalled.append(rid)
        text_before = ledger_text[0]
        final = ledger_change()
        if final.after != (final.before or ""):
            try:
                verify_unchanged([final])
                write_changes([final])
            except PortfolioError as e:
                if e.code != 7:
                    raise
                if replies_before is None:   # the journal is not written: those replies are read again, their settled lines skipped by the ledger
                    ledger.pop("replies", None)
                else:
                    ledger["replies"] = replies_before
                ledger_text[0] = text_before
                for rid in journalled:
                    roll_back_reply(rid, e)

    only_file_routes = all(isinstance(r, Decision) and r.kind == "route" and r.source.kind == "file" for r in results)
    if git_dir is None or only_file_routes:   # pending file routes write nothing: no lock, no tag, no snapshot every hour
        write_all()
    else:
        with MirrorLock(git_dir):
            verify_unchanged([Change(p, t, t) for p, t in texts.items()] + [Change(ledger_path(cfg), ledger_before, ledger_before or "")])   # before the tag: a concurrent edit is exit 7 with no orphan snapshot
            weeks = sorted({r.source.name for r in results if r.source.kind == "file"})
            report.tag = tag_mirror(cfg, "weekly-decisions-" + ("+".join(w.split(" ", 1)[-1] for w in weeks) if weeks else "replies"), sorted(touched))
            print(f"restore point: tag {report.tag} on the mirror", file=sys.stderr)
            write_all()
    report.touched = sorted(str(p) for p in touched)
    record(report, done, reply_ids, acked)


def count_today(ledger: dict, file_name: str, today: str) -> tuple[int, int, int]:
    """(applied, not understood, not applied) ledger entries written today for one weekly file."""
    entries = [e for e in ledger["keys"].values() if isinstance(e, dict) and e.get("source") == f"file:{file_name}" and e.get("applied_on") == today]
    return tuple(sum(e.get("result") == res for e in entries) for res in (RESULT_APPLIED, RESULT_UNKNOWN, RESULT_NOT_APPLIED))


def combine_outcomes(outcomes: list[tuple[str, str, str]]) -> tuple[str, str, str]:
    """One marker for a line: a single decision keeps its own word; several are ``applied`` when every one settled, else
    ``not understood`` with each message. The date is the latest one applied."""
    if len(outcomes) == 1:
        return outcomes[0]
    when = max(o[2] for o in outcomes)
    if all(o[0] in SETTLED for o in outcomes):
        return RESULT_APPLIED, "; ".join(o[1] for o in outcomes if o[0] == RESULT_APPLIED and o[1]), when   # a ready apply line survives ``ok 1,3``
    settled = sum(o[0] in SETTLED for o in outcomes)
    open_ = [o for o in outcomes if o[0] not in SETTLED]
    word = RESULT_NOT_APPLIED if all(o[0] == RESULT_NOT_APPLIED for o in open_) else RESULT_UNKNOWN
    parts = ([f"{settled} applied"] if settled else []) + list(dict.fromkeys(o[1] or o[0] for o in open_))
    return word, "; ".join(parts), when


def add_daily_line(cfg: Config, changes: list[Change], today: str, line: str, replaces: str | None = None) -> list[Change]:
    """Add a daily line to the change set, into the daily-note change it already has or as a new one. With ``replaces`` (a
    regex), a line of that shape already in the note is rewritten instead, so the day keeps one summary per weekly file."""
    daily = ensure_daily_note(cfg, today)

    def put(text: str) -> str:
        if replaces is not None:
            rx = re.compile(replaces + r"(\r?)$", re.M)
            if rx.search(text):
                return rx.sub(lambda m_: line + m_.group(m_.lastindex or 0), text, count=1)
        return insert_daily_line(text, cfg.daily_notes_heading, line)
    for c in changes:
        if c.path == daily.path:
            c.after = put(c.after)
            return changes
    weekly_at = next((i for i, c in enumerate(changes) if c.path.name.startswith("Weekly ")), len(changes))
    return changes[:weekly_at] + [Change(daily.path, daily.before, put(daily.text))] + changes[weekly_at:]   # the daily note lands before the marker


def record(report: DecisionReport, done: list[tuple[Result, str, str]], reply_ids: list[str], acked: set[int] | None = None) -> None:
    """The run's outcomes into the report's buckets. A result in ``acked`` (a heal, or a decision settled earlier and marked with
    its line in this run) goes to ``done``, or ``not_applied``, so the caller acknowledges the line once."""
    for r, result, detail in done:
        entry = {"source": f"{r.source.kind}:{r.source.name}", "line_no": r.source.line_no + 1, "line": r.line, "result": result, "detail": detail,
                 "key": r.key}
        if acked and id(r) in acked and result != RESULT_UNKNOWN:
            (report.not_applied if result == RESULT_NOT_APPLIED else report.done).append(entry)
        elif isinstance(r, Decision) and r.kind == "route":
            report.routes.append({"item": r.args["item"], "scope": r.args["scope"], "key": r.key, "source": entry["source"], "week": r.source.week,
                                   "line": r.line})
        elif result == RESULT_APPLIED and not isinstance(r, SkippedLine):
            report.done.append(entry)
        elif result == RESULT_UNKNOWN:
            report.unknown.append(entry)
        elif result == RESULT_NOT_APPLIED and not isinstance(r, SkippedLine):
            report.not_applied.append(entry)
        else:
            report.skipped.append(entry)
    report.reply_ids = list(reply_ids)


def mark_routes(cfg: Config, keys: list[dict], today: str, now: dt.datetime, git_dir: Path | None, apply: bool, out: TextIO) -> DecisionReport:
    """``decisions --mark --keys FILE``: write the ledger entries and the markers for routes the queue answered.

    Only quiet files are marked; a route whose file is being edited keeps its ledger entry and is marked on a later run."""
    report = DecisionReport()
    ledger, ledger_before = load_ledger(cfg)
    index = NoteIndex.build(cfg, note_dirs_for(cfg, NOTE_TYPES))
    pages = build_page_index(cfg)
    quiet, notes = list_quiet_files(cfg, now)
    report.hygiene.extend(notes)
    files = {p: read_exact(p) for p in quiet}
    by_key: dict[str, tuple[Path, int, str, str | None]] = {}
    for p, text in files.items():
        scanned = scan_weekly_text(cfg, p, text, ledger, index, pages)
        for r in scanned.results:
            if isinstance(r, Decision) and r.kind == "route":
                by_key[r.key] = (p, r.source.line_no, r.line, r.source.week)
    changes: list[Change] = []
    texts = dict(files)
    for entry in keys:
        if not isinstance(entry, dict) or "key" not in entry or "result" not in entry:
            raise PortfolioError(2, "keys file: each entry needs key and result")
        key, result = str(entry["key"]), str(entry["result"])
        if key in ledger["keys"] and ledger["keys"][key].get("result") != RESULT_ROUTED:
            report.skipped.append({"key": key, "result": "already in the ledger"})
            continue
        ok = result in ("200", "201", RESULT_APPLIED)
        word, detail = (RESULT_APPLIED, "") if ok else (RESULT_NOT_APPLIED, result)
        where = by_key.get(key)
        previous = ledger["keys"].get(key, {})
        if where is not None:
            p, line_no, line, week_iso = where
            marked = mark_line(texts[p], line_no, word, today, detail)
            changes = [c for c in changes if c.path != p] + [Change(p, files[p], marked)]
            texts[p] = marked
            entry_line, entry_week, entry_source = line, week_iso, f"file:{p.stem}"
        else:
            if not str(previous.get("source", "")).startswith("reply:"):
                report.hygiene.append(f"route {key[:12]}: no unmarked line in a quiet file; ledger entry written, marker pending")
            entry_line, entry_week, entry_source = previous.get("line", ""), previous.get("week"), previous.get("source", "route")
        ledger["keys"][key] = {"applied_on": today, "result": word, "detail": clip_echo(normalise_line(detail)), "line": clip_echo(entry_line),
                               "week": entry_week, "source": entry_source}
        (report.done if ok else report.not_applied).append({"key": key, "result": word, "detail": detail})   # a refused route: understood, not applied
    if not report.done and not report.not_applied:
        return report
    changes.append(Change(ledger_path(cfg), ledger_before, dump_ledger(ledger)))
    if not apply:
        for c in changes:
            out.write(c.diff())
        return report
    if git_dir is None:
        verify_unchanged(changes)
        write_changes(changes)
    else:
        with MirrorLock(git_dir):
            verify_unchanged(changes)
            report.tag = tag_mirror(cfg, "weekly-decisions-mark", [c.path for c in changes])
            write_changes(changes)
    report.touched = sorted(str(c.path) for c in changes)
    return report


def run_decisions(cfg: Config, args, today: str, git_dir: Path | None, out: TextIO) -> int:
    """``portfolio.py decisions``: scan quiet files and the replies file, apply, print; ``--mark --keys`` records route outcomes.

    Exit 0 when something was applied, recorded or emitted; 3 when the run found nothing to do (§5.1); 7 when a set was rolled
    back because a file changed under it (the other sets landed; the run is repeated next hour). With ``--json`` the
    summary is the only stdout; diffs of a dry run go to stderr."""
    now = parse_now(args.now) if getattr(args, "now", None) else dt.datetime.now()
    as_json = bool(getattr(args, "json", False))
    diff_out = sys.stderr if as_json else out
    if getattr(args, "keys", None) and not getattr(args, "mark", False):
        raise PortfolioError(2, "--keys goes with --mark")
    if getattr(args, "mark", False):
        if not getattr(args, "keys", None):
            raise PortfolioError(2, "--mark needs --keys FILE")
        try:
            keys = json.loads(read_exact(Path(args.keys)))
        except (json.JSONDecodeError, PortfolioError) as e:
            raise PortfolioError(2, f"keys file unreadable: {e}")
        if not isinstance(keys, list):
            raise PortfolioError(2, "keys file must be a JSON list")
        report = mark_routes(cfg, keys, today, now, git_dir, args.apply, diff_out)
    else:
        report = apply_pending(cfg, today, now, git_dir, args.apply, diff_out, getattr(args, "replies", None), by=DEFAULT_BY)
    if as_json:
        print(json.dumps(report.to_json()), file=out)
    elif args.apply:
        print(f"decisions: {len(report.done)} applied, {len(report.unknown)} not understood, {len(report.not_applied)} not applied, "
              f"{len(report.skipped)} skipped, {len(report.routes)} route(s)", file=sys.stderr)
    if report.rolled_back:
        return 7   # after every other set landed and the summary was printed: the caller keeps the replies held and runs again next hour
    return 0 if (report.done or report.unknown or report.not_applied or report.routes or report.skipped or report.reply_ids) else 3


def apply_pending(cfg: Config, today: str, now: dt.datetime, git_dir: Path | None, apply: bool, out: TextIO, replies_file: str | None = None,
                  by: str = DEFAULT_BY) -> DecisionReport:
    """Scan the quiet weekly files (and a replies file), then apply or print. The weekly run calls this before it collects; the
    routes it returns are emitted by the ``decisions`` agent's next hourly run, not by the weekly run."""
    report = DecisionReport()
    ledger, ledger_before = load_ledger(cfg)
    index = NoteIndex.build(cfg, note_dirs_for(cfg, NOTE_TYPES))
    pages = build_page_index(cfg)
    files, notes = list_quiet_files(cfg, now)
    report.hygiene.extend(notes)
    texts: dict[Path, str] = {}
    results: list[Result] = []
    for p in files:
        try:
            text = read_exact(p)
        except PortfolioError as e:
            report.hygiene.append(f"{p.name}: cannot be read ({e}); nothing read from it")
            continue
        scanned = scan_weekly_text(cfg, p, text, ledger, index, pages)
        report.hygiene.extend(scanned.hygiene)
        if scanned.marker_index is None:
            continue
        texts[p] = text
        results.extend(scanned.results)
    reply_ids: list[str] = []
    if replies_file:
        try:
            replies = json.loads(read_exact(Path(replies_file)))
        except (json.JSONDecodeError, PortfolioError) as e:
            raise PortfolioError(2, f"replies file unreadable: {e}")
        if not isinstance(replies, list):
            raise PortfolioError(2, "replies file must be a JSON list")
        r_results, reply_ids, r_notes = scan_replies(cfg, replies, ledger, index, pages)
        results.extend(r_results)
        report.hygiene.extend(r_notes)
    if not results and not reply_ids:
        return report
    apply_results(cfg, results, texts, ledger, ledger_before, today, by, git_dir, apply, index, out, report, reply_ids)
    return report

"""Lesson promotion (M4 7c1): an approved lesson becomes a diff on its target, then an apply that lands exactly that text.

A target is derived, never typed: the lesson's project page (``project``), the ``AGENTS.md`` of each private repo the project
lists (``repo-agents``), the vault's ``AGENTS.md`` (``vault-agents``) or one file in ``[lessons].memory_dir`` plus an index
line in its ``MEMORY.md`` (``memory``). Text is only ever appended, under one fixed heading from ``[lessons]``. Every appended
bullet ends with ``<!-- lesson: <key16> -->`` and a memory file carries ``metadata.lesson_key``, so an apply that finds the key
writes nothing to that target (``already so``) and only heals the lesson's status.

``promotion_diffs`` is the render's half: built from the ``LessonInfo``, the project page and the target files' text alone,
it runs no git and reads no ``PROJECT.md``. ``live_refusals`` is the apply's half: visibility, symlink, the ``PROJECT.md``
contract, branch, dirty and ignored files, in that order across every repo. ``plan_promotion`` runs it, turns the diffs into
``Change`` objects (targets, the lesson's frontmatter and history row, the daily line) on a working set that may already hold
other edits (it reads their pending text, never the disk under them) and refuses as a whole: one refused target and nothing is
planned for any, and the working set is left as it was. ``recheck`` runs it all again under the mirror lock just before the
write. Restore points are vault-only: a repo ``AGENTS.md`` is undone with the repo's own git, a memory file by deleting it and
its index line (the previous ``MEMORY.md`` is copied under ``[lessons].undo_dir/<key16>/`` in the same change set, once).
Stdlib only.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from portfolio_core import (
    BOM,
    CONTROL_RX,
    ENTITY,
    HASHTAG_RX,
    LEAD_BLOCK_RX,
    PAGE_TYPES,
    Change,
    Config,
    FenceTracker,
    NoteIndex,
    Page,
    PortfolioError,
    _absolute_dir,
    _is_invisible,
    detect_eol,
    escape_cell,
    find_note,
    find_page,
    format_yaml_scalar,
    heading_level,
    is_public_repo,
    parse_link_target,
    read_exact,
    scrubbed_git_env,
)
from portfolio_report import resolve_repo
from portfolio_transitions import (
    PROMOTE_TARGETS,
    WorkingSet,
    print_diffs,
    run_plan,
    transition_note,
)

if TYPE_CHECKING:   # portfolio_weekly renders the diffs (7c2) and would import this module back
    from portfolio_weekly import LessonInfo

COMMAND = "promote-lesson"
VAULT_AGENTS = "AGENTS.md"
MEMORY_INDEX = "MEMORY.md"
DESCRIPTION_CHARS = 117
INDEX_RULE_CHARS = 60
GIT_TIMEOUT = 30
BREAK_RX = re.compile(r"\r\n|[\r\n\t]")   # the only control characters a rule may carry; each becomes a space
LINK_REF_RX = re.compile(r"^\[[^\]]*\]:")  # a link reference or footnote definition: it would vanish from the rendered text
Texts = Mapping[Path, str]                # pending text per path (a working set's), read before the disk


@dataclass
class PromotionDiff:
    kind: str                 # project | repo-agents | vault-agents | memory
    path: Path                # the target file; Path() when the refusal names no file
    heading: str              # the managed heading; "" for memory
    line: str                 # the bullet with its key comment, or the memory file body
    key: str                  # key16; "" when the refusal names no file
    create_file: bool
    create_heading: bool
    refusal: str | None       # why nothing can land; None when it can


# ------------------------------------------------------------------ keys ----
def rule8(rule: str) -> str:
    """The first 8 hex of sha256(rule): the apply line names the text it lands."""
    return hashlib.sha256(rule.encode()).hexdigest()[:8]


def promotion_key(lesson_basename: str, target: Path, vault: Path) -> str:
    """key16 of a lesson on one target: the target's vault-relative path for a vault file (moving the vault keeps it), its
    resolved path otherwise."""
    t, root = target.resolve(), vault.resolve()
    rel = t.relative_to(root).as_posix() if t.is_relative_to(root) else str(t)
    return hashlib.sha256(f"{lesson_basename}\0{rel}".encode()).hexdigest()[:16]


def key_comment(key: str) -> str:
    return f"<!-- lesson: {key} -->"


def _bad_char(text: str, allowed: str = "") -> str | None:
    for ch in text:
        if ch not in allowed and (CONTROL_RX.match(ch) or _is_invisible(ch)):
            return f"U+{ord(ch):04X}"
    return None


def rule_refusal(rule: str) -> str | None:
    """Why a rule cannot land: empty, or carrying a control, bidi or other invisible character (a line break or tab is fine)."""
    if not rule.strip():
        return "lesson has no rule"
    bad = _bad_char(rule, "\r\n\t")
    return f"rule contains a control or invisible character ({bad})" if bad else None


def name_refusal(name: str) -> str | None:
    """A lesson name goes into ``MEMORY.md``, a daily line and a history row: no line break, control or invisible character."""
    bad = _bad_char(name)
    return f"lesson name contains a control or invisible character ({bad})" if bad else None


def flatten_rule(rule: str, vault: bool = False) -> str:
    """The rule as one inert line. In every target: line breaks and tabs become spaces, ``<!--`` becomes ``< !--`` (the key's
    comment is never broken), and a leading block marker, ``<`` (an HTML block) or link reference definition has its first
    character written as an entity. With ``vault`` (a page or the vault ``AGENTS.md``, which Obsidian reads): every ``%`` and
    ``$`` (comments and math that would swallow the key), a leading ``[`` (a task box after the bullet's ``- ``) and every
    ``#tag`` too. A ``#`` inside ``[[Page#Heading]]`` is not a tag (no space before it) and stays. ``rule8`` and the key are of
    the original text."""
    s = BREAK_RX.sub(" ", rule).replace("<!--", "< !--").strip()
    if vault:
        s = s.replace("%", "&#37;").replace("$", "&#36;")
    if LEAD_BLOCK_RX.match(s) and s[0] in ENTITY:
        s = ENTITY[s[0]] + s[1:]
    s = re.sub(r"^(\d{1,9})([.)])(?=\s|$)", lambda m: m.group(1) + ("&#46;" if m.group(2) == "." else "&#41;"), s)
    if s.startswith("<"):
        s = "&lt;" + s[1:]
    if s.startswith("[") and (vault or LINK_REF_RX.match(s)):
        s = "&#91;" + s[1:]
    if vault:
        s = HASHTAG_RX.sub(r"\1&#35;", s)
    return s


def bullet(rule: str, key: str, vault: bool = False) -> str:
    return f"- {flatten_rule(rule, vault)} {key_comment(key)}"


# ---------------------------------------------------------------- memory ----
def memory_slug(lesson_basename: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", lesson_basename.lower()).strip("-")


def memory_file_name(lesson: LessonInfo) -> str:
    return f"lesson-{memory_slug(lesson.name)}.md"


def memory_description(rule: str) -> str:
    """The rule on one line, cut at a word boundary at 117 characters plus ``…`` when longer."""
    flat = flatten_rule(rule)
    if len(flat) <= DESCRIPTION_CHARS:
        return flat
    cut = flat[:DESCRIPTION_CHARS]
    if flat[DESCRIPTION_CHARS] != " " and " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip() + "…"


def memory_body(lesson: LessonInfo, key: str) -> str:
    rule = flatten_rule(lesson.rule)
    out = ["---", f"name: lesson-{memory_slug(lesson.name)}", f"description: {format_yaml_scalar(memory_description(lesson.rule))}",
           "metadata:", "  node_type: memory", "  type: feedback", f"  lesson_key: {key}", "---", "", rule, ""]
    moment = flatten_rule(lesson.moment) if rule_refusal(lesson.moment) is None else ""
    if moment:
        out += [f"**Why:** {moment}", ""]
    out += [f"**How to apply:** {rule}", ""]
    return "\n".join(out)


def memory_index_line(lesson: LessonInfo) -> str:
    name = lesson.name.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
    return f"- [{name}]({memory_file_name(lesson)}) — {flatten_rule(lesson.rule)[:INDEX_RULE_CHARS]}"


def memory_key_of(text: str) -> str | None:
    """``metadata.lesson_key`` of a memory file, read from its frontmatter; None when it has none."""
    lines = text.lstrip(BOM).split("\n")
    if not lines or lines[0].rstrip() != "---":
        return None
    for ln in lines[1:]:
        if ln.rstrip() in ("---", "..."):
            break
        m = re.match(r"^\s+lesson_key:\s*[\"']?([0-9a-f]{16})[\"']?\s*$", ln.rstrip("\r"))
        if m:
            return m.group(1)
    return None


# -------------------------------------------------------------- sections ----
def _body_start(lines: list[str]) -> int:
    if lines and lines[0].rstrip(" \t\r") == "---":
        return next((i + 1 for i in range(1, len(lines)) if lines[i].rstrip(" \t\r") in ("---", "...")), 0)
    return 0


def section_bounds(text: str, heading: str) -> tuple[int, int] | None:
    """(heading line, end line) of ``heading`` at column 0, case-sensitive, outside fences and frontmatter; the section ends at
    the next heading of the same or a higher level."""
    lines = text.lstrip(BOM).split("\n")
    fence, level, start = FenceTracker(), heading_level(heading), None
    for i in range(_body_start(lines), len(lines)):
        ln = lines[i].rstrip("\r")
        if fence.feed(ln):
            continue
        if start is None:
            if ln == heading:
                start = i
        elif (lvl := heading_level(ln)) and lvl <= level:
            return start, i
    return (start, len(lines)) if start is not None else None


def section_bullets(text: str, heading: str) -> list[int]:
    bounds = section_bounds(text, heading)
    if bounds is None:
        return []
    lines, fence = text.lstrip(BOM).split("\n"), FenceTracker()
    return [i for i in range(bounds[0] + 1, bounds[1]) if not fence.feed(lines[i].rstrip("\r")) and lines[i].startswith("- ")]


def append_under(text: str, heading: str, line: str, anchor: str = "") -> str:
    """Append ``line`` after the last ``- `` item of the heading's section (and that item's indented continuation lines), or
    directly under the heading when it has none. A missing heading is created with one blank line each side: before the
    ``anchor`` heading when the file has it, else at the end. The file's line ending is kept."""
    bom = BOM if text.startswith(BOM) else ""
    body = text[len(bom):]
    cr = "\r" if detect_eol(body) == "\r\n" else ""
    lines = body.split("\n")
    bounds = section_bounds(body, heading)
    if bounds is not None:
        items = section_bullets(body, heading)
        if items:
            at = items[-1] + 1
            while at < bounds[1] and lines[at].rstrip("\r") != "" and lines[at][0] in " \t":
                at += 1
        else:
            at = bounds[0] + 1
        lines.insert(at, line + cr)
        return bom + "\n".join(lines)
    start = _body_start(lines)
    at = None
    if anchor:
        fence = FenceTracker()
        at = next((i for i in range(start, len(lines)) if not fence.feed(lines[i].rstrip("\r")) and lines[i].rstrip("\r") == anchor), None)
    if at is not None:
        while at > start and lines[at - 1].strip() == "":
            del lines[at - 1]
            at -= 1
        lines[at:at] = [x + cr for x in (["", heading, "", line] if at > 0 else [heading, "", line])] + [cr]
        return bom + "\n".join(lines)
    while lines and lines[-1].strip() == "":
        lines.pop()
    block = ["", heading, "", line] if lines else [heading, "", line]
    return bom + "\n".join(lines + [x + cr for x in block] + [""])


def strip_section(text: str, heading: str) -> str:
    """The text without the managed section, trailing blank space ignored: what an uncommitted lesson may not change."""
    bounds = section_bounds(text, heading)
    lines = text.lstrip(BOM).split("\n")
    if bounds is not None:
        del lines[bounds[0]:bounds[1]]
    return "\n".join(ln.rstrip("\r") for ln in lines).rstrip()


# ------------------------------------------------------------- reading ----
class Unreadable(Exception):
    """A target that exists but is not a readable UTF-8 regular file: a refusal, never a crash or a later exit 7."""


def read_target(path: Path) -> str | None:
    """The target's text; None when nothing is there or it is a symlink (never followed; refused elsewhere). A directory or
    other non-file, or text that is not UTF-8, raises ``Unreadable``."""
    if path.is_symlink() or not path.exists():
        return None
    if not path.is_file():
        raise Unreadable(f"{path} is not a regular file")
    try:
        return read_exact(path)
    except (PortfolioError, OSError) as e:
        raise Unreadable(f"{path} cannot be read as UTF-8 text: {e}") from None


def current_text(path: Path, texts: Texts | None) -> str | None:
    """The text this path will have before our edit: a working set's pending text when it holds one, else the disk."""
    if texts is not None and path in texts:
        return texts[path]
    return read_target(path)


def carries_key(d: PromotionDiff, texts: Texts | None = None) -> bool:
    """The target already holds this lesson: its key comment, or a memory file whose ``lesson_key`` is the key."""
    if not d.key or d.path == Path() or d.path.is_symlink():
        return False
    try:
        text = current_text(d.path, texts)
    except Unreadable:
        return False
    if text is None:
        return False
    return memory_key_of(text) == d.key if d.kind == "memory" else key_comment(d.key) in text


# ----------------------------------------------------------------- diffs ----
def _refused(kind: str, reason: str, path: Path = Path(), key: str = "", heading: str = "") -> PromotionDiff:
    return PromotionDiff(kind, path, heading, "", key, False, False, reason)


def _marker_diff(cfg: Config, lesson: LessonInfo, kind: str, path: Path, heading: str) -> PromotionDiff:
    key = promotion_key(lesson.name, path, cfg.vault)
    try:
        text = read_target(path)
    except Unreadable as e:
        return _refused(kind, str(e), path, key, heading)
    return PromotionDiff(kind, path, heading, bullet(lesson.rule, key, vault=kind in ("project", "vault-agents")), key,
                         text is None and not path.is_symlink(), text is None or section_bounds(text, heading) is None, None)


def _project_page(cfg: Config, name: str, index: NoteIndex | None) -> Page:
    """The lesson's project or program page: from ``index`` when it covers the projects dir (a render resolves many), else a scan."""
    if index is not None and cfg.projects_dir in index.dirs:
        hits = [e for e in index.entries if e.note_dir == cfg.projects_dir and e.path.stem == name and e.note_type in PAGE_TYPES]
        if len(hits) == 1:
            return Page.read(hits[0].path)
    return find_page(cfg, name)


def promotion_diffs(cfg: Config, lesson: LessonInfo, index: NoteIndex | None = None) -> list[PromotionDiff]:
    """One diff per target file of ``lesson.promote_to`` (one per distinct repo for ``repo-agents``); a lesson with no usable
    target returns one diff whose ``refusal`` says why. Built from the lesson, the project page and the target files' text:
    no git and no ``PROJECT.md`` (those are ``live_refusals``, at apply). Writes nothing and never raises for a malformed page."""
    kind = lesson.promote_to
    if kind not in PROMOTE_TARGETS:
        return [_refused(kind, f"promote_to {kind!r} is not one of {', '.join(PROMOTE_TARGETS)}" if kind else "lesson has no promote_to")]
    bad = name_refusal(lesson.name) or rule_refusal(lesson.rule)
    if bad:
        return [_refused(kind, bad)]
    if kind == "vault-agents":
        d = _marker_diff(cfg, lesson, kind, cfg.vault / VAULT_AGENTS, cfg.lessons.vault_heading)
        return [replace(d, refusal=d.refusal or file_refusal(cfg, d))]
    if kind == "memory":
        return [_memory_diff(cfg, lesson)]
    if not lesson.project:
        return [_refused(kind, "lesson has no project")]
    try:
        page = _project_page(cfg, lesson.project, index)
        is_program = page.get("type") == "program"
        entries = [] if kind == "project" or is_program else page.get_list("repos")
    except (PortfolioError, OSError) as e:
        return [_refused(kind, f"project [[{lesson.project}]] cannot be read: {e}")]
    if kind == "project":
        d = _marker_diff(cfg, lesson, kind, page.path, cfg.lessons.page_heading)
        return [replace(d, refusal=d.refusal or file_refusal(cfg, d))]
    if is_program:
        return [_refused(kind, "program has no repos")]
    entries = [e for e in entries if e.strip() not in ("", "~", "null", "Null", "NULL")]
    if not entries:
        return [_refused(kind, "project has no repos")]
    out: list[PromotionDiff] = []
    seen: set[Path] = set()
    for entry in entries:
        d = _repo_diff(cfg, lesson, entry)
        if d.path != Path():
            if d.path in seen:
                continue   # one repo listed twice (two spellings, a symlink): one target
            seen.add(d.path)
        out.append(d)
    return out


def _memory_diff(cfg: Config, lesson: LessonInfo) -> PromotionDiff:
    if not cfg.lessons.memory_dir:
        return _refused("memory", "no memory_dir configured")
    if not memory_slug(lesson.name):
        return _refused("memory", f"lesson name {lesson.name!r} gives no memory file name")
    path = Path(cfg.lessons.memory_dir) / memory_file_name(lesson)
    key = promotion_key(lesson.name, path, cfg.vault)
    d = PromotionDiff("memory", path, "", memory_body(lesson, key), key, not path.exists() and not path.is_symlink(), False, None)
    return replace(d, refusal=file_refusal(cfg, d))


def _repo_diff(cfg: Config, lesson: LessonInfo, entry: str) -> PromotionDiff:
    kind, heading = "repo-agents", cfg.lessons.repo_heading
    repo = resolve_repo(entry)
    if repo is None:
        return _refused(kind, f"public repo or visibility unknown: {entry}")   # a bare name is a label for a public repo
    if not repo.is_absolute():
        return _refused(kind, f"relative repo path: {entry}")
    if not repo.is_dir():
        return _refused(kind, f"{entry} not found")
    return _marker_diff(cfg, lesson, kind, repo.resolve() / VAULT_AGENTS, heading)


# ---------------------------------------------------------------- refusals ----
def undo_location(cfg: Config, d: PromotionDiff) -> Path | None:
    return Path(cfg.lessons.undo_dir) / d.key if d.kind == "memory" and cfg.lessons.undo_dir and d.key else None


def file_refusal(cfg: Config, d: PromotionDiff, texts: Texts | None = None) -> str | None:
    """Refusals that read only the target files (never git, never ``PROJECT.md``): symlinks, non-files, unreadable text, a
    missing vault file, the vault cap (counted on the pending text), a memory file that is another lesson's, an unsafe undo
    location. A repo target's symlink is ``live_refusals``' second step instead."""
    if d.path == Path():
        return None
    try:
        text = current_text(d.path, texts)
    except Unreadable as e:
        return str(e)
    if d.kind == "project":
        return f"{d.path.name} is a symlink" if d.path.is_symlink() else None
    if d.kind == "vault-agents":
        if d.path.is_symlink():
            return f"{VAULT_AGENTS} at the vault root is a symlink"
        if text is None:
            return f"no {VAULT_AGENTS} at the vault root"
        n = len(section_bullets(text, d.heading))
        if key_comment(d.key) not in text and n >= cfg.lessons.vault_max:
            return f"vault {VAULT_AGENTS} already holds {n} lessons (lessons.vault_max {cfg.lessons.vault_max})"
        return None
    if d.kind == "memory":
        try:   # checked again here: the config was loaded before the run, the directory may have moved under it since
            _absolute_dir("lessons.memory_dir", cfg.lessons.memory_dir)
            _absolute_dir("lessons.undo_dir", cfg.lessons.undo_dir)
        except PortfolioError as e:
            return str(e)
        undo = undo_location(cfg, d)
        if undo is None:
            return "no undo_dir configured"
        if undo.is_symlink() or (undo.exists() and not undo.is_dir()):
            return f"{undo} is a symlink or not a directory"
        for p in (d.path, d.path.parent / MEMORY_INDEX, undo / MEMORY_INDEX):
            if p.is_symlink():
                return f"{p} is a symlink"
        try:
            current_text(d.path.parent / MEMORY_INDEX, texts)
            read_target(undo / MEMORY_INDEX)
        except Unreadable as e:
            return str(e)
        if text is not None and memory_key_of(text) != d.key:
            return "memory file exists"
    return None


def _git(repo: Path, *args: str, text: bool = True) -> subprocess.CompletedProcess:
    try:
        # no GIT_LITERAL_PATHSPECS: check-ignore refuses it, and the one path given is the literal name AGENTS.md
        return subprocess.run(["git", "-C", str(repo), *args], env=scrubbed_git_env(), check=False,
                              capture_output=True, text=text, timeout=GIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise PortfolioError(6, f"git {' '.join(args)} in {repo} did not finish in {GIT_TIMEOUT} s")
    except FileNotFoundError:
        raise PortfolioError(6, "git is not installed or not on PATH")


def default_branch(repo: Path, current: str) -> str | None:
    """``origin/HEAD``'s branch (the full ref, so a local branch named ``origin/x`` cannot shadow it); else ``main``, else
    ``master``, whichever exists (or is the unborn current branch)."""
    r = _git(repo, "symbolic-ref", "-q", "refs/remotes/origin/HEAD")
    prefix = "refs/remotes/origin/"
    if r.returncode == 0 and r.stdout.strip().startswith(prefix):
        return r.stdout.strip()[len(prefix):]
    for name in ("main", "master"):
        if _git(repo, "show-ref", "--verify", "-q", f"refs/heads/{name}").returncode == 0:
            return name
    return current if current in ("main", "master") else None


def _contract(repo: Path) -> Page | None:
    f = repo / "PROJECT.md"
    try:
        return Page.read(f) if f.is_file() else None
    except (PortfolioError, OSError):
        return None


def _visibility_refusal(cfg: Config, repo: Path) -> str | None:
    contract = _contract(repo)
    try:
        visibility = (contract.get("visibility") or "") if contract is not None else ""
    except PortfolioError:
        visibility = ""
    return f"public repo or visibility unknown: {repo}" if is_public_repo(cfg, repo) or visibility != "private" else None


def _contract_refusal(repo: Path, page_name: str) -> str | None:
    f = repo / "PROJECT.md"
    contract = _contract(repo)
    try:
        named = [parse_link_target(v) for v in contract.get_list("vault_pages")] if contract is not None else []
    except PortfolioError:
        named = []
    if f.is_symlink() or f.resolve().parent != repo or page_name not in named:
        return f"{repo} does not name the page"
    return None


def _branch_refusal(repo: Path) -> str | None:
    top = _git(repo, "rev-parse", "--show-toplevel")
    if top.returncode != 0 or Path(top.stdout.strip()).resolve() != repo:
        return f"{repo} is not its own git work tree"
    head = _git(repo, "symbolic-ref", "--short", "-q", "HEAD")
    branch = head.stdout.strip() if head.returncode == 0 else ""
    if not branch:
        return f"{repo} is on a detached HEAD"
    want = default_branch(repo, branch)
    if want is None:
        return f"{repo} has no default branch (no origin/HEAD, main or master)"
    return f"{repo} is on branch {branch}" if branch != want else None


def _dirty_refusal(repo: Path, heading: str) -> str | None:
    """``AGENTS.md`` is spelled exactly so on disk; nothing about it is staged, deleted or unmerged; a worktree change may only
    touch the managed section, and never drop a lesson that is committed there."""
    try:
        odd = sorted(n for n in os.listdir(repo) if n.casefold() == VAULT_AGENTS.casefold() and n != VAULT_AGENTS)
    except OSError as e:
        return f"{repo} cannot be listed: {e}"
    if odd:
        return f"{repo} has {odd[0]}, not {VAULT_AGENTS}"
    st = _git(repo, "status", "--porcelain=v1", "-uall", "--", VAULT_AGENTS)
    if st.returncode != 0:
        return f"{repo}: git status failed: {st.stderr.strip()}"
    modified = False
    for row in st.stdout.splitlines():
        xy = row[:2]
        if xy == "??":
            continue   # untracked: an earlier lesson created the file and it is not committed yet
        if "D" in xy or "U" in xy or xy == "AA":
            return "AGENTS.md is deleted or unmerged"
        if xy[0] != " ":
            return "AGENTS.md has staged changes"
        modified = True
    if not modified:
        return None
    shown = _git(repo, "show", f"HEAD:{VAULT_AGENTS}", text=False)
    try:
        committed = shown.stdout.decode("utf-8") if shown.returncode == 0 else ""
    except UnicodeDecodeError:
        return "HEAD:AGENTS.md is not UTF-8 text"
    try:
        current = read_target(repo / VAULT_AGENTS) or ""
    except Unreadable as e:
        return str(e)
    if strip_section(committed, heading) != strip_section(current, heading):
        return "AGENTS.md has uncommitted changes"
    kept = {ln.rstrip("\r") for ln in current.split("\n")}
    clines = committed.split("\n")
    if any(clines[i].rstrip("\r") not in kept for i in section_bullets(committed, heading)):
        return "AGENTS.md has uncommitted changes (a committed lesson was removed)"
    return None


def global_excludes_file() -> str | None:
    """The user's ``core.excludesFile`` from their own global git config, which the scrubbed environment hides. Read with the
    user's environment: ``git config`` runs no hook and no fsmonitor."""
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_CONFIG_PARAMETERS")}
    try:
        r = subprocess.run(["git", "config", "--global", "--type=path", "--get", "core.excludesFile"], env=env, check=False,
                           capture_output=True, text=True, timeout=GIT_TIMEOUT)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None
    path = r.stdout.strip()
    return path if r.returncode == 0 and path else None


def _ignored_refusal(repo: Path) -> str | None:
    """``AGENTS.md`` is ignored: by the repo's rules, its own ``core.excludesFile`` or, when it sets none, the user's global one."""
    local = _git(repo, "config", "--local", "--get", "core.excludesFile").returncode == 0
    excludes = None if local else global_excludes_file()
    pre = ("-c", f"core.excludesFile={excludes}") if excludes else ()
    ignored = _git(repo, *pre, "check-ignore", "-q", "--", VAULT_AGENTS).returncode == 0
    return f"AGENTS.md is ignored by git in {repo}" if ignored else None


def live_refusals(cfg: Config, lesson: LessonInfo, diffs: list[PromotionDiff], texts: Texts | None = None) -> str | None:
    """The first reason the diffs cannot land now, or None. Every diff's own refusal and file checks first (against ``texts``,
    the pending edits, when given); then the repos, one step at a time across all of them: public or unknown visibility,
    symlink, the ``PROJECT.md`` contract, branch, dirty file, ignored file. A repo that already carries the key is still checked
    for visibility and contract (it is recorded in ``promoted_to``); its git state is not, since nothing is written to it."""
    for d in diffs:
        reason = d.refusal or file_refusal(cfg, d, texts)
        if reason:
            return reason
    repos = [(d.path.parent, carries_key(d, texts)) for d in diffs if d.kind == "repo-agents"]
    heading = cfg.lessons.repo_heading
    steps: list[tuple[bool, Callable[[Path], str | None]]] = [
        (True, lambda r: _visibility_refusal(cfg, r)),
        (False, lambda r: f"{r / VAULT_AGENTS} is a symlink" if (r / VAULT_AGENTS).is_symlink() else None),
        (True, lambda r: _contract_refusal(r, lesson.project)),
        (False, _branch_refusal),
        (False, lambda r: _dirty_refusal(r, heading)),
        (False, _ignored_refusal),
    ]
    for on_heal, step in steps:
        for repo, present in repos:
            if present and not on_heal:
                continue
            reason = step(repo)
            if reason:
                return reason
    return None


# ------------------------------------------------------------------ plan ----
def target_label(d: PromotionDiff) -> str:
    """Where a lesson went, as ``promoted_to`` and the daily line say it: the page as a wikilink, a vault path, or an absolute path."""
    if d.kind == "project":
        return f"[[{d.path.stem}]]"
    return VAULT_AGENTS if d.kind == "vault-agents" else str(d.path)


def promotion_record(cfg: Config, diffs: list[PromotionDiff], changes: list[Change] | None = None) -> dict:
    """The ledger fields of one promotion: every target path and, for a memory target whose undo copy is among ``changes``
    (written by this promotion, never an older copy), its location."""
    out: dict = {"targets": [str(d.path) for d in diffs if d.refusal is None]}
    written = {c.path for c in changes or []}
    undo = {str(d.path): str(u) for d in diffs
            if d.refusal is None and (u := undo_location(cfg, d)) is not None and u / MEMORY_INDEX in written}
    if undo:
        out["undo"] = undo
    return out


def _index_changes(cfg: Config, lesson: LessonInfo, d: PromotionDiff, texts: Texts) -> list[tuple[Path, str]]:
    """The ``MEMORY.md`` index line (when it is missing) and, the first time only, the undo copy of the index it changes."""
    index_path = d.path.parent / MEMORY_INDEX
    index_before = current_text(index_path, texts)
    if index_before is not None and f"]({memory_file_name(lesson)})" in index_before:
        return []
    line = memory_index_line(lesson)
    if index_before:
        eol = detect_eol(index_before)
        index_after = index_before + ("" if index_before.endswith("\n") else eol) + line + eol
    else:
        index_after = line + "\n"
    out = [(index_path, index_after)]
    undo = undo_location(cfg, d)
    if index_before is not None and undo is not None:
        copy_path = undo / MEMORY_INDEX
        if copy_path not in texts and current_text(copy_path, texts) is None:
            out.append((copy_path, index_before))   # the first copy is the undo; a heal never overwrites it
    return out


def _target_changes(cfg: Config, lesson: LessonInfo, d: PromotionDiff, texts: Texts) -> list[tuple[Path, str]]:
    """(path, after) for one target that does not carry the key yet, written over its pending text."""
    if d.kind == "memory":
        return [(d.path, d.line), *_index_changes(cfg, lesson, d, texts)]
    before = current_text(d.path, texts)
    anchor = {"project": cfg.history_heading, "vault-agents": cfg.lessons.vault_before}.get(d.kind, "")
    if d.kind == "project" and Page.parse(d.path, before or "").get("type") == "program":
        anchor = ""   # a program page gets the section at its end
    return [(d.path, append_under(before or "", d.heading, d.line, anchor))]


def _keyed(diffs: list[PromotionDiff]) -> list[tuple[str, str, str]]:
    return [(d.kind, str(d.path), d.line) for d in diffs]


def plan_promotion(cfg: Config, lesson: LessonInfo, diffs: list[PromotionDiff], today: str, by: str,
                   ws: WorkingSet | None = None, index: NoteIndex | None = None) -> tuple[list[Change], str]:
    """The changes that land ``diffs`` (targets, the lesson's status, promoted_to and history row, the daily line) and the result
    word: ``applied``, or ``already so`` when every target already carries the key (the heal: the status changes, and a memory
    index line that went missing, still come back).

    ``ws`` may already hold other edits (another promotion, a transition): every read goes through its pending text, and the
    vault cap counts it. A lesson already ``promoted`` is exit 3. Exit 10, with nothing planned for any target: a lesson that
    is not ``approved``, a rule edited since the diff, targets that differ from ``diffs``, or any refusal. On any error the
    working set is left exactly as it was.
    """
    wset: WorkingSet = ws if ws is not None else WorkingSet(cfg, today)
    lesson_path = cfg.vault / lesson.path
    try:
        text = current_text(lesson_path, wset.texts)
        if text is None:
            raise PortfolioError(2, "no such file")
        page = Page.parse(lesson_path, text)
        status = (page.get("status") or "").strip()
        disk_rule = page.get("rule") or ""
    except (PortfolioError, OSError, Unreadable) as e:
        raise PortfolioError(10, f"lesson [[{lesson.name}]] cannot be read at {lesson.path}: {e}") from None
    if status == "promoted":
        raise PortfolioError(3, f"{page.basename}: already promoted")
    if status != "approved":
        raise PortfolioError(10, f"lesson is {status or 'without status'}")
    if rule8(disk_rule) != rule8(lesson.rule):
        raise PortfolioError(10, "rule changed since the diff")
    for d in diffs:
        if d.refusal:
            raise PortfolioError(10, d.refusal)
    fresh = promotion_diffs(cfg, lesson, index)
    if _keyed(fresh) != _keyed(diffs):
        raise PortfolioError(10, "targets changed since the diff")
    reason = live_refusals(cfg, lesson, fresh, wset.texts)
    if reason:
        raise PortfolioError(10, reason)
    overlay: dict[Path, str] = dict(wset.texts)   # this promotion's edits on top of the set's, staged into the set only at the end
    staged: dict[Path, str] = {}
    disk: dict[Path, str | None] = {}
    written = 0
    try:
        for d in fresh:
            if carries_key(d, overlay):
                planned = _index_changes(cfg, lesson, d, overlay) if d.kind == "memory" else []
            else:
                planned = _target_changes(cfg, lesson, d, overlay)
                written += 1
            for p, after in planned:
                if p not in wset.befores and p not in disk:
                    disk[p] = read_target(p)
                overlay[p] = staged[p] = after
    except Unreadable as e:
        raise PortfolioError(10, str(e)) from None
    word = "applied" if written else "already so"
    labels = [target_label(d) for d in fresh]
    h = rule8(lesson.rule)
    why = f"apply {h}" if written else f"apply {h} (healed: the target already carried the key)"
    saved = {k: (copy.copy(v) if isinstance(v, (dict, list, set)) else v) for k, v in vars(wset).items()}
    try:
        transition_note(cfg, page.basename, "promoted", why, by, today, wset, promoted_to="; ".join(labels), path=page.path)
        for p, after in staged.items():
            wset.befores.setdefault(p, disk.get(p))
            wset.texts[p] = after
        wset.daily_lines[-1] = (f"- project-portfolio | [[{escape_cell(page.basename)}]] | lesson promoted → {escape_cell(fresh[0].kind)}: "
                                f"{escape_cell('; '.join(labels))} | {escape_cell(why)} | {escape_cell(by)}")
        wset.commands[-1] = COMMAND
        return wset.plan().changes, word
    except BaseException:
        wset.__dict__.update(saved)   # nothing of this promotion stays in the set
        raise


def recheck(cfg: Config, lesson: LessonInfo, diffs: list[PromotionDiff], healed: set[Path]) -> Callable[[], None]:
    """Everything ``plan_promotion`` checked, again, for ``run_plan`` to call under the mirror lock just before the write: the
    targets are re-derived (a ``repos:`` edit since the plan is refused), a healed target must still carry the key (it is not
    in the change set, so nothing else would notice), then the live refusals."""
    def check() -> None:
        fresh = promotion_diffs(cfg, lesson)
        if _keyed(fresh) != _keyed(diffs):
            raise PortfolioError(10, "targets changed since the diff")
        for d in fresh:
            if d.path in healed and not carries_key(d):
                raise PortfolioError(10, f"{d.path} no longer carries the lesson's key")
        reason = live_refusals(cfg, lesson, fresh)
        if reason:
            raise PortfolioError(10, reason)
    return check


# ------------------------------------------------------------------- CLI ----
def _diff_json(d: PromotionDiff) -> dict:
    out = asdict(d)
    out["path"] = "" if d.path == Path() else str(d.path)
    return out


def run_promote_lesson(cfg: Config, args, today: str, git_dir: Path | None, out: TextIO) -> int:
    """``portfolio.py promote-lesson <lesson> [--target T] [--apply] [--by B] [--json]``: exit 0 printed or applied, 3 already
    so, 10 not applied (reason on stderr and in ``--json``), 2 bad lesson or target. With ``--json`` every outcome, an error
    included, is one JSON object on stdout."""
    report: dict = {"lesson": args.page, "apply": bool(args.apply)}
    diffs: list[PromotionDiff] = []
    changes: list[Change] = []

    def emit(code: int, result: str, reason: str = "") -> int:
        if args.json:
            report.update(result=result, code=code, diffs=[_diff_json(d) for d in diffs], **promotion_record(cfg, diffs, changes))
            if reason:
                report["reason"] = reason
            out.write(json.dumps(report, ensure_ascii=False, sort_keys=True) + "\n")
        return code

    try:
        return _promote(cfg, args, today, git_dir, out, report, diffs, changes, emit)
    except PortfolioError as e:
        changes.clear()   # nothing was written
        if e.code in (3, 10):
            print(f"portfolio: {'not applied' if e.code == 10 else 'already so'}: {e}", file=sys.stderr)
            return emit(e.code, "not applied" if e.code == 10 else "already so", str(e))
        emit(e.code, "error", str(e))
        raise
    except OSError as e:
        changes.clear()
        emit(4, "error", f"file error: {e}")
        raise
    except Exception as e:
        changes.clear()
        emit(9, "error", f"unexpected failure: {e}")
        raise


def _promote(cfg: Config, args, today: str, git_dir: Path | None, out: TextIO, report: dict, diffs: list[PromotionDiff],
             changes: list[Change], emit: Callable[..., int]) -> int:
    from portfolio_weekly import (
        lesson_from_page,  # imported here: portfolio_weekly will import this module for the report
    )

    hygiene: list[str] = []
    lesson = lesson_from_page(cfg, find_note(cfg, args.page, ("lesson",)), hygiene)
    report.update(lesson=lesson.name, rule8=rule8(lesson.rule))
    if hygiene:
        raise PortfolioError(2, "; ".join(hygiene))
    if lesson.promote_to not in PROMOTE_TARGETS:
        raise PortfolioError(2, f"{lesson.name}: promote_to {lesson.promote_to!r} is not one of {', '.join(PROMOTE_TARGETS)}; "
                                f"approve it with: lesson [[{lesson.name}]] promote to <target>")
    if args.target is not None and args.target != lesson.promote_to:
        raise PortfolioError(2, f"--target {args.target} differs from the lesson's promote_to {lesson.promote_to}")
    diffs.extend(promotion_diffs(cfg, lesson))
    ws = WorkingSet(cfg, today)
    planned, word = plan_promotion(cfg, lesson, diffs, today, args.by, ws)
    changes.extend(planned)
    healed = {d.path for d in diffs if d.path not in {c.path for c in planned}}   # targets the plan found carrying the key
    code = 0 if word == "applied" else 3
    plan = ws.plan()
    if not args.apply:
        if not args.json:
            print_diffs(plan, out)
        print(f"dry-run: {word}; {len(planned)} file(s) would change; re-run with --apply", file=sys.stderr)
        return emit(code, "diff" if word == "applied" else word)
    tag = run_plan(cfg, plan, git_dir, True, io.StringIO() if args.json else out, check=recheck(cfg, lesson, diffs, healed))
    if tag:
        report["tag"] = tag
    print(f"result: {word}", file=sys.stderr)
    return emit(code, word)

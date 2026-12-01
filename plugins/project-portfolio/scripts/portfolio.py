#!/usr/bin/env python3
"""Scripted state transitions for a project portfolio kept as Markdown pages.

Every change of ``status``, ``milestone``, ``program`` or ``area`` on a project
page goes through this script, never through a hand edit, so that each one
leaves three records: the frontmatter key, a row in the page's status-history
table, and one line in the day's daily note. ``lint`` checks that the three
agree.

Dry-run is the default: the command prints a unified diff of every file it
would change and writes nothing. ``--apply`` takes the mirror's writer lock,
commits the touched files if they carry uncommitted edits, tags the mirror
``pre-<command>-<UTC stamp>`` (when ``vault.git_dir`` is configured), writes
every file atomically, then releases the lock.

Subcommands: set-status, set-milestone, set-program, set-area, archive, lint
(Phase 3), register (Phase 3).

All vault-specific values come from ``~/.mstack/project-portfolio/config.toml``
(override with ``--config``). The keys are listed in ``config.example.toml``
next to this plugin; a missing key stops the command.

Exit codes
  0  done (or dry-run printed)
  2  bad arguments, config or page (nothing written)
  3  no change needed
  4  vault, page or daily note not in a writable state (nothing written, or restored)
  5  mirror locked or git failure before any write
  9  unexpected failure
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import json
import os
import re
import subprocess
import sys
import tomllib
import traceback
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG = Path.home() / ".mstack" / "project-portfolio" / "config.toml"
REQUIRED_KEYS = {
    "vault": ["path", "git_dir", "projects_dir", "archived_dir", "daily_notes_dir",
              "daily_notes_heading", "register_page"],
    "pages": ["project_prefix", "program_prefix"],
    "vocab": ["statuses", "areas", "history_heading"],
}
PAGE_TYPES = ("project", "program")
BOM = "﻿"


class PortfolioError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- config ----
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

    @property
    def projects(self) -> Path:
        return self.vault / self.projects_dir

    @property
    def archived(self) -> Path:
        return self.vault / self.archived_dir


def load_config(path: Path) -> Config:
    if not path.is_file():
        raise PortfolioError(2, f"config not found: {path} (copy config.example.toml there and fill it in)")
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as e:
        raise PortfolioError(2, f"config is not valid TOML: {path}: {e}")
    for section, keys in REQUIRED_KEYS.items():
        if section not in data:
            raise PortfolioError(2, f"config lacks section [{section}]")
        for key in keys:
            if key not in data[section]:
                raise PortfolioError(2, f"config lacks {section}.{key}")
    v, p, voc = data["vault"], data["pages"], data["vocab"]
    for section, name, val in ([("vault", k, v[k]) for k in REQUIRED_KEYS["vault"]]
                               + [("pages", k, p[k]) for k in REQUIRED_KEYS["pages"]]
                               + [("vocab", "history_heading", voc["history_heading"])]):
        if not isinstance(val, str):
            raise PortfolioError(2, f"config {section}.{name} must be a string")
    for name, val in (("vault.daily_notes_heading", v["daily_notes_heading"]), ("vocab.history_heading", voc["history_heading"])):
        if not re.match(r"^#{1,6} \S", val):
            raise PortfolioError(2, f"config {name} must be a Markdown heading such as '## Notes', got {val!r}")
    vault = Path(v["path"]).expanduser()
    if not vault.is_dir():
        raise PortfolioError(4, f"vault.path is not a directory: {vault}")
    for name in ("statuses", "areas"):
        if not isinstance(voc[name], list) or not all(isinstance(x, str) and x for x in voc[name]):
            raise PortfolioError(2, f"vocab.{name} must be a list of non-empty strings")
    if "archived" not in voc["statuses"]:
        raise PortfolioError(2, "vocab.statuses must include 'archived' (used by the archive command)")
    return Config(vault, str(v["git_dir"]), v["projects_dir"], v["archived_dir"], v["daily_notes_dir"],
                  v["daily_notes_heading"], v["register_page"], p["project_prefix"], p["program_prefix"],
                  list(voc["statuses"]), list(voc["areas"]), voc["history_heading"])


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
    if re.search(r"[\x00-\x08\x0a-\x1f\x7f]", value):
        raise PortfolioError(2, f"{label} must not contain line breaks or control characters")


def format_yaml_scalar(value: str) -> str:
    """A double-quoted YAML string (JSON strings are valid YAML), so quotes, colons and 'yes' are safe."""
    return json.dumps(value, ensure_ascii=False)


def is_fence(line: str) -> bool:
    return line.lstrip().startswith(("```", "~~~"))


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
        if not lines or lines[0].rstrip("\r") != "---":
            raise PortfolioError(2, f"{path.name}: no frontmatter block")
        for i in range(1, len(lines)):
            if lines[i].rstrip("\r") == "---":
                return cls(path, text, eol, bom, 1, i, lines)
        raise PortfolioError(2, f"{path.name}: frontmatter never closes")

    @property
    def basename(self) -> str:
        return self.path.stem

    def _key_lines(self, key: str) -> list[int]:
        rx = re.compile(rf"^{re.escape(key)}:(\s|$)")
        return [i for i in range(self.fm_start, self.fm_end) if rx.match(self.lines[i].rstrip("\r"))]

    @staticmethod
    def _split_value(raw: str) -> tuple[str, str]:
        """'value   # comment' -> ('value', '   # comment'); a '#' inside quotes belongs to the value."""
        in_quote = ""
        for i, ch in enumerate(raw):
            if in_quote:
                if ch == in_quote:
                    in_quote = ""
            elif ch in "\"'":
                in_quote = ch
            elif ch == "#" and (i == 0 or raw[i - 1] in " \t"):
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
        value, _ = self._split_value(raw)
        nxt = self.lines[i + 1].rstrip("\r") if i + 1 < self.fm_end else ""
        if value in ("|", ">", "|-", ">-", "|+", ">+") or (value == "" and nxt.startswith((" ", "\t", "- "))):
            raise PortfolioError(2, f"{self.basename}: frontmatter key {key!r} is not a scalar (list or block value); this script only rewrites scalars")
        return _unquote(value)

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
        in_fence = False
        for i in range(self.fm_end + 1, len(self.lines)):
            line = self.lines[i].rstrip("\r")
            if is_fence(line):
                in_fence = not in_fence
            elif not in_fence and line == heading:
                return i
        return None

    def render(self) -> str:
        return self.bom + "\n".join(self.lines)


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
    return f'"[[{base}]]"'


def parse_link_target(value: str | None) -> str:
    """'[[Program - X]]' or '"[[Program - X]]"' -> 'Program - X'; anything else unchanged."""
    if value is None:
        return ""
    m = re.match(r'^"?\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]"?$', value.strip())
    return m.group(1).strip() if m else value.strip()


# --------------------------------------------------------- history table ----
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
        # after the title when the first non-blank body line is one, else right after the frontmatter
        at = page.fm_end + 1
        for i in range(page.fm_end + 1, len(page.lines)):
            if page.lines[i].strip() == "":
                continue
            if page.lines[i].startswith("# "):
                at = i + 1
            break
        block = ["", heading, "", HISTORY_HEADER, HISTORY_RULE, row]
        if at < len(page.lines) and page.lines[at].strip() != "":
            block.append("")
        page.lines[at:at] = crlf(block)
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
    if inner.endswith("|") and not inner.endswith("\\|"):
        inner = inner[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", inner)]


def newest_history_row(page: Page, heading: str, field_name: str | None = None) -> dict[str, str] | None:
    """The newest row (optionally the newest whose From or To names ``field_name``)."""
    idx = page.find_heading(heading)
    if idx is None:
        return None
    for raw in page.lines[idx + 1:]:
        line = raw.rstrip("\r")
        if line.startswith("## "):
            break
        if not line.strip().startswith("|") or _is_rule(line):
            continue
        cells = split_row(line)
        if len(cells) != 5 or cells[0] == "Date":
            continue
        row: dict[str, str] = dict(zip(("date", "from", "to", "reason", "by"), cells))
        if field_name is None or row["to"].startswith(field_name + ":") or row["from"].startswith(field_name + ":"):
            return row
    return None


def format_history_row(today: str, field_name: str, old: str, new: str, reason: str, by: str) -> str:
    def cell(s: str) -> str:
        return s.replace("|", "\\|")
    return f"| {today} | {cell(field_name)}: {cell(old or '—')} | {cell(field_name)}: {cell(new)} | {cell(reason)} | {cell(by)} |"


# ------------------------------------------------------------ daily note ----
def insert_daily_line(text: str, heading: str, line: str) -> str:
    """Insert ``line`` after the last list item (and its continuation lines) of the heading's block.

    The block ends at the next ``## `` heading. An item's continuation lines are the
    indented lines that follow it. With no items, the line goes after the last
    non-blank line of the block (an embed, say) with a blank line before it, or
    right after the heading when the block is empty.
    """
    cr = "\r" if detect_eol(text) == "\r\n" else ""
    lines = text.split("\n")
    try:
        start = next(i for i, ln in enumerate(lines) if ln.rstrip("\r") == heading)
    except StopIteration:
        raise PortfolioError(4, f"daily note has no '{heading}' block; add it before applying")
    level = len(heading) - len(heading.lstrip("#"))
    end = len(lines)
    for i in range(start + 1, len(lines)):
        m = re.match(r"^(#{1,6}) ", lines[i])
        if m and len(m.group(1)) <= level:
            end = i
            break
    last_item = None
    for i in range(start + 1, end):
        if lines[i].startswith("- "):
            last_item = i
    if last_item is not None:
        at = last_item + 1
        while at < end and lines[at].rstrip("\r") != "" and lines[at][0] in " \t":
            at += 1
        lines.insert(at, line + cr)
        return "\n".join(lines)
    last_content = None
    for i in range(start + 1, end):
        s = lines[i].rstrip("\r").strip()
        if s and s != "---":
            last_content = i
    at = (last_content + 1) if last_content is not None else (start + 1)
    lines[at:at] = [cr, line + cr]
    return "\n".join(lines)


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

    def __enter__(self) -> MirrorLock:
        self._take()
        return self

    def __exit__(self, *_exc) -> None:
        if self.held:
            for op in ((self.lock / "owner").unlink, self.lock.rmdir):
                try:
                    op()
                except OSError:
                    pass
            self.held = False

    def _take(self) -> None:
        try:
            self.lock.mkdir()
        except FileExistsError:
            owner_file = self.lock / "owner"
            owner = owner_file.read_text().strip() if owner_file.is_file() else ""
            age = dt.datetime.now().timestamp() - self.lock.stat().st_mtime
            if owner and _pid_alive(owner) and age < 3600:
                raise PortfolioError(5, f"mirror locked by pid {owner} ({self.lock}); try again in a minute")
            if not owner and age < 300:
                raise PortfolioError(5, f"mirror lock is being taken by another writer ({self.lock}); try again in a minute")
            try:
                if owner_file.exists():
                    owner_file.unlink()
                self.lock.rmdir()
            except OSError as e:
                raise PortfolioError(5, f"stale mirror lock at {self.lock} could not be removed ({e}); remove it by hand")
            try:
                self.lock.mkdir()
            except FileExistsError:
                raise PortfolioError(5, "mirror lock taken by another writer while clearing a stale one; try again")
        (self.lock / "owner").write_text(f"{os.getpid()}\n")
        self.held = True


def _pid_alive(pid: str) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True   # exists, belongs to another user
    except (ValueError, ProcessLookupError, OverflowError):
        return False


def run_git(git_dir: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_DIR=str(git_dir), GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_PARAMETERS="'core.hooksPath=/dev/null' 'tag.gpgSign=false' 'commit.gpgSign=false'")
    try:
        return subprocess.run(["git", *args], env=env, capture_output=True, text=True)
    except FileNotFoundError:
        raise PortfolioError(5, "git is not installed or not on PATH, and vault.git_dir is set")


def tag_mirror(cfg: Config, command: str, touched: list[Path]) -> str:
    """Commit the touched paths if they carry uncommitted edits, then tag HEAD. The caller holds the lock."""
    git_dir = Path(cfg.git_dir).expanduser()
    rel = [str(p.relative_to(cfg.vault)) for p in touched if p.exists()]
    if rel:
        r = run_git(git_dir, "status", "--porcelain", "--", *rel)
        if r.returncode != 0:
            raise PortfolioError(5, f"git status failed: {r.stderr.strip()}")
        if r.stdout.strip():
            r = run_git(git_dir, "add", "--", *rel)
            if r.returncode != 0:
                raise PortfolioError(5, f"git add failed: {r.stderr.strip()}")
            r = run_git(git_dir, "-c", "user.name=project-portfolio", "-c", "user.email=project-portfolio@localhost",
                        "commit", "-q", "-m", f"portfolio: snapshot before {command}", "--", *rel)
            if r.returncode != 0:
                raise PortfolioError(5, f"git commit of the current pages failed: {r.stderr.strip()}")
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for n in range(50):
        tag = f"pre-{command}-{stamp}" + (f"-{n}" if n else "")
        r = run_git(git_dir, "tag", tag, "HEAD")
        if r.returncode == 0:
            return tag
        if "already exists" not in r.stderr:
            raise PortfolioError(5, f"git tag {tag} failed: {r.stderr.strip()}")
    raise PortfolioError(5, "could not find a free tag name")


def validate_git_dir(cfg: Config) -> Path | None:
    if not cfg.git_dir:
        return None
    git_dir = Path(cfg.git_dir).expanduser()
    if not (git_dir / "HEAD").is_file():
        raise PortfolioError(5, f"vault.git_dir is not a git dir: {git_dir}")
    return git_dir


# ------------------------------------------------------------- commands ----
@dataclass
class Change:
    path: Path
    before: str
    after: str
    new_path: Path | None = None   # for moves

    def diff(self) -> str:
        a = self.before.splitlines(keepends=True)
        b = self.after.splitlines(keepends=True)
        return "".join(difflib.unified_diff(a, b, fromfile=str(self.path), tofile=str(self.new_path or self.path)))


def find_page(cfg: Config, name: str) -> Page:
    """Resolve a project or program page by basename (with or without prefix or .md) under the projects dir."""
    base = name.split("/")[-1]
    if base.endswith(".md"):
        base = base[:-3]
    candidates = {base, cfg.project_prefix + base, cfg.program_prefix + base}
    try:
        os.listdir(cfg.projects)
    except PermissionError:
        raise PortfolioError(4, f"cannot read {cfg.projects} (Full Disk Access missing, or wrong path)")
    except FileNotFoundError:
        raise PortfolioError(2, f"projects dir does not exist: {cfg.projects}")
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


def resolve_daily_note_path(cfg: Config, today: str) -> Path:
    return cfg.vault / cfg.daily_notes_dir / f"{today}.md"


def apply_transition(cfg: Config, page: Page, field_name: str, new: str, reason: str, by: str, today: str) -> tuple[str, str]:
    """Apply one owned-key change to the page in memory. Returns (old, new) as plain values."""
    if page.get("type") == "program" and field_name in ("status", "milestone"):
        raise PortfolioError(2, f"{page.basename}: program pages carry no {field_name}")
    old = page.get(field_name)
    old_cmp = parse_link_target(old) if field_name == "program" else (old or "")
    new_cmp = parse_link_target(new) if field_name == "program" else new
    if field_name == "program":
        target = find_page(cfg, new_cmp)
        if target.get("type") != "program":
            raise PortfolioError(2, f"{target.basename} is not a program page (type: program)")
        if target.path.resolve() == page.path.resolve():
            raise PortfolioError(2, f"{page.basename}: a page cannot be its own program")
        new_cmp = target.basename
    if old_cmp == new_cmp:
        raise PortfolioError(3, f"{page.basename}: {field_name} is already {new_cmp!r}")
    if field_name == "status":
        if new not in cfg.statuses:
            raise PortfolioError(2, f"status {new!r} not in vocab.statuses {cfg.statuses}")
        page.set("status", new)
        page.set("status_since", today)
    elif field_name == "area":
        if new not in cfg.areas:
            raise PortfolioError(2, f"area {new!r} not in vocab.areas {cfg.areas}")
        page.set("area", new)
    elif field_name == "program":
        page.set("program", format_wikilink(new_cmp))
    elif field_name == "milestone":
        page.set("milestone", format_yaml_scalar(new))
    else:
        raise PortfolioError(2, f"unknown field {field_name}")
    insert_history_row(page, cfg.history_heading, format_history_row(today, field_name, old_cmp, new_cmp, reason, by))
    return old_cmp, new_cmp


@dataclass
class Plan:
    changes: list[Change]
    daily_line: str          # without the tag suffix


def plan_changes(cfg: Config, args: argparse.Namespace, today: str) -> Plan:
    for label, val in (("--reason", args.reason), ("--by", args.by), ("value", getattr(args, "value", "") or "")):
        reject_control_chars(label, val)
        if label != "value" and not val.strip():
            raise PortfolioError(2, f"{label} must not be empty")
    page = find_page(cfg, args.page)
    before = page.text
    reason, by = args.reason, args.by
    if args.command == "set-status":
        if args.value == "archived":
            raise PortfolioError(2, "use the archive command for status archived; it also moves the page")
        field_name, value = "status", args.value
    elif args.command == "archive":
        field_name, value = "status", "archived"
    else:
        field_name, value = args.command.split("-", 1)[1], args.value
    outside_archive = cfg.archived.resolve() not in page.path.resolve().parents
    if args.command == "archive" and page.get("status") == "archived" and outside_archive:
        old = new = "archived"   # already archived in frontmatter: only the move is missing, no history row
        field_name = "moved"
    else:
        old, new = apply_transition(cfg, page, field_name, value, reason, by, today)
    new_path = None
    if args.command == "archive" and outside_archive:
        new_path = cfg.archived / page.path.name
        if new_path.exists():
            raise PortfolioError(2, f"{new_path} already exists")
    changes = [Change(page.path, before, page.render(), new_path)]
    dpath = resolve_daily_note_path(cfg, today)
    if not dpath.is_file():
        raise PortfolioError(4, f"daily note missing: {dpath}; create it from the template first")
    dtext = read_exact(dpath)
    esc = lambda v: v.replace("|", "\\|")  # noqa: E731
    line = f"- project-portfolio | [[{page.basename}]] | {field_name}: {esc(old or '—')} → {esc(new)} | {esc(reason)} | {esc(by)}"
    changes.append(Change(dpath, dtext, insert_daily_line(dtext, cfg.daily_notes_heading, line)))
    return Plan(changes, line)


def write_changes(changes: list[Change]) -> None:
    """Re-check every source file, stage all temp files, then replace them; on failure put everything back."""
    for c in changes:
        if read_exact(c.path) != c.before:
            raise PortfolioError(4, f"{c.path.name} changed since the plan was made; nothing written, re-run")
    staged: list[tuple[Path, Path]] = []
    try:
        for c in changes:
            target = c.new_path or c.path
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(f".{target.name}.portfolio-tmp")
            with tmp.open("w", encoding="utf-8", newline="") as fh:
                fh.write(c.after)
            staged.append((tmp, target))
    except OSError as e:
        for tmp, _ in staged:
            try:
                tmp.unlink()
            except OSError:
                pass
        raise PortfolioError(4, f"could not stage the write: {e}")
    done: list[Change] = []
    try:
        for c, (tmp, target) in zip(changes, staged):
            os.replace(tmp, target)
            done.append(c)
        for c in changes:
            if c.new_path is not None and c.new_path != c.path:
                c.path.unlink()
    except BaseException as e:   # an interrupt between two replaces must roll back too
        for tmp, _ in staged:
            try:
                tmp.unlink()
            except OSError:
                pass
        failed = _restore(done)
        if failed:
            raise PortfolioError(9, f"write failed ({e}) and these could not be restored: {', '.join(failed)}; restore them from the mirror tag")
        if isinstance(e, OSError):
            raise PortfolioError(4, f"write failed and the originals were restored: {e}")
        raise


def _restore(done: list[Change]) -> list[str]:
    """Put each written change back as it was, atomically; return the names that could not be restored."""
    failed = []
    for c in done:
        try:
            tmp = c.path.with_name(f".{c.path.name}.portfolio-restore")
            with tmp.open("w", encoding="utf-8", newline="") as fh:
                fh.write(c.before)
            os.replace(tmp, c.path)
            if c.new_path is not None and c.new_path != c.path and c.new_path.exists():
                c.new_path.unlink()
        except OSError:
            failed.append(c.path.name)
    return failed


def main(argv: list[str] | None = None) -> int:
    # The flags are accepted before or after the subcommand; SUPPRESS keeps a subparser
    # from overwriting a value given before it with its own default.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", type=Path, default=argparse.SUPPRESS, help=f"config file (default {DEFAULT_CONFIG})")
    common.add_argument("--apply", action="store_true", default=argparse.SUPPRESS, help="write the changes (default: print the diff only)")
    common.add_argument("--today", default=argparse.SUPPRESS, help="override the date (YYYY-MM-DD), for tests")
    ap = argparse.ArgumentParser(prog="portfolio", description=__doc__, parents=[common],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    for name, help_ in (("set-status", "change status (writes status_since too; use archive for archived)"),
                        ("set-milestone", "change the current milestone"),
                        ("set-program", "move the page under another program page"),
                        ("set-area", "change the area")):
        sp = sub.add_parser(name, help=help_, parents=[common])
        sp.add_argument("page", help="page basename, with or without the prefix")
        sp.add_argument("value")
        sp.add_argument("--reason", required=True)
        sp.add_argument("--by", default="user", help="user | weekly | triage | session:<name>")
    sp = sub.add_parser("archive", help="status archived and move the page to the archived folder", parents=[common])
    sp.add_argument("page")
    sp.add_argument("--reason", required=True)
    sp.add_argument("--by", default="user")
    for name in ("lint", "register"):
        sub.add_parser(name, help=f"{name} (Phase 3)", parents=[common])
    args = ap.parse_args(argv)
    for key, default in (("config", DEFAULT_CONFIG), ("apply", False), ("today", None)):
        if not hasattr(args, key):
            setattr(args, key, default)
    try:
        cfg = load_config(args.config)
        if args.command in ("lint", "register"):
            raise PortfolioError(2, f"{args.command} is not implemented yet (Phase 3)")
        today = args.today or dt.date.today().isoformat()
        try:
            if len(today) != 10:
                raise ValueError
            dt.date.fromisoformat(today)
        except ValueError:
            raise PortfolioError(2, f"--today must be a real date in YYYY-MM-DD form, got {today!r}")
        git_dir = validate_git_dir(cfg)
        plan = plan_changes(cfg, args, today)
        for c in plan.changes:
            sys.stdout.write(c.diff())
        if not args.apply:
            print(f"dry-run: {len(plan.changes)} file(s) would change; re-run with --apply", file=sys.stderr)
            return 0
        if git_dir is None:
            write_changes(plan.changes)
            print("applied; no mirror tag (vault.git_dir is empty)", file=sys.stderr)
            return 0
        with MirrorLock(git_dir):
            tag = tag_mirror(cfg, args.command, [c.path for c in plan.changes])
            print(f"restore point: tag {tag} on the mirror", file=sys.stderr)
            daily = plan.changes[-1]   # the daily line names the restore point, so it is finalised after tagging
            daily.after = insert_daily_line(daily.before, cfg.daily_notes_heading, f"{plan.daily_line} | tag {tag}")
            write_changes(plan.changes)
        print("applied", file=sys.stderr)
        return 0
    except PortfolioError as e:
        print(f"portfolio: {e}", file=sys.stderr)
        return e.code
    except OSError as e:
        print(f"portfolio: file error: {e}", file=sys.stderr)
        return 4
    except Exception:  # noqa: BLE001  (exit 9 is the documented catch-all)
        traceback.print_exc()
        print("portfolio: unexpected failure (exit 9)", file=sys.stderr)
        return 9


if __name__ == "__main__":
    sys.exit(main())

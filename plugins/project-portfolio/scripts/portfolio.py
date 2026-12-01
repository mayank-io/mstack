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
(checks every page; writes nothing; exit 1 on any ERROR) and register (writes the
generated register page; no tag, since a generated page needs no restore point).

All vault-specific values come from ``~/.mstack/project-portfolio/config.toml``
(override with ``--config``). The keys are listed in ``config.example.toml``
next to this plugin; a missing key stops the command.

Exit codes
  0  done (or dry-run printed, or lint clean)
  1  lint found at least one ERROR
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
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, NamedTuple

DEFAULT_CONFIG = Path.home() / ".mstack" / "project-portfolio" / "config.toml"
REQUIRED_KEYS = {
    "vault": ["path", "git_dir", "projects_dir", "archived_dir", "daily_notes_dir",
              "daily_notes_heading", "register_page"],
    "pages": ["project_prefix", "program_prefix"],
    "vocab": ["statuses", "areas", "history_heading", "inputs_heading"],
}
PAGE_TYPES = ("project", "program")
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
    inputs_heading: str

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
        probe = target if target.exists() else target.parent
        if probe.exists() and not probe.resolve().is_relative_to(root):
            raise PortfolioError(2, f"config vault.{name} resolves outside the vault (symlink?): {v[name]!r}")
    for name in ("statuses", "areas"):
        if not isinstance(voc[name], list) or not all(isinstance(x, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _./-]*", x) for x in voc[name]):
            raise PortfolioError(2, f"vocab.{name} must be a list of plain words (letters, digits, space, _ . / -), written unquoted into YAML")
    if "archived" not in voc["statuses"]:
        raise PortfolioError(2, "vocab.statuses must include 'archived' (used by the archive command)")
    return Config(vault, str(v["git_dir"]), v["projects_dir"], v["archived_dir"], v["daily_notes_dir"],
                  v["daily_notes_heading"], v["register_page"], p["project_prefix"], p["program_prefix"],
                  list(voc["statuses"]), list(voc["areas"]), voc["history_heading"], voc["inputs_heading"])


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
            close, depth, q, i = {"[": "]", "{": "}"}[raw[0]], 0, "", 0
            while i < len(raw):
                ch = raw[i]
                if q:
                    if ch == "\\" and q == "\"":
                        i += 1
                    elif ch == q:
                        q = ""
                elif ch in "\"'":
                    q = ch
                elif ch in "[{":
                    depth += 1
                elif ch in "]}":
                    depth -= 1
                    if depth == 0:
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
        raw, _ = self._split_value(raw)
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
    for ch in inner:
        if quote:
            buf += ch
            if escaped:
                escaped = False
            elif ch == "\\" and quote == "\"":
                escaped = True
            elif ch == quote:
                quote = ""
            continue
        if ch in "\"'":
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


def newest_history_row(page: Page, heading: str, field_name: str | None = None) -> dict[str, str] | None:
    """The newest row (optionally the newest whose From or To names ``field_name``)."""
    idx = page.find_heading(heading)
    if idx is None:
        return None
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
        row: dict[str, str] = dict(zip(("date", "from", "to", "reason", "by"), cells))
        if field_name is None or row["to"].startswith(field_name + ":") or row["from"].startswith(field_name + ":"):
            return row
    return None


def format_history_row(today: str, field_name: str, old: str, new: str, reason: str, by: str) -> str:
    cell = escape_cell
    return f"| {today} | {cell(field_name)}: {cell(old or '—')} | {cell(field_name)}: {cell(new)} | {cell(reason)} | {cell(by)} |"


# ------------------------------------------------------------ daily note ----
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
    if lines and lines[0].rstrip(" \t\r") == "---":   # skip a frontmatter block
        body_start = next((i + 1 for i in range(1, len(lines)) if lines[i].rstrip(" \t\r") == "---"), 0)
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
               GIT_CONFIG_PARAMETERS="'core.hooksPath=/dev/null' 'tag.gpgSign=false' 'commit.gpgSign=false' 'log.showSignature=false' 'gpg.program=/usr/bin/false' 'gpg.ssh.program=/usr/bin/false'")
    return env


def run_git(git_dir: Path, work_tree: Path, *args: str) -> subprocess.CompletedProcess:
    """Run git against the mirror with the vault as the work tree, from the vault, with inherited git state scrubbed."""
    env = scrubbed_git_env()
    env.update(GIT_DIR=str(git_dir), GIT_WORK_TREE=str(work_tree), GIT_LITERAL_PATHSPECS="1")
    try:
        return subprocess.run(["git", *args], env=env, cwd=str(work_tree), capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        raise PortfolioError(5, f"git {args[0] if args else ''} did not finish in 120 s")
    except FileNotFoundError:
        raise PortfolioError(5, "git is not installed or not on PATH, and vault.git_dir is set")


def tag_mirror(cfg: Config, command: str, touched: list[Path]) -> str:
    """Commit the touched paths if they carry uncommitted edits, then tag HEAD. The caller holds the lock."""
    git_dir = Path(cfg.git_dir).expanduser()
    rel = [str(p.relative_to(cfg.vault)) for p in touched if p.exists()]
    if rel:
        r = run_git(git_dir, cfg.vault, "status", "--porcelain", "-uall", "--", *rel)
        if r.returncode != 0:
            raise PortfolioError(5, f"git status failed: {r.stderr.strip()}")
        if r.stdout.strip():
            r = run_git(git_dir, cfg.vault, "add", "--", *rel)
            if r.returncode != 0:
                raise PortfolioError(5, f"git add failed: {r.stderr.strip()}")
            staged = run_git(git_dir, cfg.vault, "diff", "--cached", "--quiet", "--", *rel).returncode
            if staged == 0:
                return _tag_head(cfg, git_dir, command)   # staged then reverted: nothing new to snapshot
            r = run_git(git_dir, cfg.vault, "-c", "user.name=project-portfolio", "-c", "user.email=project-portfolio@localhost",
                        "commit", "-q", "-m", f"portfolio: snapshot before {command}", "--", *rel)
            if r.returncode != 0:
                raise PortfolioError(5, f"git commit of the current pages failed: {r.stderr.strip()}")
    return _tag_head(cfg, git_dir, command)


def _tag_head(cfg: Config, git_dir: Path, command: str) -> str:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for n in range(50):
        tag = f"pre-{command}-{stamp}" + (f"-{n}" if n else "")
        r = run_git(git_dir, cfg.vault, "tag", tag, "HEAD")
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


# ------------------------------------------------------------ inventory ----
class Finding(NamedTuple):
    level: Literal["ERROR", "WARN"]
    page: str
    check: str
    message: str

    def format(self) -> str:
        return f"{self.level} | {self.page} | {self.check} | {escape_cell(self.message)}"


def parse_date(value: str | None) -> dt.date | None:
    if not value or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


@dataclass
class RepoContract:
    name: str
    vault_pages: list[str]
    beads: str


_CONTRACT_CACHE: dict[tuple[Path, int], RepoContract] = {}


def read_repo_contract(repo: Path) -> RepoContract | None:
    """Parse ``PROJECT.md`` at the repo root; None when the repo has none. Raises PortfolioError when it is malformed.

    Cached per (path, mtime) so a repo shared by several pages is parsed once per run.
    """
    f = repo / "PROJECT.md"
    try:
        key = (f, f.stat().st_mtime_ns)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise PortfolioError(4, f"PROJECT.md in {repo} unreadable: {e}")
    if key not in _CONTRACT_CACHE:
        try:
            page = Page.read(f)
        except OSError as e:
            raise PortfolioError(4, f"PROJECT.md in {repo} unreadable: {e}")
        _CONTRACT_CACHE[key] = RepoContract(page.get("name") or "", [parse_link_target(v) for v in page.get_list("vault_pages")], page.get("beads") or "")
    return _CONTRACT_CACHE[key]


def ensure_projects_readable(cfg: Config) -> None:
    try:
        os.listdir(cfg.projects)
    except PermissionError:
        raise PortfolioError(4, f"cannot read {cfg.projects} (Full Disk Access missing, or wrong path)")
    except FileNotFoundError:
        raise PortfolioError(2, f"projects dir does not exist: {cfg.projects}")


def collect_pages(cfg: Config) -> tuple[list[Page], list[Finding]]:
    """Every project and program page under the projects dir, plus findings for pages that could not be read."""
    ensure_projects_readable(cfg)
    pages: list[Page] = []
    found: list[Finding] = []
    by_stem: dict[str, list[Path]] = {}
    for path in sorted(cfg.projects.rglob("*.md")):
        try:
            page = Page.read(path)
        except PortfolioError as e:
            if not isinstance(e, NoFrontmatter):   # notes without frontmatter are not portfolio pages
                found.append(Finding("ERROR", path.stem, "schema", str(e)))
            continue
        except OSError as e:
            found.append(Finding("ERROR", path.stem, "schema", f"unreadable: {e}"))
            continue
        try:
            ptype = page.get("type")
        except PortfolioError as e:
            found.append(Finding("ERROR", page.basename, "schema", str(e)))
            continue
        if ptype not in PAGE_TYPES:
            continue
        by_stem.setdefault(path.stem, []).append(path)
        pages.append(page)
    for stem, paths in by_stem.items():
        if len(paths) > 1:
            found.append(Finding("ERROR", stem, "duplicate", "duplicate basename: " + ", ".join(str(x.relative_to(cfg.vault)) for x in paths)))
    return pages, found


def index_pages(pages: list[Page]) -> tuple[dict[str, Page], set[str]]:
    by_name = {p.basename: p for p in pages}
    programs = {n for n, p in by_name.items() if p.get("type") == "program"}
    return by_name, programs


def resolve_repo(entry: str) -> Path | None:
    """A ``repos:`` entry that names a directory on this machine; bare names (public repos) are labels only.

    ``~``, ``null`` and the empty string are YAML nulls, not repos. A relative path with a slash is a
    probable typo and is returned as given so the caller can report it.
    """
    if entry in ("", "~", "null", "Null", "NULL"):
        return None
    p = Path(entry).expanduser()
    if p == Path.home():
        return None
    return p if p.is_absolute() or "/" in entry else None


# ------------------------------------------------------------------ lint ----
OWNED = ("status", "program", "area", "milestone")
PROGRAM_FORBIDDEN = ("status", "status_since", "milestone", "goal", "repos")


class PageReader:
    """Reads one page's keys once, turning malformed keys into findings instead of exceptions."""

    def __init__(self, page: Page, out: list[Finding]):
        self.page, self.out, self.bad = page, out, set()

    def scalar(self, key: str) -> str | None:
        try:
            return self.page.get(key)
        except PortfolioError as e:
            if key not in self.bad:
                self.bad.add(key)
                self.out.append(Finding("ERROR", self.page.basename, "schema", str(e)))
            return None

    def list(self, key: str) -> list[str]:
        try:
            return self.page.get_list(key)
        except PortfolioError as e:
            self.out.append(Finding("ERROR", self.page.basename, "schema", str(e)))
            return []


def recorded_value(page: Page, heading: str, field_name: str) -> str | None:
    """The value the newest history row records for ``field_name`` in its To cell; None when no row names it."""
    row = newest_history_row(page, heading, field_name)
    if row is None or not row["to"].startswith(field_name + ":"):
        return None
    return row["to"].split(":", 1)[1].strip()


def lint_vault(cfg: Config, git_dir: Path | None) -> list[Finding]:
    pages, out = collect_pages(cfg)
    by_name, programs = index_pages(pages)
    children_of: dict[str, int] = {n: 0 for n in programs}
    readers = {id(p): PageReader(p, out) for p in pages}
    reader_by_name = {p.basename: readers[id(p)] for p in pages}   # duplicates are already an ERROR; first wins here

    for page in pages:
        name, ptype, rd = page.basename, page.get("type"), readers[id(page)]
        if ptype == "project":
            lint_project(cfg, page, rd, out)
            for entry in rd.list("repos"):
                lint_repo(name, entry, programs, out)
        else:
            for key in PROGRAM_FORBIDDEN:
                if page.has(key):
                    out.append(Finding("ERROR", name, "program", f"program pages carry no {key}"))
            lint_area_and_history(cfg, page, rd, out, ("program", "area"))
        parent = parse_link_target(rd.scalar("program"))
        if parent:
            if parent not in by_name:
                out.append(Finding("ERROR", name, "program", f"program [[{parent}]] does not exist"))
            elif parent not in programs:
                out.append(Finding("ERROR", name, "program", f"program [[{parent}]] is not a program page"))
            else:
                if (rd.scalar("status") or "") != "archived":
                    children_of[parent] += 1
                own_area, parent_area = rd.scalar("area"), reader_by_name[parent].scalar("area")
                if own_area and parent_area and own_area != parent_area:
                    out.append(Finding("ERROR", name, "program", f"area {own_area!r} differs from program [[{parent}]] area {parent_area!r}"))
    for prog in sorted(programs):
        seen, cur = [], prog
        while cur and cur not in seen:
            seen.append(cur)
            nxt = by_name.get(cur)
            cur = parse_link_target(reader_by_name[cur].scalar("program")) if nxt is not None else ""
            if cur == prog:
                out.append(Finding("ERROR", prog, "program", "program cycle: " + " -> ".join(seen + [prog])))
                break
        n = children_of[prog]
        if n < 2:
            out.append(Finding("WARN", prog, "program", f"program with {n} active {'child' if n == 1 else 'children'} (leaves or nested programs)"))
    if git_dir is not None:
        r = run_git(git_dir, cfg.vault, "ls-files", "-z", "--cached", "--ignored", "--exclude-standard")
        if r.returncode != 0:
            out.append(Finding("ERROR", "-", "mirror", f"git ls-files failed: {r.stderr.strip()}"))
        else:
            n = len([x for x in r.stdout.split("\0") if x])
            if n:
                out.append(Finding("ERROR", "-", "mirror", f"tracked but ignored: {n} file(s) (git rm --cached them)"))
    return out


def lint_project(cfg: Config, page: Page, rd: PageReader, out: list[Finding]) -> None:
    name = page.basename
    status = rd.scalar("status")
    if status is None and not page.has("status"):
        out.append(Finding("ERROR", name, "schema", "status missing"))
    elif status is not None and status not in cfg.statuses:
        out.append(Finding("ERROR", name, "schema", f"status {status!r} not in vocab.statuses"))
    since = rd.scalar("status_since")
    if since is None and not page.has("status_since"):
        out.append(Finding("ERROR", name, "schema", "status_since missing"))
    elif since is not None and parse_date(since) is None:
        out.append(Finding("ERROR", name, "schema", f"status_since {since!r} is not a date"))
    lint_area_and_history(cfg, page, rd, out, OWNED)


def lint_area_and_history(cfg: Config, page: Page, rd: PageReader, out: list[Finding], fields: tuple[str, ...]) -> None:
    name = page.basename
    area = rd.scalar("area")
    if area is None and not page.has("area"):
        out.append(Finding("ERROR", name, "schema", "area missing"))
    elif area is not None and area not in cfg.areas:
        out.append(Finding("ERROR", name, "schema", f"area {area!r} not in vocab.areas"))
    for field_name in fields:
        value = rd.scalar(field_name)
        if value is None or (field_name == "milestone" and value == ""):
            continue
        value = parse_link_target(value) if field_name == "program" else value
        recorded = recorded_value(page, cfg.history_heading, field_name)
        if recorded is None:
            # status always comes from set-status, milestone from set-milestone; program and
            # area are set when the page is created, so a missing row for them is not a finding
            if field_name == "status":
                out.append(Finding("ERROR", name, "history", "no history row for status"))
            elif field_name == "milestone":
                out.append(Finding("WARN", name, "history", "no history row for milestone (set by hand?)"))
        elif recorded != value:
            out.append(Finding("ERROR", name, "history", f"{field_name} {value!r} disagrees with newest history row ({recorded!r})"))


def lint_repo(name: str, entry: str, programs: set[str], out: list[Finding]) -> None:
    repo = resolve_repo(entry)
    if repo is None:
        return
    if not repo.is_absolute():
        out.append(Finding("WARN", name, "repo", f"relative repo path (typo?): {entry}"))
        return
    if not repo.is_dir():
        out.append(Finding("WARN", name, "repo", f"repo path not found: {entry}"))
        return
    try:
        contract = read_repo_contract(repo)
    except PortfolioError as e:
        out.append(Finding("ERROR", name, "repo", f"PROJECT.md in {entry} is malformed: {e}"))
        return
    if contract is None:
        out.append(Finding("WARN", name, "repo", f"no PROJECT.md in {entry}"))
        return
    if not contract.name:
        out.append(Finding("ERROR", name, "repo", f"PROJECT.md in {entry} lacks name"))
    if not contract.vault_pages:
        out.append(Finding("ERROR", name, "repo", f"PROJECT.md in {entry} lacks vault_pages"))
    elif name not in contract.vault_pages:
        out.append(Finding("ERROR", name, "repo", f"PROJECT.md in {entry} does not list [[{name}]] in vault_pages"))
    for target in contract.vault_pages:
        if target in programs:
            out.append(Finding("ERROR", name, "repo", f"PROJECT.md in {entry} names [[{target}]]; vault_pages must name leaf pages"))


# -------------------------------------------------------------- register ----
REGISTER_HEADER = "| Area | Program | Project | Status | Page | Repos | Beads | Goal | Current milestone | Last touched | Revive when |"
UNCLASSIFIED = "unclassified"


@functools.lru_cache(maxsize=256)
def read_last_commit_date(repo: Path) -> dt.date | None:
    """Local date of the newest commit in ``repo`` itself; None for no git, no commits, or a subdirectory of another repo."""
    env = scrubbed_git_env()
    try:
        top = subprocess.run(["git", "-C", str(repo), "rev-parse", "--show-toplevel"], capture_output=True, text=True, env=env, timeout=10)
        if top.returncode != 0 or not _same_file(Path(top.stdout.strip()), repo):
            return None
        r = subprocess.run(["git", "-C", str(repo), "log", "-1", "--no-show-signature", "--format=%ct"], capture_output=True, text=True, env=env, timeout=10)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0 or not r.stdout.strip().isdigit():
        return None
    return dt.datetime.fromtimestamp(int(r.stdout.strip())).date()


def compute_last_touched(page: Page, repos: list[Path], inputs_heading: str) -> dt.date:
    """Newest (local date, like every other date the script writes) of the page's mtime, the newest commit across repos, and the last dated line under the inputs heading."""
    best = dt.datetime.fromtimestamp(page.path.stat().st_mtime).date()
    for repo in repos:
        d = read_last_commit_date(repo)
        if d and d > best:
            best = d
    idx = page.find_heading(inputs_heading)
    if idx is not None:
        level, fence = heading_level(inputs_heading), FenceTracker()
        for ln in page.lines[idx + 1:]:
            ln = ln.rstrip("\r")
            if fence.feed(ln):
                continue
            lvl = heading_level(ln)
            if lvl and lvl <= level:
                break
            m = re.match(r"^- (\d{4}-\d{2}-\d{2})\b", ln)
            d = parse_date(m.group(1)) if m else None
            if d and d > best:
                best = d
    return best


def render_register(cfg: Config, pages: list[Page], today: str, warnings: list[str]) -> str:
    by_name, programs = index_pages(pages)
    status_rank = {s: i for i, s in enumerate(cfg.statuses)}
    area_rank = {a: i for i, a in enumerate(cfg.areas)}
    title = Path(cfg.register_page).stem

    warned: set[tuple[str, str]] = set()

    def warn_once(page: Page, key: str, e: Exception) -> None:
        if (page.basename, key) not in warned:
            warned.add((page.basename, key))
            warnings.append(f"{page.basename}: {key} left empty ({e})")

    def read(page: Page, key: str) -> str:
        try:
            return page.get(key) or ""
        except PortfolioError as e:
            warn_once(page, key, e)
            return ""

    def read_list(page: Page, key: str) -> list[str]:
        try:
            return page.get_list(key)
        except PortfolioError as e:
            warn_once(page, key, e)
            return []

    def format_cell(v: str) -> str:
        return escape_cell(v).replace("\n", " ")

    def area_of(page: Page) -> str:
        return read(page, "area") or UNCLASSIFIED

    def format_row(page: Page, depth: int) -> str:
        repos_raw = read_list(page, "repos")
        repo_paths = [r for r in (resolve_repo(e) for e in repos_raw) if r is not None and r.is_absolute() and r.is_dir()]
        beads = ""
        for rp in repo_paths:
            try:
                c = read_repo_contract(rp)
            except PortfolioError as e:
                warnings.append(f"{page.basename}: {e}")
                continue
            if c and c.beads:
                beads = c.beads
                break
        prog = parse_link_target(read(page, "program"))
        name = format_cell(page.basename)
        indent = "↳ " * depth
        return "| " + " | ".join([
            format_cell(area_of(page)), f"[[{format_cell(prog)}]]" if prog else "", f"{indent}[[{name}]]",
            format_cell(read(page, "status")), f"[[{name}]]", format_cell(", ".join(Path(e).name for e in repos_raw if e)),
            format_cell(beads), format_cell(read(page, "goal")), format_cell(read(page, "milestone")),
            compute_last_touched(page, repo_paths, cfg.inputs_heading).isoformat(), format_cell(read(page, "revive_when")),
        ]) + " |"

    def program_row(page: Page, depth: int) -> str:
        name = format_cell(page.basename)
        parent = parse_link_target(read(page, "program"))
        return f"| {format_cell(area_of(page))} | {f'[[{format_cell(parent)}]]' if parent else ''} | {'↳ ' * depth}[[{name}]] | | [[{name}]] | | | | | | |"

    def sort_key_for_leaf(p: Page):
        return (status_rank.get(read(p, "status"), 99), p.basename)

    def render_tree(parent: str, in_area: list[Page], depth: int, seen: set[str]) -> list[str]:
        rows = []
        kids = [p for p in in_area if parse_link_target(read(p, "program")) == parent and p.basename not in seen]
        for prog in sorted((p for p in kids if p.basename in programs), key=lambda p: p.basename):
            seen.add(prog.basename)
            rows.append(program_row(prog, depth))
            rows += render_tree(prog.basename, in_area, depth + 1, seen)
        for leaf in sorted((p for p in kids if p.basename not in programs), key=sort_key_for_leaf):
            seen.add(leaf.basename)
            rows.append(format_row(leaf, depth))
        return rows

    body = []
    areas = sorted({area_of(p) for p in pages}, key=lambda a: (a == UNCLASSIFIED, area_rank.get(a, 99), a))
    for area in areas:
        body += [f"## {area}", "", REGISTER_HEADER, "|" + "---|" * 11]
        in_area = [p for p in pages if area_of(p) == area]
        seen: set[str] = set()
        roots = sorted((p for p in in_area if p.basename in programs and parse_link_target(read(p, "program")) not in {q.basename for q in in_area}),
                       key=lambda p: p.basename)
        for root in roots:
            seen.add(root.basename)
            body.append(program_row(root, 0))
            body += render_tree(root.basename, in_area, 1, seen)
        # programs whose parent chain never reaches a root (a cycle) are still listed, as roots
        for prog in sorted((p for p in in_area if p.basename in programs and p.basename not in seen), key=lambda p: p.basename):
            if prog.basename in seen:
                continue
            warnings.append(f"{prog.basename}: program cycle; listed as a root (run lint)")
            seen.add(prog.basename)
            body.append(program_row(prog, 0))
            body += render_tree(prog.basename, in_area, 1, seen)
        free = sorted((p for p in in_area if p.basename not in programs and p.basename not in seen), key=sort_key_for_leaf)
        body += [format_row(p, 0) for p in free]
        body.append("")
    head = ["---", "type: register", f"generated: {today}", "---", "", f"# {title}", "",
            f"Generated by `project-portfolio register` on {today} from page frontmatter, each repo's `PROJECT.md` and git (local dates). Do not edit; change the pages and re-run.", ""]
    return "\n".join(head + body)


def register_body(text: str) -> str:
    """The register text with its generation date removed, so unchanged tables compare equal across days."""
    return re.sub(r"^generated: .*$|^Generated by .*$", "", text.replace("\r\n", "\n"), flags=re.M)


def plan_register(cfg: Config, today: str, apply: bool, force: bool) -> tuple[Change | None, list[str]]:
    pages, found = collect_pages(cfg)
    notes = [f.format() for f in found]
    if apply and not force and any(f.level == "ERROR" for f in found):
        raise PortfolioError(2, "register --apply refused while pages are duplicated or unreadable:\n  " + "\n  ".join(notes) + "\nfix them or pass --force")
    target = cfg.vault / cfg.register_page
    before = read_exact(target) if target.is_file() else ""
    if before and not before.startswith("---\ntype: register\n") and not before.startswith("---\r\ntype: register\r\n"):
        raise PortfolioError(4, f"{cfg.register_page} exists but was not generated by register; move it aside first")
    after = render_register(cfg, pages, today, notes)
    if before and register_body(before) == register_body(after):
        return None, notes
    return Change(target, before, after), notes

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
    new = new.strip()
    old = page.get(field_name)
    old_cmp = parse_link_target(old) if field_name == "program" else (old or "")
    new_cmp = parse_link_target(new) if field_name == "program" else new
    if field_name == "program":
        target = find_page(cfg, new_cmp)
        if target.get("type") != "program":
            raise PortfolioError(2, f"{target.basename} is not a program page (type: program)")
        if target.path.resolve() == page.path.resolve():
            raise PortfolioError(2, f"{page.basename}: a page cannot be its own program")
        chain, cur = [target.basename], target
        while cur.has("program"):
            parent = parse_link_target(cur.get("program"))
            try:
                parent_page = find_page(cfg, parent) if parent else None
            except PortfolioError:
                break
            if parent_page is not None and parent_page.path.resolve() == page.path.resolve():
                raise PortfolioError(2, f"{page.basename}: setting program [[{target.basename}]] would create a program cycle ({' -> '.join([page.basename] + chain + [page.basename])})")
            if parent_page is None or parent_page.basename in chain:
                break
            chain.append(parent_page.basename)
            cur = parent_page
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
    if args.command == "archive" and page.get("type") == "program":
        raise PortfolioError(2, f"{page.basename}: program pages are not archived; archive or move their leaves and delete the program page by hand")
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
    esc = escape_cell
    line = f"- project-portfolio | [[{esc(page.basename)}]] | {field_name}: {esc(old or '—')} → {esc(new)} | {esc(reason)} | {esc(by)}"
    changes.append(Change(dpath, dtext, insert_daily_line(dtext, cfg.daily_notes_heading, line)))
    return Plan(changes, line)


def verify_unchanged(changes: list[Change]) -> None:
    for c in changes:
        current = read_exact(c.path) if c.path.exists() else ""
        if current != c.before:
            raise PortfolioError(4, f"{c.path.name} changed since the plan was made; nothing written, re-run")
        if c.new_path is not None and (c.new_path.exists() or c.new_path.is_symlink()):
            raise PortfolioError(4, f"{c.new_path} appeared since the plan was made; nothing written")


def write_changes(changes: list[Change]) -> None:
    """Re-check every source file, stage all temp files, then replace them; on failure put everything back."""
    verify_unchanged(changes)
    staged: list[tuple[Path, Path]] = []
    try:
        for c in changes:
            target = c.new_path or c.path
            target.parent.mkdir(parents=True, exist_ok=True)
            staged.append((stage_text(target, c.after, c.path if c.path.exists() else None), target))
    except BaseException as e:
        _unlink_all(t for t, _ in staged)
        if isinstance(e, OSError):
            raise PortfolioError(4, f"could not stage the write: {e}")
        raise
    done: list[Change] = []
    try:
        for c, (tmp, target) in zip(changes, staged):
            if c.new_path is not None:
                os.link(tmp, target)   # exclusive: fails with EEXIST instead of clobbering a file that appeared meanwhile
                tmp.unlink()
            else:
                os.replace(tmp, target)
            done.append(c)
        for c in changes:
            if c.new_path is not None and not _same_file(c.new_path, c.path):
                c.path.unlink()
    except BaseException as e:   # an interrupt between two replaces must roll back too
        _unlink_all(t for t, _ in staged)
        failed = _restore(done)
        if failed:
            raise PortfolioError(9, f"write failed ({e}) and these could not be restored: {', '.join(failed)}; restore them from the mirror tag")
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
    except OSError:
        _unlink_all([tmp])
        raise
    return tmp


def _unlink_all(paths) -> None:
    for p in paths:
        try:
            Path(p).unlink()
        except OSError:
            pass


def _same_file(a: Path, b: Path) -> bool:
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
            if c.before == "":
                if c.path.exists():
                    c.path.unlink()   # the file did not exist before
            else:
                tmp = stage_text(c.path, c.before, c.path if c.path.exists() else None)
                os.replace(tmp, c.path)
            if c.new_path is not None and not _same_file(c.new_path, c.path) and c.new_path.exists():
                c.new_path.unlink()
        except OSError:
            if tmp is not None:
                _unlink_all([tmp])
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
    sub.add_parser("lint", help="check pages, history rows, program rules, repo contracts and the mirror; writes nothing", parents=[common])
    sp = sub.add_parser("register", help="generate the register page from frontmatter, PROJECT.md files and git", parents=[common])
    sp.add_argument("--force", action="store_true", help="write even when pages are duplicated or unreadable")
    args = ap.parse_args(argv)
    for key, default in (("config", DEFAULT_CONFIG), ("apply", False), ("today", None)):
        if not hasattr(args, key):
            setattr(args, key, default)
    try:
        cfg = load_config(args.config)
        today = args.today or dt.date.today().isoformat()
        try:
            if len(today) != 10:
                raise ValueError
            dt.date.fromisoformat(today)
        except ValueError:
            raise PortfolioError(2, f"--today must be a real date in YYYY-MM-DD form, got {today!r}")
        git_dir = validate_git_dir(cfg) if args.command != "register" else None
        if args.command == "lint":
            found = lint_vault(cfg, git_dir)
            for f in found:
                print(f.format())
            errors = sum(1 for f in found if f.level == "ERROR")
            print(f"lint: {len(found)} finding(s), {errors} error(s)", file=sys.stderr)
            return 1 if errors else 0
        if args.command == "register":
            change, notes = plan_register(cfg, today, args.apply, getattr(args, "force", False))
            for n in notes:
                print(f"register: {n}", file=sys.stderr)
            if change is None:
                print("register: no change", file=sys.stderr)
                return 0
            sys.stdout.write(change.diff())
            if not args.apply:
                print("dry-run: the register page would change; re-run with --apply", file=sys.stderr)
                return 0
            write_changes([change])   # a generated page needs no restore point, so no tag or lock
            print("applied", file=sys.stderr)
            return 0
        plan = plan_changes(cfg, args, today)
        if not args.apply:
            for c in plan.changes:
                sys.stdout.write(c.diff())
            print(f"dry-run: {len(plan.changes)} file(s) would change; the daily line gains ' | tag <name>' when a mirror is configured; re-run with --apply", file=sys.stderr)
            return 0
        if git_dir is None:
            for c in plan.changes:
                sys.stdout.write(c.diff())
            write_changes(plan.changes)
            print("applied; no mirror tag (vault.git_dir is empty)", file=sys.stderr)
            return 0
        with MirrorLock(git_dir):
            verify_unchanged(plan.changes)   # before git is touched, so a stale plan leaves no orphan commit or tag
            tag = tag_mirror(cfg, args.command, [c.path for c in plan.changes])
            print(f"restore point: tag {tag} on the mirror", file=sys.stderr)
            daily = plan.changes[-1]   # the daily line names the restore point, so it is finalised after tagging
            daily.after = insert_daily_line(daily.before, cfg.daily_notes_heading, f"{plan.daily_line} | tag {tag}")
            for c in plan.changes:
                sys.stdout.write(c.diff())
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

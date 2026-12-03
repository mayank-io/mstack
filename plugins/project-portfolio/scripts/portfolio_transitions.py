"""Scripted transitions on portfolio pages: plan a change as a set of file edits, then write it under the mirror lock.

``transition`` turns one command (set-status, set-milestone, set-program, set-area, archive) into edits on a ``WorkingSet``:
the page's new text and one daily-note line, nothing written. Several transitions compose on one working set (two decisions
on one page, or any two sharing the day's note) because each reads the pending text, not the disk. ``WorkingSet.plan`` turns
the set into a ``Plan``; ``run_plan`` is the one place that takes the lock, tags the mirror, finalises every daily line with
the tag and writes every file atomically. Both are typed so the weekly decisions (M3) can drive them in-process;
``portfolio.py`` only parses arguments and calls them.
"""
from __future__ import annotations

import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from portfolio_core import (
    CURRENT_STATE_HEADING, NOTE_TYPES, Change, Config, DailyNote, MirrorLock, NoteIndex, Page, PortfolioError, ensure_daily_note,
    escape_cell, find_note, find_page, format_history_row, format_wikilink, format_yaml_scalar, insert_daily_line, insert_history_row,
    _inside, newest_history_row, parse_date, parse_link_target, reject_control_chars, tag_mirror, verify_unchanged, write_changes,
)

PAGE_COMMANDS = ("set-status", "set-milestone", "set-program", "set-area", "archive")
REVIVE_STATUSES = ("paused", "icebox")
PROMOTE_TARGETS = ("project", "repo-agents", "vault-agents", "memory")
NEXT_STEPS_LINE = "**Next steps:**"
LAST_UPDATED_PREFIX = "**Last updated:**"
SESSION_BY_PREFIX = "session:"


@dataclass
class Plan:
    changes: list[Change]
    daily_lines: list[str]   # without the tag suffix, in the order they were planned
    daily: DailyNote         # the daily note's path and write base; the lines are re-inserted into ``daily.text`` when tagged
    command: str


@dataclass
class WorkingSet:
    """Pending edits for one apply: the text each path will have, keyed by path, plus the daily lines planned so far."""
    cfg: Config
    today: str
    texts: dict[Path, str] = field(default_factory=dict)      # pending after-text per path
    befores: dict[Path, str | None] = field(default_factory=dict)   # what was on disk when first read; None = did not exist
    moves: dict[Path, Path] = field(default_factory=dict)     # page path -> archive destination
    archived: set[Path] = field(default_factory=set)          # pages archived in this set, moved or already in the archive dir
    daily_lines: list[str] = field(default_factory=list)
    daily: DailyNote | None = None
    commands: list[str] = field(default_factory=list)

    def read_page(self, page: Page) -> Page:
        """The page as this set will write it: a pending text wins over the disk."""
        if page.path in self.texts:
            return Page.parse(page.path, self.texts[page.path])
        self.befores.setdefault(page.path, page.text)
        return page

    def put_page(self, page: Page, new_path: Path | None = None) -> None:
        self.befores.setdefault(page.path, page.text)   # a caller that skipped read_page still gets a before
        self.texts[page.path] = page.render()
        if new_path is not None:
            self.moves[page.path] = new_path

    def add_daily_line(self, line: str) -> None:
        if self.daily is None:
            daily = ensure_daily_note(self.cfg, self.today)
            self.befores[daily.path] = daily.before
            self.daily = daily
        self.daily_lines.append(line)

    def daily_text(self, lines: list[str]) -> str:
        assert self.daily is not None
        text = self.daily.text
        for ln in lines:
            text = insert_daily_line(text, self.cfg.daily_notes_heading, ln)
        return text

    def plan(self) -> Plan:
        if self.daily is None:
            raise PortfolioError(9, "working set has no daily-note line")
        changes = [Change(p, self.befores[p], t, self.moves.get(p)) for p, t in self.texts.items()]
        changes.append(Change(self.daily.path, self.befores[self.daily.path], self.daily_text(self.daily_lines)))
        return Plan(changes, list(self.daily_lines), self.daily, "+".join(dict.fromkeys(self.commands)))


def validate_by(cfg: Config, by: str) -> None:
    """``by`` is one of vocab.bys or ``session:<name>``; the history row and the daily line carry it verbatim."""
    if by in cfg.bys or (by.startswith(SESSION_BY_PREFIX) and by[len(SESSION_BY_PREFIX):].strip()):
        return
    raise PortfolioError(2, f"by {by!r} is not in vocab.bys {cfg.bys} and is not session:<name>")


def apply_transition(cfg: Config, page: Page, field_name: str, new: str, reason: str, by: str, today: str,
                     ws: WorkingSet | None = None) -> tuple[str, str]:
    """Apply one owned-key change to the page in memory. Returns (old, new) as plain values.

    With ``ws``, the program-cycle walk reads pages as the set will write them, so two set-program calls in one set cannot
    form a cycle that each would pass alone.
    """
    def lookup(name: str) -> Page:
        found = find_page(cfg, name)
        return ws.read_page(found) if ws is not None else found

    if page.get("type") == "program" and field_name in ("status", "milestone"):
        raise PortfolioError(2, f"{page.basename}: program pages carry no {field_name}")
    new = new.strip()
    if not new:
        raise PortfolioError(2, f"{field_name} must not be empty")
    if field_name == "status" and new not in cfg.statuses:
        raise PortfolioError(2, f"status {new!r} not in vocab.statuses {cfg.statuses}")
    if field_name == "area" and new not in cfg.areas:
        raise PortfolioError(2, f"area {new!r} not in vocab.areas {cfg.areas}")
    old = page.get(field_name)
    old_cmp = parse_link_target(old) if field_name == "program" else (old or "")
    new_cmp = parse_link_target(new) if field_name == "program" else new
    if field_name == "program":
        target = lookup(new_cmp)
        if target.get("type") != "program":
            raise PortfolioError(2, f"{target.basename} is not a program page (type: program)")
        if target.path.resolve() == page.path.resolve():
            raise PortfolioError(2, f"{page.basename}: a page cannot be its own program")
        chain, cur = [target.basename], target
        while cur.has("program"):
            parent = parse_link_target(cur.get("program"))
            try:
                parent_page = lookup(parent) if parent else None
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
        # Unchanged value: exit 3 unless the history disagrees (no row, or newest row's To differs), which is the
        # migration and hand-edit repair case; then the row is written and the key is left as it is.
        row = newest_history_row(page, cfg.history_heading, field_name)
        recorded = row["to"].split(":", 1)[1].strip() if row and row["to"].startswith(field_name + ":") else None
        if recorded == new_cmp:
            raise PortfolioError(3, f"{page.basename}: {field_name} is already {new_cmp!r}")
        old_cmp = recorded if recorded is not None else ""
        if field_name == "status" and parse_date(page.get("status_since")) is None:
            page.set("status_since", today)
        insert_history_row(page, cfg.history_heading, format_history_row(today, field_name, old_cmp, new_cmp, reason + " (recorded; value unchanged)", by))
        return old_cmp, new_cmp
    if field_name == "status":
        page.set("status", new)
        page.set("status_since", today)
    elif field_name == "area":
        page.set("area", new)
    elif field_name == "program":
        page.set("program", format_wikilink(new_cmp))
    elif field_name == "milestone":
        page.set("milestone", format_yaml_scalar(new))
    else:
        raise PortfolioError(2, f"unknown field {field_name}")
    insert_history_row(page, cfg.history_heading, format_history_row(today, field_name, old_cmp, new_cmp, reason, by))
    return old_cmp, new_cmp


def validate_common(cfg: Config, reason: str, by: str, today: str, ws: WorkingSet | None, *values: str) -> None:
    """The checks every planned change shares: printable reason and by, a known by, a real date that matches the set's."""
    for label, val in (("reason", reason), ("by", by), *(("value", v or "") for v in values)):
        reject_control_chars(label, val)
        if label != "value" and not val.strip():
            raise PortfolioError(2, f"{label} must not be empty")
    validate_by(cfg, by)
    if parse_date(today) is None:
        raise PortfolioError(2, f"today must be a real YYYY-MM-DD date, got {today!r}")
    if ws is not None and ws.today != today:
        raise PortfolioError(2, f"today {today!r} differs from the working set's {ws.today!r}")


def commit_to_set(ws: WorkingSet, page: Page, line: str, command: str, new_path: Path | None = None) -> Plan:
    """Add the daily line, run the heading check, then store the page: a daily note without the block is exit 4 before the set changes."""
    ws.add_daily_line(line)   # before put_page: ensure_daily_note may raise, and then the set must not hold a half transition
    try:
        ws.daily_text(ws.daily_lines)
    except PortfolioError:
        ws.daily_lines.pop()
        raise
    ws.put_page(page, new_path)
    ws.commands.append(command)
    return ws.plan()


def transition(cfg: Config, command: str, page_name: str, value: str, reason: str, by: str, today: str,
               ws: WorkingSet | None = None, revive_when: str | None = None) -> Plan:
    """Plan one page command onto ``ws`` (a fresh set when None) and return the set's plan. ``value`` is ignored for archive.

    ``revive_when`` is required for set-status paused or icebox (a date or a condition) and written to the page; a status of
    active or completed clears it. Raises PortfolioError and writes nothing. A failure leaves ``ws`` as it was before the call.
    """
    if command not in PAGE_COMMANDS:
        raise PortfolioError(2, f"unknown command {command!r}")
    validate_common(cfg, reason, by, today, ws, value, revive_when or "")
    ws = ws if ws is not None else WorkingSet(cfg, today)
    page = ws.read_page(find_page(cfg, page_name))
    if command == "set-status":
        if value.strip() == "archived":
            raise PortfolioError(2, "use the archive command for status archived; it also moves the page")
        if value.strip() in REVIVE_STATUSES and not (revive_when or "").strip():
            raise PortfolioError(2, f"status {value.strip()} needs --revive-when: a date (YYYY-MM-DD) or the condition that ends the pause")
        if value.strip() not in REVIVE_STATUSES and (revive_when or "").strip():
            raise PortfolioError(2, f"--revive-when goes with {' or '.join(REVIVE_STATUSES)}, not {value.strip()}")
        field_name = "status"
    elif command == "archive":
        field_name, value = "status", "archived"
    else:
        field_name = command.split("-", 1)[1]
    if command == "archive" and page.get("type") == "program":
        raise PortfolioError(2, f"{page.basename}: program pages are not archived; archive or move their leaves and delete the program page by hand")
    if page.path in ws.archived:   # an earlier transition in this set archives the page: nothing else may land on it
        if command == "archive":
            raise PortfolioError(3, f"{page.basename}: already archived in this set")
        raise PortfolioError(2, f"{page.basename}: an earlier decision in this set archives the page; a {command} cannot follow it")
    outside_archive = cfg.archived.resolve() not in page.path.resolve().parents
    if command == "archive" and page.get("status") == "archived" and outside_archive:
        old = new = "archived"   # already archived in frontmatter: only the move is missing, no history row
        field_name = "moved"
    else:
        try:
            old, new = apply_transition(cfg, page, field_name, value, reason, by, today, ws)
        except PortfolioError as e:
            current = page.get("revive_when") or ""
            wanted = (revive_when or "").strip()
            if e.code != 3 or command != "set-status" or not wanted or current == wanted:
                raise
            old, new, field_name = current or "—", wanted, "revive_when"   # same status, a new date or condition
            insert_history_row(page, cfg.history_heading, format_history_row(today, field_name, current, new, reason, by))
    if command == "set-status":
        wanted = (revive_when or "").strip()
        if wanted:
            page.set("revive_when", format_yaml_scalar(wanted))
        elif new in ("active", "completed") and (page.get("revive_when") or "").strip():
            page.set("revive_when", '""')   # the pause is over; the condition would read as live in the weekly report
    new_path = None
    if command == "archive" and outside_archive:
        new_path = cfg.archived / page.path.name   # a file already there makes find_page ambiguous, so it cannot be reached here; verify_unchanged guards the race
    esc = escape_cell
    line = f"- project-portfolio | [[{esc(page.basename)}]] | {field_name}: {esc(old or '—')} → {esc(new)} | {esc(reason)} | {esc(by)}"
    plan = commit_to_set(ws, page, line, command, new_path)
    if command == "archive":
        ws.archived.add(page.path)
    return plan


def transition_note(cfg: Config, name: str, status: str | None, reason: str, by: str, today: str, ws: WorkingSet | None = None, *,
                    revive_when: str | None = None, project: str | None = None, promote_to: str | None = None,
                    promoted_to: str | None = None, keep: bool = False, index: NoteIndex | None = None, path: Path | None = None) -> Plan:
    """Plan a status change, a move (``project`` alone) or a ``kept`` row on an idea, task or lesson note (§5.3).

    ``status`` is validated against the note type's vocabulary. ``keep`` writes one ``kept`` history row and nothing else,
    once per day (exit 3 when today's row exists). Flags set their frontmatter key: ``revive_when`` (idea park), ``promote_to``
    (lesson, one of PROMOTE_TARGETS), ``promoted_to`` (idea or lesson, where it went); a flag whose value the note already
    carries changes nothing, so re-running the same call is exit 3. ``path`` names the note file directly (a frozen batch).
    """
    validate_common(cfg, reason, by, today, ws, status or "", revive_when or "", project or "", promote_to or "", promoted_to or "")
    if status is None and project is None and not keep:
        raise PortfolioError(2, "give a status, --project (a move) or --keep")
    if keep and (status is not None or project is not None or revive_when or promote_to or promoted_to):
        raise PortfolioError(2, "--keep writes a kept row only; it takes no status, project or flag")
    ws = ws if ws is not None else WorkingSet(cfg, today)
    page = ws.read_page(Page.read(path) if path is not None else find_note(cfg, name, NOTE_TYPES, index=index))
    ntype = page.get("type") or ""
    if ntype not in NOTE_TYPES:
        raise PortfolioError(2, f"{page.basename} is type {ntype!r}, not {' or '.join(NOTE_TYPES)}")
    old = (page.get("status") or "").strip()
    rows: list[str] = []
    descs: list[str] = []
    if keep:
        newest = newest_history_row(page, cfg.history_heading, "kept")
        if newest and newest.get("date") == today:
            raise PortfolioError(3, f"{page.basename}: already kept today")
        rows.append(format_history_row(today, "kept", old, old, reason, by))
        descs.append(f"kept: {old or '—'}")
    else:
        if status is not None:
            status = status.strip()
            allowed = cfg.statuses_for(ntype)
            if status not in allowed:
                raise PortfolioError(2, f"{ntype} status {status!r} not in {allowed}")
        if project is not None:
            target = find_page(cfg, parse_link_target(project) or project)
            target = ws.read_page(target)
            if target.get("type") not in ("project", "program"):
                raise PortfolioError(2, f"{target.basename} is not a project or program page")
            if (target.get("status") or "") in ("archived", "completed"):
                raise PortfolioError(2, f"{target.basename} is {target.get('status')}; a note cannot move under it")
            old_p = parse_link_target(page.get("project"))
            if old_p != target.basename:
                page.set("project", format_wikilink(target.basename))
                rows.append(format_history_row(today, "project", old_p, target.basename, reason, by))
                descs.append(f"project: {old_p or '—'} → {target.basename}")
            elif status is None:
                raise PortfolioError(3, f"{page.basename}: already under [[{target.basename}]]")
        if status is not None and status != old:
            page.set("status", status)
            rows.append(format_history_row(today, "status", old, status, reason, by))
            descs.append(f"status: {old or '—'} → {status}")
        if promote_to is not None:
            if ntype != "lesson":
                raise PortfolioError(2, f"{page.basename}: promote_to is a lesson field")
            if promote_to not in PROMOTE_TARGETS:
                raise PortfolioError(2, f"promote_to {promote_to!r} not in {PROMOTE_TARGETS}")
            if set_scalar_if_changed(page, "promote_to", promote_to, quote=False):
                descs.append(f"promote_to: {promote_to}")
        if promoted_to is not None:
            if ntype == "task":
                raise PortfolioError(2, f"{page.basename}: promoted_to is an idea or lesson field")
            if set_scalar_if_changed(page, "promoted_to", promoted_to.strip()):
                descs.append(f"promoted_to: {promoted_to.strip()}")
        if revive_when is not None and revive_when.strip():
            if ntype != "idea":
                raise PortfolioError(2, f"{page.basename}: revive_when is an idea field")
            if set_scalar_if_changed(page, "revive_when", revive_when.strip()):
                descs.append(f"revive_when: {revive_when.strip()}")
        elif ntype == "idea" and status is not None and status != "parked" and (page.get("revive_when") or "").strip():
            page.set("revive_when", '""')   # the park is over
        if status is not None and status == old and not descs:
            raise PortfolioError(3, f"{page.basename}: status is already {status!r}")
        if not rows and not descs:
            raise PortfolioError(3, f"{page.basename}: nothing to change")
    for row in rows:
        insert_history_row(page, cfg.history_heading, row)
    esc = escape_cell
    line = f"- project-portfolio | [[{esc(page.basename)}]] | {esc('; '.join(descs))} | {esc(reason)} | {esc(by)}"
    return commit_to_set(ws, page, line, "set-note-status")


def set_scalar_if_changed(page: Page, key: str, value: str, quote: bool = True) -> bool:
    """Write ``key: value`` only when the note does not already carry that value; the re-run of a decision then changes nothing."""
    if (page.get(key) or "") == value:   # Page.get already unquotes
        return False
    page.set(key, format_yaml_scalar(value) if quote else value)
    return True


def plan_next_step(cfg: Config, page_name: str, text: str, by: str, today: str, ws: WorkingSet | None = None) -> Plan:
    """Plan d12: add ``- [ ] YYYY-MM-DD (weekly): text`` under ``**Next steps:**`` of the page's current-state section and bump
    ``**Last updated:**``. Exit 3 when the identical step is already there; a program page or a missing heading is exit 2."""
    validate_common(cfg, "plan", by, today, ws, text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        raise PortfolioError(2, "plan text must not be empty")
    ws = ws if ws is not None else WorkingSet(cfg, today)
    page = ws.read_page(find_page(cfg, page_name))
    if page.get("type") == "program":
        raise PortfolioError(2, f"{page.basename}: a plan line belongs on a leaf project, not a program page")
    if (page.get("status") or "") == "archived" or page.path in ws.archived:
        raise PortfolioError(2, f"{page.basename}: an archived project takes no plan line")
    start = page.find_heading(CURRENT_STATE_HEADING)
    if start is None:
        raise PortfolioError(2, f"{page.basename}: no '{CURRENT_STATE_HEADING}' heading")
    end = next((i for i in range(start + 1, len(page.lines)) if page.lines[i].rstrip("\r").startswith("## ")), len(page.lines))
    steps = next((i for i in range(start + 1, end) if page.lines[i].rstrip("\r").strip() == NEXT_STEPS_LINE), None)
    if steps is None:
        raise PortfolioError(2, f"{page.basename}: no '{NEXT_STEPS_LINE}' line under {CURRENT_STATE_HEADING}")
    cr = "\r" if page.eol == "\r\n" else ""
    suffix = f"(weekly): {text}"
    if any(page.lines[i].rstrip("\r").strip().endswith(suffix) for i in range(steps + 1, end)):
        raise PortfolioError(3, f"{page.basename}: that step is already listed")
    last = steps
    for i in range(steps + 1, end):
        ln = page.lines[i].rstrip("\r")
        if ln.strip() == "" or re.match(r"\s*(?:[-*+]|\d+[.)])\s", ln) or (ln.startswith((" ", "\t")) and last > steps):
            if ln.strip():
                last = i   # a list item, or an indented continuation of the item above
            continue
        break
    for i in range(start + 1, end):
        if page.lines[i].rstrip("\r").startswith(LAST_UPDATED_PREFIX):
            page.lines[i] = f"{LAST_UPDATED_PREFIX} {today}{cr}"
            break
    page.lines.insert(last + 1, f"- [ ] {today} {suffix}{cr}")
    esc = escape_cell
    line = f"- project-portfolio | [[{esc(page.basename)}]] | plan: {esc(text)} | weekly decision | {esc(by)}"
    return commit_to_set(ws, page, line, "plan")


def find_daily_change(plan: Plan) -> Change:
    """The plan's daily-note change, found by path."""
    for c in plan.changes:
        if c.path == plan.daily.path and c.new_path is None:
            return c
    raise PortfolioError(9, "plan has no daily-note change")


def print_diffs(plan: Plan, out: TextIO) -> None:
    for c in plan.changes:
        out.write(c.diff())


def run_plan(cfg: Config, plan: Plan, git_dir: Path | None, apply: bool, out: TextIO | None = None,
             check: Callable[[], None] | None = None) -> str | None:
    """Print every diff; with ``apply`` take the lock, tag the mirror (when configured), finalise the daily lines, write.

    ``check`` runs under the lock after the plan is verified and before git or any file is touched (a refusal it raises
    leaves no commit, tag or write). Only the plan's vault files go to the tag: a file outside the vault has no restore point
    there. Returns the tag, or None (dry run, or no mirror).
    """
    stream: TextIO = out if out is not None else sys.stdout
    if not apply:
        print_diffs(plan, stream)
        print(f"dry-run: {len(plan.changes)} file(s) would change; the daily line gains ' | tag <name>' when a mirror is configured; re-run with --apply", file=sys.stderr)
        return None
    if git_dir is None:
        if check is not None:
            check()
        print_diffs(plan, stream)
        write_changes(plan.changes)
        print("applied; no mirror tag (vault.git_dir is empty)", file=sys.stderr)
        return None
    daily = find_daily_change(plan)   # before the lock: a malformed plan must leave no commit or tag behind
    with MirrorLock(git_dir):
        verify_unchanged(plan.changes)   # before git is touched, so a stale plan leaves no orphan commit or tag
        if check is not None:
            check()
        tag = tag_mirror(cfg, plan.command, [c.path for c in plan.changes if _inside(c.path, cfg.vault)])
        print(f"restore point: tag {tag} on the mirror", file=sys.stderr)
        text = plan.daily.text   # the daily lines name the restore point, so they are re-inserted into the base after tagging
        for ln in plan.daily_lines:
            text = insert_daily_line(text, cfg.daily_notes_heading, f"{ln} | tag {tag}")
        daily.after = text
        print_diffs(plan, stream)
        write_changes(plan.changes)
    print("applied", file=sys.stderr)
    return tag

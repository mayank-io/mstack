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
(override with ``--config``). The keys are listed in ``config-defaults/config.toml``
in this plugin, which ``ccimprove:setup-config`` seeds; a missing key stops the command.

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
import sys
import traceback
from dataclasses import dataclass
from pathlib import Path

# Layout: this file is the CLI and the transitions; portfolio_core.py holds config, frontmatter,
# history, daily note, mirror and the writer; portfolio_report.py holds the inventory, lint and register.
sys.path.insert(0, str(Path(__file__).resolve().parent))   # sibling modules, also under python -I / -P

from portfolio_core import (  # noqa: E402
    DEFAULT_CONFIG, Change, Config, MirrorLock, Page, PortfolioError, escape_cell, find_page, format_history_row, format_wikilink,
    format_yaml_scalar, insert_daily_line, insert_history_row, load_config, newest_history_row, parse_link_target, read_exact,
    reject_control_chars, tag_mirror, validate_git_dir, verify_unchanged, write_changes,
)
from portfolio_report import lint_vault, parse_date, plan_register  # noqa: E402


def resolve_daily_note_path(cfg: Config, today: str) -> Path:
    return cfg.vault / cfg.daily_notes_dir / f"{today}.md"


def apply_transition(cfg: Config, page: Page, field_name: str, new: str, reason: str, by: str, today: str) -> tuple[str, str]:
    """Apply one owned-key change to the page in memory. Returns (old, new) as plain values."""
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
        if args.value.strip() == "archived":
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
        new_path = cfg.archived / page.path.name   # a file already there makes find_page ambiguous, so it cannot be reached here; verify_unchanged guards the race
    changes = [Change(page.path, before, page.render(), new_path)]
    dpath = resolve_daily_note_path(cfg, today)
    if not dpath.is_file():
        raise PortfolioError(4, f"daily note missing: {dpath}; create it from the template first")
    dtext = read_exact(dpath)
    esc = escape_cell
    line = f"- project-portfolio | [[{esc(page.basename)}]] | {field_name}: {esc(old or '—')} → {esc(new)} | {esc(reason)} | {esc(by)}"
    changes.append(Change(dpath, dtext, insert_daily_line(dtext, cfg.daily_notes_heading, line)))
    return Plan(changes, line)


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
        if parse_date(today) is None:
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

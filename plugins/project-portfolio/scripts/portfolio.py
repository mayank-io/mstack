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
(checks every page; writes nothing; exit 1 on any ERROR), register (writes the
generated register page; no tag, since a generated page needs no restore point)
weekly (renders the week's report from the vault, the repos and an optional
queue pack; --apply writes it, the daily line, the register and the ledger),
decisions, promote-lesson (prints where an approved lesson would land;
--apply appends it under the managed heading of its target and sets the
lesson promoted; only the vault's files get the mirror tag), and idea-why
(--pack-out writes the frozen pack for the ideas whose Why and Why-not are
drafted this week; --from-pack --model-pack --apply writes the model's two
slot blocks into each idea note). ``weekly --signals-only --week W`` prints
week W's structure-signal rows, backfilled from history and git; --apply
writes them to the store and nothing else.
The transitions themselves live in ``portfolio_transitions.py`` so other commands
(the weekly decisions) can run them in-process.

All vault-specific values come from ``~/.mstack/project-portfolio/config.toml``
(override with ``--config``). The keys are listed in ``config-defaults/config.toml``
in this plugin, which ``ccimprove:setup-config`` seeds; a missing key stops the command.

Exit codes
  0  done (or dry-run printed, or lint clean)
  1  lint found at least one ERROR
  2  bad arguments, config or page (nothing written)
  3  no change needed
  4  vault, page or daily note not in a writable state (nothing written, or restored)
  5  mirror locked by another writer (nothing written)
  6  git failure on the mirror before any write
  7  a file changed between the plan and the write (nothing written, re-run)
  8  a generated input was refused (weekly or idea model pack, heading check)
  9  unexpected failure
  10 understood but not applied: the target refused it (promote-lesson: a public repo, a dirty file, a changed rule)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import traceback
from dataclasses import asdict
from pathlib import Path

# Layout: this file is the CLI; portfolio_transitions.py holds the page transitions and the apply flow; portfolio_core.py
# holds config, frontmatter, history, daily note, mirror and the writer; portfolio_report.py holds inventory, lint and register.
sys.path.insert(0, str(Path(__file__).resolve().parent))   # sibling modules, also under python -I / -P

from portfolio_core import DEFAULT_CONFIG, PortfolioError, load_config, validate_git_dir, write_changes  # noqa: E402
from portfolio_report import lint_vault, parse_date, plan_register  # noqa: E402
from portfolio_decisions import run_decisions  # noqa: E402
from portfolio_ideas import run_idea_why  # noqa: E402
from portfolio_lessons import run_promote_lesson  # noqa: E402
from portfolio_transitions import Plan, run_plan, transition, transition_note  # noqa: E402
from portfolio_structure import backfill_row  # noqa: E402
from portfolio_weekly import parse_week, run_weekly  # noqa: E402

SIGNALS_ONLY_EXCLUDES = ("now", "force", "no_model", "model_pack", "queue_pack", "pack_out", "from_pack", "fill_slots", "headline_out")


def plan_from_args(cfg, args: argparse.Namespace, today: str) -> Plan:
    """The parsed subcommand as one typed ``transition`` call."""
    return transition(cfg, args.command, args.page, getattr(args, "value", "") or "", args.reason, args.by, today,
                      revive_when=getattr(args, "revive_when", None))


def run_signals_only(cfg, args: argparse.Namespace, today: str, git_dir: Path | None) -> int:
    """``weekly --signals-only --week W [--apply] [--json]``: week W's rows for the structure store, ``backfilled: true``, from
    history and git (``backfill_row``). Without ``--apply`` the rows are printed and nothing is written. Exit 0 printed or
    written, 3 when the week already has rows from a render, 2 bad arguments or a week after the current one, 6 when git
    cannot read a repo. With ``--json`` every outcome, an error included, is one JSON object on stdout."""
    report: dict = {"week": args.week or "", "apply": bool(args.apply), "backfilled": True}

    def emit(code: int, result: str, reason: str) -> None:
        if args.json:
            report.update(result=result, code=code, reason=reason)
            print(json.dumps(report, ensure_ascii=False, sort_keys=True))

    try:
        given = [f"--{k.replace('_', '-')}" for k in SIGNALS_ONLY_EXCLUDES if getattr(args, k, None)]
        if given:
            raise PortfolioError(2, f"--signals-only writes the signal rows only; it takes no {', '.join(given)}")
        if not args.week:
            raise PortfolioError(2, "--signals-only needs --week YYYY-Www")
        report["week"] = week = parse_week(args.week).iso
        rows = backfill_row(cfg, week, git_dir, today, apply=args.apply)
    except PortfolioError as e:
        emit(e.code, "already so" if e.code == 3 else "error", str(e))
        raise
    except OSError as e:
        emit(4, "error", f"file error: {e}")
        raise
    except Exception as e:
        emit(9, "error", f"unexpected failure: {e}")
        raise
    as_dicts = {name: asdict(row) for name, row in sorted(rows.items())}
    if args.json:
        report.update(result="applied" if args.apply else "rows", code=0, rows=as_dicts)
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    else:
        for name, row in as_dicts.items():
            print(f"{name}\t{json.dumps(row, ensure_ascii=False, sort_keys=True)}")
    if args.apply:
        print(f"signals: {len(rows)} backfilled row(s) written for {week}", file=sys.stderr)
    else:
        print(f"dry-run: {len(rows)} backfilled row(s) for {week} would be written; re-run with --apply", file=sys.stderr)
    return 0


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
        sp.add_argument("--by", default="user", help="one of vocab.bys (user | weekly | triage | user via weekly) or session:<name>")
        if name == "set-status":
            sp.add_argument("--revive-when", default=None, help="required for paused and icebox: a date (YYYY-MM-DD) or the condition that ends the pause")
    sp = sub.add_parser("set-note-status", help="change the status of an idea, task or lesson note, move it (--project) or write a kept row (--keep)", parents=[common])
    sp.add_argument("page", help="note basename or alias")
    sp.add_argument("status", nargs="?", default=None, help="the new status (per-type vocabulary); optional with --project or --keep")
    sp.add_argument("--reason", required=True)
    sp.add_argument("--by", default="user")
    sp.add_argument("--revive-when", default=None, help="idea park: a date or condition")
    sp.add_argument("--project", default=None, help="move the note under this project or program page ([[Project - X]])")
    sp.add_argument("--promote-to", default=None, help="lesson: project | repo-agents | vault-agents | memory")
    sp.add_argument("--promoted-to", default=None, help="idea or lesson: where it went (a wikilink or path)")
    sp.add_argument("--keep", action="store_true", help="write a kept history row only, once a day")
    sp = sub.add_parser("archive", help="status archived and move the page to the archived folder", parents=[common])
    sp.add_argument("page")
    sp.add_argument("--reason", required=True)
    sp.add_argument("--by", default="user")
    sub.add_parser("lint", help="check pages, history rows, program rules, repo contracts and the mirror; writes nothing", parents=[common])
    sp = sub.add_parser("register", help="generate the register page from frontmatter, PROJECT.md files and git", parents=[common])
    sp.add_argument("--force", action="store_true", help="write even when pages are duplicated or unreadable")
    sp = sub.add_parser("weekly", help="render the weekly report (stdout; --apply writes the file, daily line, register and ledger)", parents=[common])
    sp.add_argument("--now", help="the current local time, YYYY-MM-DDTHH:MM (default: now); decides which week is due")
    sp.add_argument("--week", help="render this ISO week (YYYY-Www) instead of the due one; refused when not yet due")
    sp.add_argument("--force", action="store_true", help="re-render an existing report from today's data, keeping its Decisions block")
    narr = sp.add_mutually_exclusive_group()
    narr.add_argument("--no-model", action="store_true", help="deterministic text only (the default when no --model-pack is given)")
    narr.add_argument("--model-pack", help="JSON file with the model's fragments, with --from-pack or --fill-slots; refused as a whole on any unsafe line (exit 8)")
    sp.add_argument("--queue-pack", help="JSON file the agent wrote from the queue (held, needs_login, sender_holds, metrics)")
    sp.add_argument("--pack-out", help="write the frozen data pack here")
    sp.add_argument("--from-pack", help="render from a frozen data pack instead of collecting")
    sp.add_argument("--fill-slots", action="store_true", help="replace the slot blocks of the existing file with --model-pack, nothing else")
    sp.add_argument("--headline-out", help="write the headline, proposals and open items here (the mail body)")
    sp.add_argument("--json", action="store_true", help="print a JSON summary")
    sp.add_argument("--signals-only", action="store_true", help="with --week: print that week's structure-signal rows (backfilled from history and git); --apply writes them to the store and nothing else")
    sp = sub.add_parser("decisions", help="apply the decisions typed into quiet weekly reports and reply bodies; --mark records route outcomes", parents=[common])
    sp.add_argument("--now", help="the current local time, YYYY-MM-DDTHH:MM (default: now); decides which files are quiet")
    sp.add_argument("--replies", help="JSON file of replies: [{id, body, outbox_id, week}]")
    sp.add_argument("--mark", action="store_true", help="record route outcomes from --keys instead of scanning")
    sp.add_argument("--keys", help="JSON file for --mark: [{key, result}]")
    sp.add_argument("--json", action="store_true", help="print the decision report as JSON (the only stdout)")
    sp = sub.add_parser("promote-lesson", help="print where an approved lesson lands (diff); --apply appends it to its target", parents=[common])
    sp.add_argument("page", help="lesson note basename or alias")
    sp.add_argument("--target", default=None, help="project | repo-agents | vault-agents | memory; refused when it differs from the lesson's promote_to")
    sp.add_argument("--by", default="user", help="one of vocab.bys or session:<name>")
    sp.add_argument("--json", action="store_true", help="print the targets, result and reason as JSON (the only stdout)")
    sp = sub.add_parser("idea-why", help="--pack-out: the frozen pack for this week's idea Why drafts; --from-pack --model-pack [--apply]: write them", parents=[common])
    sp.add_argument("--pack-out", help="write the idea pack here (exit 3 and no file when nothing is to be drafted)")
    sp.add_argument("--week", help="with --pack-out: draft for this ISO week (YYYY-Www; default the report week at --now)")
    sp.add_argument("--now", help="the current local time, YYYY-MM-DDTHH:MM (default: now); decides the report week a pack belongs to")
    sp.add_argument("--from-pack", help="the idea pack the model answered")
    sp.add_argument("--model-pack", help="the model's JSON: {\"<idea>\": {\"why\": ..., \"why_not\": ...}}; refused as a whole on any unsafe fragment (exit 8)")
    sp.add_argument("--json", action="store_true", help="print the outcome as JSON (the only stdout)")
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
        if args.command == "weekly":
            if args.signals_only:
                return run_signals_only(cfg, args, today, git_dir)
            return run_weekly(cfg, args, today, git_dir, sys.stdout)
        if args.command == "idea-why":
            return run_idea_why(cfg, args, today, git_dir, sys.stdout)
        if args.command == "decisions":
            return run_decisions(cfg, args, today, git_dir, sys.stdout)
        if args.command == "promote-lesson":
            return run_promote_lesson(cfg, args, today, git_dir, sys.stdout)
        if args.command == "set-note-status":
            plan = transition_note(cfg, args.page, args.status, args.reason, args.by, today, revive_when=args.revive_when, project=args.project,
                                   promote_to=args.promote_to, promoted_to=args.promoted_to, keep=args.keep)
            run_plan(cfg, plan, git_dir, args.apply)
            return 0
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
        plan = plan_from_args(cfg, args, today)
        run_plan(cfg, plan, git_dir, args.apply)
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

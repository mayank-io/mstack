#!/usr/bin/env python3
"""Copy one named view from the project base template into every project and program base that lacks it.

A project base is any ``.base`` whose top-level filter is ``list(project).contains(link("<Prefix> - <name>"))``. The view
block is taken verbatim from the template (``Bases/Project Template.base`` unless ``--template`` says otherwise), with the
template's ``<name>`` placeholder replaced by the base's page name, and appended under ``views:`` (which every such base
keeps as its last top-level key). A base that already has a view of that name is left alone, so the run is idempotent.

    backfill_base_views.py [--config PATH] [--template Bases/Project Template.base] [--view Lessons] [--dry-run]

Prints ``{"view", "updated", "skipped", "bases"}`` on stdout. Exit codes: 0 done; 1 a base could not take the view (its
``views:`` is not last, or the template lacks the view); 2 bad arguments or config; 9 unexpected failure.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # sibling modules, also under python -I / -P

from portfolio_core import DEFAULT_CONFIG, Change, PortfolioError, load_config, read_exact, write_changes  # noqa: E402

DEFAULT_PREFIXES = ("Project - ", "Program - ")


def filter_rx(prefixes: tuple[str, ...] = DEFAULT_PREFIXES) -> re.Pattern[str]:
    """The top-level filter of a project or program base, for the configured page prefixes."""
    alt = "|".join(re.escape(p) for p in prefixes)
    return re.compile(r'list\(project\)\.contains\(link\("(?:' + alt + r')([^"]+)"\)\)')
VIEW_START_RX = re.compile(r"^  - type: ")
TOP_KEY_RX = re.compile(r"^[A-Za-z]")


def extract_view(template_text: str, view: str) -> str:
    """The ``  - type: …`` block of the template whose ``name:`` is ``view``, newline-terminated."""
    lines = template_text.split("\n")
    name_at = next((i for i, ln in enumerate(lines) if ln.strip() == f"name: {view}"), None)
    if name_at is None:
        raise PortfolioError(1, f"the template has no view named {view!r}")
    start = next((i for i in range(name_at, -1, -1) if VIEW_START_RX.match(lines[i])), None)
    if start is None:
        raise PortfolioError(1, f"the view {view!r} is not inside a '  - type:' block")
    end = next((i for i in range(start + 1, len(lines)) if VIEW_START_RX.match(lines[i]) or TOP_KEY_RX.match(lines[i])), len(lines))
    block = "\n".join(lines[start:end]).rstrip("\n")
    return block + "\n"


def page_name(base_text: str, prefixes: tuple[str, ...] = DEFAULT_PREFIXES) -> str | None:
    m = filter_rx(prefixes).search(base_text)
    return m.group(1) if m else None


def has_view(base_text: str, view: str) -> bool:
    return any(ln.strip() == f"name: {view}" for ln in base_text.split("\n"))


def add_view(base_text: str, block: str, name: str, view: str) -> str:
    lines = base_text.split("\n")
    views_at = next((i for i, ln in enumerate(lines) if ln.rstrip() == "views:"), None)
    if views_at is None:
        raise PortfolioError(1, "no views: key")
    if any(TOP_KEY_RX.match(ln) for ln in lines[views_at + 1:]):
        raise PortfolioError(1, "views: is not the last top-level key; the view cannot be appended safely")
    body = base_text.rstrip("\n") + "\n\n" + block.replace("<name>", name)
    assert has_view(body, view)
    return body


def backfill(bases_dir: Path, template: Path, view: str, *, dry_run: bool, prefixes: tuple[str, ...] = DEFAULT_PREFIXES) -> dict:
    block = extract_view(read_exact(template), view)
    changes: list[Change] = []
    report: dict = {"view": view, "updated": 0, "skipped": 0, "bases": []}
    errors: list[str] = []
    for path in sorted(bases_dir.glob("*.base")):
        if path.resolve() == template.resolve():
            continue
        text = read_exact(path)
        name = page_name(text, prefixes)
        if name is None:
            continue
        if has_view(text, view):
            report["skipped"] += 1
            continue
        try:
            changes.append(Change(path, text, add_view(text, block, name, view)))
        except PortfolioError as e:
            errors.append(f"{path.name}: {e}")
            continue
        report["updated"] += 1
        report["bases"].append(path.name)
    if errors:
        raise PortfolioError(1, "; ".join(errors))
    if changes and not dry_run:
        write_changes(changes)
    report["dry_run"] = dry_run
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="backfill_base_views.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--template", default="Bases/Project Template.base", help="vault-relative path of the base holding the view")
    ap.add_argument("--view", default="Lessons")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
        template = cfg.vault / args.template
        if not template.resolve().is_relative_to(cfg.vault.resolve()):
            raise PortfolioError(2, f"--template must stay inside the vault: {args.template}")
        if not template.is_file():
            raise PortfolioError(2, f"template not found: {template}")
        out = backfill(template.parent, template, args.view, dry_run=args.dry_run, prefixes=(cfg.project_prefix, cfg.program_prefix))
        json.dump(out, sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
        return 0
    except PortfolioError as e:
        print(f"backfill_base_views: {e}", file=sys.stderr)
        return e.code
    except Exception:   # noqa: BLE001
        traceback.print_exc()
        return 9


if __name__ == "__main__":
    sys.exit(main())

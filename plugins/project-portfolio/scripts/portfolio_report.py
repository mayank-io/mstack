"""Reports for the project-portfolio plugin: the page inventory, ``lint`` and ``register``.

Reads pages through :mod:`portfolio_core`; writes nothing itself (``register`` hands a ``Change`` back to the CLI).
"""
from __future__ import annotations

import datetime as dt
import functools
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NamedTuple

from portfolio_core import (
    PAGE_TYPES, Change, Config, FenceTracker, NoFrontmatter, Page, PortfolioError, ensure_projects_readable,
    escape_cell, heading_level, newest_history_row, parse_link_target, read_exact, run_git, same_file, scrubbed_git_env,
)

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


_CONTRACT_CACHE: dict[tuple[Path, int], RepoContract] = {}   # cleared at the start of every lint and register run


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
    _CONTRACT_CACHE.clear()
    read_last_commit_date.cache_clear()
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
        what = "unreadable" if e.code == 4 else "malformed"
        out.append(Finding("ERROR", name, "repo", f"PROJECT.md in {entry} is {what}: {e}"))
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
        if top.returncode != 0 or not same_file(Path(top.stdout.strip()), repo):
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
    _CONTRACT_CACHE.clear()          # caches live for one run, so a long-lived importer never sees a stale commit date
    read_last_commit_date.cache_clear()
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


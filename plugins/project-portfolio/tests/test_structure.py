"""Tests for portfolio_structure.py (M4 phase 7b): the structure-signal collectors, the rolling store and the backfill.

The fixture ``tests/fixtures/vault-structure/`` is synthetic (no private names): six weekly snapshots of ``Project - Alpha``,
static pages for Beta, Gamma and three programs, and ``weeks.json`` with each week's task counts, commits and routed queue
rows plus the hand values of the plan's per-week table (§4.2). Each test builds a throwaway vault and repos under tmp_path.
"""
from __future__ import annotations

import json
import re
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import portfolio as pf  # noqa: E402
import portfolio_core as pc  # noqa: E402
import portfolio_structure as ps  # noqa: E402
import portfolio_weekly as pw  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "vault-structure"
SPEC = json.loads((FIX / "weeks.json").read_text())
WEEKS = list(SPEC["weeks"])
REPO_ROOT = Path(__file__).resolve().parents[3]
GIT_ENV = dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
ZERO = {"moved": False, "milestone_moved": False, "repo_dirs": {}, "commits": 0, "homes": 0, "people": [], "capture_tokens": {}, "tasks": 0,
        "state_lines": 0, "parked": False, "backfilled": False}


def git(cwd: Path, *args: str, date: str | None = None) -> None:
    env = dict(GIT_ENV)
    if date:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"{date}T12:00:00"
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr


def build(tmp: Path) -> tuple[Path, Path]:
    """The fixture vault at its W44 state with every commit of the six weeks made. Returns (vault, config path)."""
    vault = tmp / "vault"
    for d in ("Notes/Projects/Tasks", "Notes/Projects/Ideas", "Notes/Projects/Lessons", "Notes/Projects/Archived", "Daily Notes", "Templates"):
        (vault / d).mkdir(parents=True)
    (vault / "Templates/Daily Note Template.md").write_text("---\ntags: [daily]\n---\n## Notes\n\n## Tomorrow\n")
    for sub, dest in (("pages", "Notes/Projects"), ("people", "Notes/People"), ("notes", "Clippings")):
        (vault / dest).mkdir(parents=True, exist_ok=True)
        for src in sorted((FIX / sub).glob("*.md")):
            (vault / dest / src.name).write_text(src.read_text().replace("{root}", str(tmp)))
    for name in SPEC["repos"]:
        repo = tmp / name
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        (repo / "README.md").write_text("seed\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "seed", date="2026-10-01")
    commits = sorted((c for w in WEEKS for c in SPEC["weeks"][w]["commits"]), key=lambda c: c[1])
    for i, (name, date, files) in enumerate(commits):
        repo = tmp / name
        for f in files:
            (repo / f).parent.mkdir(parents=True, exist_ok=True)
            (repo / f).write_text(f"change {i}\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"change {i}", date=date)
    cfg = tmp / "config.toml"
    cfg.write_text(f'''
[vault]
path = "{vault}"
git_dir = ""
projects_dir = "Notes/Projects"
archived_dir = "Notes/Projects/Archived"
daily_notes_dir = "Daily Notes"
daily_notes_heading = "## Notes"
register_page = "Notes/Projects/Project Portfolio.md"
[pages]
project_prefix = "Project - "
program_prefix = "Program - "
[vocab]
statuses = ["active", "paused", "icebox", "completed", "archived"]
areas = ["personal", "family", "work"]
history_heading = "## Status history"
inputs_heading = "## Inputs"
''')
    set_week(vault, tmp, WEEKS[0])
    return vault, cfg


TASK_STATUSES = ("todo", "done", "in-progress")


def set_week(vault: Path, tmp: Path, week: str) -> Path:
    """Alpha's page and every task note as they stood in ``week``; writes the week's queue pack and returns its path."""
    (vault / "Notes/Projects/Project - Alpha.md").write_text((FIX / "alpha" / f"{week}.md").read_text().replace("{root}", str(tmp)))
    tasks = vault / "Notes/Projects/Tasks"
    shutil.rmtree(tasks)
    tasks.mkdir()
    for page, n in SPEC["weeks"][week]["tasks"].items():
        short = page.split(" - ", 1)[1]
        for i in range(n):
            (tasks / f"{short} task {i + 1}.md").write_text(f'---\ntype: task\nproject: "[[{page}]]"\nstatus: {TASK_STATUSES[i % 3]}\ncreated: 2026-10-01\n---\n\n# t\n')
        (tasks / f"{short} dropped task.md").write_text(f'---\ntype: task\nproject: "[[{page}]]"\nstatus: dropped\ncreated: 2026-10-01\n---\n\n# t\n')
    queue = tmp / f"queue-{week}.json"
    queue.write_text(json.dumps({"held": [], "routed": SPEC["weeks"][week]["routed"]}))
    return queue


def run(cfg: Path, *args: str, today: str) -> tuple[int, str, str]:
    import io
    from contextlib import redirect_stderr, redirect_stdout
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = pf.main(["--config", str(cfg), "--today", today, "weekly", *args])
    return rc, out.getvalue(), err.getvalue()


def render_week(cfg: Path, vault: Path, tmp: Path, week: str, *extra: str) -> tuple[int, str, str]:
    queue = set_week(vault, tmp, week)
    sunday = pw.parse_week(week).sunday.isoformat()
    return run(cfg, "--week", week, "--now", f"{sunday}T18:00", "--queue-pack", str(queue), *extra, today=sunday)


@pytest.fixture(scope="module")
def rendered(tmp_path_factory):
    """Six weekly renders with --apply, W44 to W49, each writing its row into the store; the vault is left at W49."""
    tmp = tmp_path_factory.mktemp("structure")
    vault, cfg = build(tmp)
    collected = {}
    for week in WEEKS:
        queue = set_week(vault, tmp, week)
        c = pc.load_config(cfg)
        collected[week] = pw.collect(c, pw.parse_week(week), pw.load_queue_pack(queue), pw.parse_week(week).sunday.isoformat(), None)
        rc, _, err = render_week(cfg, vault, tmp, week, "--apply")
        assert rc == 0, err
    weeks, _ = ps.load_store(pc.load_config(cfg))
    return {"tmp": tmp, "vault": vault, "cfg": cfg, "store": weeks, "collected": collected}


# ------------------------------------------------------------ §4.2 per-week table: Alpha (6), Beta and Gamma (2)
@pytest.mark.parametrize("week", WEEKS)
def test_collect_alpha_row_per_week(rendered, week):
    want = SPEC["expected"]["Project - Alpha"][week]
    row = rendered["store"][week]["Project - Alpha"]
    got = {k: getattr(row, k) for k in want}
    assert got == want
    assert (row.type, row.program, row.status, row.homes, row.parked, row.backfilled) == ("project", "Program - Omega", "active", 1, False, False)
    assert row.moved == want["milestone_moved"]   # Alpha's only history rows in these weeks are milestone moves
    assert rendered["collected"][week].signals["Project - Alpha"] == row   # what the render stored is what collect saw


def test_collect_beta_rows_every_week(rendered):
    for week in WEEKS:
        row = rendered["store"][week]["Project - Beta"]
        commits = 1 if week in ("2026-W45", "2026-W48") else 0
        assert (row.milestone, row.milestone_moved, row.moved, row.homes, row.people, row.capture_tokens, row.tasks, row.state_lines) == \
            ("Beta v1", False, False, 2, [], {}, 5, 12), week
        assert row.repo_dirs == ({"beta-api": ["src"]} if commits else {}) and row.commits == commits, week


def test_collect_gamma_and_program_rows_are_empty(rendered):
    for week in WEEKS:
        rows = rendered["store"][week]
        gamma = rows["Project - Gamma"]
        assert {k: getattr(gamma, k) for k in ZERO} == ZERO and gamma.milestone == "" and gamma.program == "", week
        for prog in ("Program - Omega", "Program - Delta", "Program - Epsilon"):
            assert rows[prog].type == "program" and rows[prog].status == "" and rows[prog].commits == 0, (week, prog)
        assert rows["Project - Delta One"].program == "Program - Delta" and rows["Project - Epsilon Solo"].program == "Program - Epsilon"


def test_collect_store_window_holds_the_earlier_weeks_only(rendered):
    data = rendered["collected"]["2026-W49"]
    assert sorted(data.store_window) == WEEKS[:5]   # W44 to W48; W49's own rows are never in its window
    assert data.store_window["2026-W46"]["Project - Alpha"] == rendered["store"]["2026-W46"]["Project - Alpha"]
    assert rendered["collected"]["2026-W44"].store_window == {}


def test_collect_subject_token_rules():
    leaf, types = {"alpha", "beta"}, {"todo", "task", "idea"}
    assert ps.subject_token("sorter: jam", leaf, types) == "sorter"
    assert ps.subject_token("Todo, Sorter: retune", leaf, types) == "sorter"     # the scope word of "Type, scope: title", casefolded
    assert ps.subject_token("Re: Fwd: sorter: again", leaf, types) == "sorter"
    assert ps.subject_token("Idea: a vendor", leaf, types) is None                # a type word is no token
    assert ps.subject_token("https://example.com/x", leaf, types) is None         # a URL scheme is no token
    assert ps.subject_token("Re: 10:30 sync", leaf, types) is None                # a token starts with a letter
    assert ps.subject_token("Alpha belt jam", leaf, types) == "alpha"             # first word naming a leaf page
    assert ps.subject_token("Call about the demo", leaf, types) is None


def test_collect_token_naming_the_target_page_is_its_scope_not_a_stream(rendered):
    data = rendered["collected"]["2026-W47"]   # "Todo, alpha: tidy the belt" routed to Alpha, "Re: 10:30 sync" in W45
    assert data.signals["Project - Alpha"].capture_tokens == {"sorter": 1}
    assert rendered["collected"]["2026-W45"].signals["Project - Alpha"].capture_tokens == {}


def test_collect_subject_people_resolve_to_person_pages():
    people = ps.VaultNotes(people={"client a": "@Client A", "ca lead": "@Client A", "partner b": "@Partner B"},
                           persons={"@client a": "@Client A", "@partner b": "@Partner B"})
    assert ps.subject_people("@Client A Re Pricing Deck", people) == ["@Client A"]          # the longest known name, not the whole run
    assert ps.subject_people("@Unknown Person Re Pricing", people) == []                     # no person page: dropped
    assert ps.subject_people("Call with @CA Lead about [[@partner b|B]] and @jdoe, mail x@example.com", people) == ["@Partner B", "@Client A"]
    assert ps.subject_people("[[@Vendor Co]] and [[@synthhandle - Some title]] and @Vendor", people) == []
    assert ps.subject_people("ping @Client; A team", people) == [] and ps.subject_people("@Client A, then", people) == ["@Client A"]   # a mention stops at ;
    assert ps.person_links("[[@One]] [[ @Two#Clippings ]] [[@One]] [[Not a person]]") == ["@One", "@Two"]


def test_collect_page_people_skip_company_pages_and_inputs_authors(rendered):
    assert rendered["collected"]["2026-W47"].signals["Project - Alpha"].people == ["@Partner B"]   # [[@Vendor Co]] is a company
    assert rendered["collected"]["2026-W45"].signals["Project - Alpha"].people == []               # [[@Author X]] sits under ## Inputs
    beta = rendered["collected"]["2026-W49"].projects
    assert next(p for p in beta if p.name == "Project - Beta").people == []   # [[@synthhandle - Some title]] is a type: clipping note
    assert all(r["Project - Beta"].people == [] for r in rendered["store"].values())


def test_collect_one_mail_counts_once_per_page(tmp_path):
    vault, cfg = build(tmp_path)
    c = pc.load_config(cfg)

    def signals(rows):
        return pw.collect(c, pw.parse_week("2026-W49"), {"held": [], "routed": rows}, "2026-12-06", None).signals

    child = lambda i, **kw: dict({"id": i, "subject": "sorter: three captures from @Partner B", "scope": "Project - Alpha"}, **kw)
    got = signals([child(7), child(7), child(7)])   # the M3.5 split: three children carry the mail's id and subject
    assert got["Project - Alpha"].capture_tokens == {"sorter": 1} and "@Partner B" in got["Project - Alpha"].people
    assert signals([child(7), child(7), child("8")])["Project - Alpha"].capture_tokens == {"sorter": 2}   # a second mail
    got = signals([child(9), child(9, scope="Project - Beta")])   # one mail filed to two pages: one each
    assert got["Project - Alpha"].capture_tokens == {"sorter": 1} and got["Project - Beta"].capture_tokens == {"sorter": 1}
    with pytest.raises(pc.PortfolioError) as e:
        pw.validate_queue_pack({"routed": [{"subject": "sorter: no id", "scope": "Project - Alpha"}]})
    assert e.value.code == 2


def routed_pages(cfg: Path, rows: list[dict]) -> list[list[str]]:
    data = pw.collect(pc.load_config(cfg), pw.parse_week("2026-W49"), {"held": [], "routed": rows}, "2026-12-06", None)
    return [r["pages"] for r in data.routed_rows]


def test_collect_routed_target_prefers_the_filed_notes_project(tmp_path):
    vault, cfg = build(tmp_path)
    got = routed_pages(cfg, [
        {"id": 1, "subject": "sorter: a", "scope": "Project - Beta", "note": "Sorter follow-up"},     # note wins over a stale scope; listed twice, counted once; program dropped
        {"id": 2, "subject": "sorter: b", "scope": "Project - Beta", "note": "Not a filed note"},     # missing note: the scope
        {"id": 3, "subject": "sorter: c", "scope": "Project - Beta", "note": "Omega only note"},      # the note names only a program: the scope
        {"id": 4, "subject": "sorter: d", "scope": "Project - Beta", "note": None},
        {"id": 5, "subject": "sorter: e", "scope": "Project - Beta"},
    ])
    assert got == [["Project - Alpha"], ["Project - Beta"], ["Project - Beta"], ["Project - Beta"], ["Project - Beta"]]
    (vault / "Clippings/Broken note.md").write_text("---\nproject: [unclosed\n")   # unreadable frontmatter: the scope
    assert routed_pages(cfg, [{"id": 6, "subject": "s", "scope": "Project - Beta", "note": "Broken note"}]) == [["Project - Beta"]]


def test_collect_signals_refuses_another_weeks_data(rendered):
    with pytest.raises(pc.PortfolioError):
        ps.collect_signals(rendered["collected"]["2026-W48"], "2026-W49")


# ------------------------------------------------------------ store: round trip and trim (2), malformed (1), umask (1)
def test_store_round_trip_and_unknown_keys(rendered):
    cfg = pc.load_config(rendered["cfg"])
    text = ps.dump_store(rendered["store"])
    weeks, before = ps.load_store(cfg, text)
    assert weeks == rendered["store"] and before == text
    raw = json.loads(text)
    raw["weeks"]["2026-W44"]["Project - Alpha"]["later_field"] = 1   # a key from a later version is dropped, not refused
    assert ps.load_store(cfg, json.dumps(raw))[0]["2026-W44"]["Project - Alpha"] == rendered["store"]["2026-W44"]["Project - Alpha"]


def test_store_keeps_the_newest_keep_weeks(tmp_path):
    vault, cfg = build(tmp_path)
    c = pc.load_config(cfg)
    assert c.structure.keep_weeks == 12
    row = ps.SignalRow("project", "", "active", False, "", False)
    seeded = {f"2026-W{n:02d}": {"Project - Gamma": row} for n in range(30, 44)}   # 14 earlier weeks
    store = ps.store_path(c)
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(ps.dump_store(seeded))
    rc, _, err = render_week(cfg, vault, tmp_path, "2026-W44", "--apply")
    assert rc == 0, err
    weeks, _ = ps.load_store(c)
    assert sorted(weeks) == [f"2026-W{n:02d}" for n in range(33, 45)]   # 12 weeks: the oldest two dropped, W44 added
    assert ps.append_week(weeks, "2026-W45", {}, 3) == {"2026-W43": weeks["2026-W43"], "2026-W44": weeks["2026-W44"], "2026-W45": {}}
    other = ps.SignalRow("project", "", "active", True, "x", True)
    assert ps.append_week(weeks, "2026-W44", {"Project - Gamma": other}, 12)["2026-W44"]["Project - Gamma"] == weeks["2026-W44"]["Project - Gamma"]   # a rendered row is kept


@pytest.mark.parametrize("bad", ["{not json", "[]", '{"version": 2, "weeks": {}}', '{"version": 1, "weeks": {"week 9": {}}}',
                                 '{"version": 1, "weeks": {"2026-W44": {"Project - Alpha": {"type": "project"}}}}',
                                 '{"version": 1, "weeks": {"2026-W44": {"Project - Alpha": {"type": "project", "program": "", "status": "", "moved": 1, '
                                 '"milestone": "", "milestone_moved": false, "repo_dirs": {}, "commits": 0, "homes": 0, "people": [], "capture_tokens": {}, '
                                 '"tasks": 0, "state_lines": 0, "parked": false, "backfilled": false}}}}'])
def test_store_malformed_is_exit_4_and_one_hygiene_line_with_the_file_left(tmp_path, bad):
    vault, cfg = build(tmp_path)
    c = pc.load_config(cfg)
    store = ps.store_path(c)
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(bad)
    with pytest.raises(pc.PortfolioError) as e:
        ps.load_store(c)
    assert e.value.code == 4
    rc, _, err = render_week(cfg, vault, tmp_path, "2026-W44", "--apply")
    assert rc == 0, err
    report = (vault / "Notes/Projects/Weekly/Weekly 2026-W44.md").read_text()
    assert sum(1 for ln in report.split("\n") if ln.startswith("- structure signals: ")) == 1
    assert store.read_text() == bad


def test_store_file_mode_is_0644_under_a_pinned_umask(tmp_path, monkeypatch):
    vault, cfg = build(tmp_path)
    monkeypatch.setattr(pc, "UMASK", 0o022)
    rc, _, err = render_week(cfg, vault, tmp_path, "2026-W44", "--apply")
    assert rc == 0, err
    store = ps.store_path(pc.load_config(cfg))
    assert store.stat().st_mode & 0o777 == 0o644
    rc, _, err = render_week(cfg, vault, tmp_path, "2026-W44", "--apply", "--force")   # a rewrite keeps the mode
    assert rc == 0, err
    assert store.stat().st_mode & 0o777 == 0o644


def test_force_rerender_keeps_the_rendered_row_of_a_past_week(tmp_path):
    vault, cfg = build(tmp_path)
    rc, _, err = render_week(cfg, vault, tmp_path, "2026-W48", "--apply")
    assert rc == 0, err
    c = pc.load_config(cfg)
    first = ps.load_store(c)[0]["2026-W48"]
    set_week(vault, tmp_path, "2026-W49")   # the vault moves on; a --force of W48 must not record today's state as W48's
    rc, _, err = run(cfg, "--week", "2026-W48", "--now", "2026-12-06T18:00", "--apply", "--force", today="2026-12-06")
    assert rc == 0, err
    assert ps.load_store(c)[0]["2026-W48"] == first and first["Project - Alpha"].tasks == 13


def test_collect_git_paths_with_a_quote_and_a_tab_are_unquoted(tmp_path):
    vault, cfg = build(tmp_path)
    repo = tmp_path / "alpha-ops"
    odd = repo / 'we"ird\tdir'
    odd.mkdir()
    (odd / "f.txt").write_text("x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "odd path", date="2026-12-05")
    queue = set_week(vault, tmp_path, "2026-W49")
    data = pw.collect(pc.load_config(cfg), pw.parse_week("2026-W49"), pw.load_queue_pack(queue), "2026-12-06", None)
    assert data.signals["Project - Alpha"].repo_dirs == {"alpha-ops": ["sorter", 'we"ird\tdir']}
    assert pw.unquote_git_path('"a\\303\\251\\\\b"') == "a\u00e9\\b" and pw.unquote_git_path("plain/name") == "plain/name"


def test_collect_repo_keys_are_unique_and_homes_deduplicated(tmp_path):
    vault, cfg = build(tmp_path)
    for parent in ("one", "two"):
        repo = tmp_path / parent / "tool"
        repo.mkdir(parents=True)
        git(repo, "init", "-q", "-b", "main")
        (repo / "src").mkdir()
        (repo / "src/x.py").write_text(parent)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "x", date="2026-12-02")
    gamma = vault / "Notes/Projects/Project - Gamma.md"
    a, b = tmp_path / "one/tool", tmp_path / "two/tool"
    gamma.write_text(gamma.read_text().replace("repos: []", f"repos:\n  - {a}\n  - {b}\n  - {a}/\n  - public-label"))
    queue = set_week(vault, tmp_path, "2026-W49")
    data = pw.collect(pc.load_config(cfg), pw.parse_week("2026-W49"), pw.load_queue_pack(queue), "2026-12-06", None)
    row = data.signals["Project - Gamma"]
    assert row.homes == 3 and row.commits == 2   # one/tool twice is one home; the bare label is a home of its own
    assert len(row.repo_dirs) == 2 and all(k.startswith("tool-") and len(k) == 11 and v == ["src"] for k, v in row.repo_dirs.items())
    assert data.signals["Project - Alpha"].repo_dirs == {"alpha-ops": ["sorter"]}   # a unique name stays bare


def test_from_pack_apply_rederives_the_store_hygiene_line(tmp_path):
    vault, cfg = build(tmp_path)
    c = pc.load_config(cfg)
    store = ps.store_path(c)
    store.parent.mkdir(parents=True, exist_ok=True)
    report = vault / "Notes/Projects/Weekly/Weekly 2026-W44.md"
    note_lines = lambda: [ln for ln in report.read_text().split("\n") if ln.startswith("- structure signals: ")]
    pack = tmp_path / "pack.json"
    store.write_text("{not json")   # frozen while malformed, fixed before the write: the line goes and the row is written
    rc, _, err = render_week(cfg, vault, tmp_path, "2026-W44", "--pack-out", str(pack))
    assert rc == 0, err
    assert any(h.startswith("structure signals: ") for h in json.loads(pack.read_text())["hygiene"])
    store.unlink()
    rc, _, err = run(cfg, "--week", "2026-W44", "--now", "2026-11-01T18:00", "--from-pack", str(pack), "--apply", today="2026-11-01")
    assert rc == 0, err
    assert note_lines() == [] and "2026-W44" in ps.load_store(c)[0]
    report.unlink()
    store.unlink()
    rc, _, err = render_week(cfg, vault, tmp_path, "2026-W44", "--pack-out", str(pack))   # frozen clean, malformed before the write: the line comes
    assert rc == 0, err
    store.write_text("{not json")
    rc, _, err = run(cfg, "--week", "2026-W44", "--now", "2026-11-01T18:00", "--from-pack", str(pack), "--apply", today="2026-11-01")
    assert rc == 0, err
    assert len(note_lines()) == 1 and store.read_text() == "{not json"


# ------------------------------------------------------------ --from-pack (1), backfill (1)
def test_from_pack_with_a_changed_store_rebuilds_the_same_proposals_and_stores_the_frozen_rows(tmp_path):
    vault, cfg = build(tmp_path)
    for week in WEEKS[:5]:
        rc, _, err = render_week(cfg, vault, tmp_path, week, "--apply")
        assert rc == 0, err
    pack = tmp_path / "pack.json"
    rc, out1, err = render_week(cfg, vault, tmp_path, "2026-W49", "--pack-out", str(pack), "--json")
    assert rc == 0, err
    frozen = pw.WeeklyData.from_json(pack.read_text())
    assert frozen.pack_version == 3 and sorted(frozen.store_window) == WEEKS[:5] and frozen.signals["Project - Alpha"].commits == 5
    c = pc.load_config(cfg)
    store = ps.store_path(c)
    weeks, _ = ps.load_store(c)
    weeks["2026-W46"]["Project - Alpha"].capture_tokens = {"other": 9}   # the store changes on disk after the freeze
    del weeks["2026-W44"]
    store.write_text(ps.dump_store(weeks))
    (vault / "Notes/Projects/Project - Alpha.md").write_text((FIX / "alpha" / "2026-W44.md").read_text().replace("{root}", str(tmp_path)))
    sunday = "2026-12-06"
    rc, out2, err = run(cfg, "--week", "2026-W49", "--now", f"{sunday}T18:00", "--from-pack", str(pack), "--json", today=sunday)
    assert rc == 0, err
    # in 7b no proposal reads the signals, so this equality holds trivially; it becomes the real check once the scorer reads
    # store_window (7c/7e). The round-trip checks below are what 7b pins: the pack, not the disk, carries the window.
    assert json.loads(out2)["proposals"] == json.loads(out1)["proposals"] != []
    again = pw.WeeklyData.from_json(pack.read_text())
    assert again.signals == frozen.signals and again.store_window == frozen.store_window
    rc, _, err = run(cfg, "--week", "2026-W49", "--now", f"{sunday}T18:00", "--from-pack", str(pack), "--apply", today=sunday)
    assert rc == 0, err
    stored, _ = ps.load_store(c)
    assert stored["2026-W49"] == frozen.signals                      # the pack's rows, not a re-collection of the changed page
    assert stored["2026-W46"]["Project - Alpha"].capture_tokens == {"other": 9} and "2026-W44" not in stored   # earlier rows untouched


def test_backfill_row_writes_backfilled_rows_from_history_and_git(tmp_path):
    vault, cfg = build(tmp_path)
    set_week(vault, tmp_path, "2026-W49")   # today's state: the backfill reads history and git for the week, the rest as of today
    c = pc.load_config(cfg)
    rows = ps.backfill_row(c, "2026-W48")
    alpha = rows["Project - Alpha"]
    assert alpha.backfilled and alpha.milestone == "Audit alpha A0" and not alpha.milestone_moved and not alpha.moved
    assert (alpha.repo_dirs, alpha.commits, alpha.homes, alpha.capture_tokens) == ({"alpha-ops": ["ops"]}, 1, 1, {})
    assert (alpha.tasks, alpha.state_lines, alpha.people) == (14, 24, [])   # as of today
    assert ps.backfill_row(c, "2026-W46")["Project - Alpha"].milestone_moved
    weeks, _ = ps.load_store(c)
    assert sorted(weeks) == ["2026-W46", "2026-W48"] and all(r.backfilled for w in weeks.values() for r in w.values())
    assert weeks["2026-W48"] == rows
    ps.backfill_row(c, "2026-W48")   # a backfilled week can be backfilled again
    rc, _, err = render_week(cfg, vault, tmp_path, "2026-W48", "--apply")   # a render replaces the backfilled rows
    assert rc == 0, err
    assert not ps.load_store(c)[0]["2026-W48"]["Project - Alpha"].backfilled
    with pytest.raises(pc.PortfolioError) as e:
        ps.backfill_row(c, "2026-W48")
    assert e.value.code == 3


def test_backfill_milestone_before_every_row_and_git_failure(tmp_path):
    vault, cfg = build(tmp_path)
    set_week(vault, tmp_path, "2026-W49")
    gamma = vault / "Notes/Projects/Project - Gamma.md"
    gamma.write_text(gamma.read_text().replace("|---|---|---|---|---|\n", "|---|---|---|---|---|\n| 2026-11-11 | milestone: Old aim | milestone: New aim | x | user |\n"))
    c = pc.load_config(cfg)
    rows = ps.backfill_row(c, "2026-W43")
    assert rows["Project - Alpha"].milestone == ""             # before Alpha's first milestone row, whose From is empty
    assert rows["Project - Gamma"].milestone == "Old aim"      # before Gamma's only row: its From value, not today's "New aim"
    assert rows["Project - Beta"].milestone == "Beta v1"       # no milestone row at all: today's value
    shutil.rmtree(tmp_path / "beta-web")
    with pytest.raises(pc.PortfolioError) as e:
        ps.backfill_row(c, "2026-W44")
    assert e.value.code == 6 and "beta-web" in str(e.value) and "2026-W44" not in ps.load_store(c)[0]


# ------------------------------------------------------------ fixture privacy (1)
def test_fixture_privacy_scan_passes():
    # --no-private-terms: CI has no terms file, so this is a structural check (paths, emails, phone numbers); the pre-commit
    # scan, which reads the private terms, is the privacy gate
    files = [str(p) for p in sorted(FIX.rglob("*")) if p.is_file()] + [str(Path(__file__)), str(Path(ps.__file__))]
    r = subprocess.run([sys.executable, str(REPO_ROOT / "scripts/check_personal_data.py"), "--no-private-terms", *files],
                       cwd=str(REPO_ROOT), capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


# ------------------------------------------------------------ outside review: encoding, symlinks, NFC, aliases, keys
def add_raw_commit(repo: Path, raw_path: bytes, date: str) -> None:
    """A commit adding ``raw_path`` (any bytes, which the file system itself may refuse) through the index alone."""
    env = dict(GIT_ENV, GIT_AUTHOR_DATE=f"{date}T12:00:00", GIT_COMMITTER_DATE=f"{date}T12:00:00")
    blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=str(repo), input=b"x\n", capture_output=True, env=env, check=True).stdout.strip()
    subprocess.run([b"git", b"update-index", b"--add", b"--cacheinfo", b"100644," + blob + b"," + raw_path], cwd=str(repo), env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "raw path"], cwd=str(repo), env=env, check=True)


def test_collect_non_utf8_git_paths_raw_and_c_quoted(tmp_path):
    vault, cfg = build(tmp_path)
    repo = tmp_path / "alpha-ops"
    add_raw_commit(repo, b"caf\xe9/x.txt", "2026-12-02")          # printed raw under core.quotePath=false
    add_raw_commit(repo, b'q"caf\xe9/y.txt', "2026-12-03")        # a quote makes git C-quote the name
    assert pw.unquote_git_path('"caf\\351/x"') == "caf�/x"
    rc, _, err = render_week(cfg, vault, tmp_path, "2026-W49", "--apply")   # the store and the pack are written as UTF-8 without error
    assert rc == 0, err
    dirs = ps.load_store(pc.load_config(cfg))[0]["2026-W49"]["Project - Alpha"].repo_dirs["alpha-ops"]
    assert dirs == ["caf�", 'q"caf�', "sorter"]


def test_index_and_store_never_follow_a_symlink_out_of_the_vault(tmp_path):
    vault, cfg = build(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "@Ghost.md").write_text("---\ntype: person\n---\n\n# @Ghost\n")
    (vault / "Notes/People/@Ghost.md").symlink_to(outside / "@Ghost.md")
    index = ps.index_vault(pc.load_config(cfg), [])
    assert "@Ghost" not in index.paths and index.person("@Ghost") is None and index.person("@Client A") == "@Client A"
    c = pc.load_config(cfg)
    real = outside / "store.json"
    real.write_text(ps.dump_store({}))
    store = ps.store_path(c)
    store.parent.mkdir(parents=True, exist_ok=True)
    store.symlink_to(real)
    with pytest.raises(pc.PortfolioError) as e:
        ps.load_store(c)
    assert e.value.code == 4 and "symlink" in str(e.value)
    # a render never reaches the loader with a symlinked store: the config check of 7a refuses it first (exit 2), and writes nothing
    rc, _, err = render_week(cfg, vault, tmp_path, "2026-W44", "--apply")
    assert rc == 2 and "symlink" in err
    assert store.is_symlink() and real.read_text() == ps.dump_store({}) and not (vault / "Notes/Projects/Weekly/Weekly 2026-W44.md").exists()


def test_force_rerender_never_adds_a_page_created_after_the_week(tmp_path):
    vault, cfg = build(tmp_path)
    rc, _, err = render_week(cfg, vault, tmp_path, "2026-W48", "--apply")
    assert rc == 0, err
    late = vault / "Notes/Projects/Project - Late.md"
    late.write_text((FIX / "pages/Project - Gamma.md").read_text().replace("Project - Gamma", "Project - Late").replace("Gamma", "Late"))
    c = pc.load_config(cfg)
    before = ps.store_path(c).read_text()
    rc, _, err = run(cfg, "--week", "2026-W48", "--now", "2026-12-06T18:00", "--apply", "--force", today="2026-12-06")
    assert rc == 0, err
    assert ps.store_path(c).read_text() == before and "Project - Late" not in ps.load_store(c)[0]["2026-W48"]


def test_person_links_resolve_nfd_names_case_insensitively(tmp_path):
    import unicodedata
    vault, cfg = build(tmp_path)
    nfd = unicodedata.normalize("NFD", "@José Ñ")
    (vault / "Notes/People" / f"{nfd}.md").write_text("---\ntype: person\naliases:\n  - JN\n---\n\n# x\n")
    (vault / "Clippings" / (unicodedata.normalize("NFD", "Café note") + ".md")).write_text('---\ntype: idea\nproject: "[[Project - Gamma]]"\n---\n')
    gamma = vault / "Notes/Projects/Project - Gamma.md"
    gamma.write_text(gamma.read_text().replace("## Current State", "Met [[@josé ñ]].\n\n## Current State"))
    queue = {"held": [], "routed": [{"id": 1, "subject": "sorter: ask @jn", "scope": "Project - Beta", "note": "Café note"}]}
    data = pw.collect(pc.load_config(cfg), pw.parse_week("2026-W49"), queue, "2026-12-06", None)
    assert data.signals["Project - Gamma"].people == ["@José Ñ"]          # the canonical NFC stem, from a lower-case link
    assert data.routed_rows[0]["pages"] == ["Project - Gamma"] and data.routed_rows[0]["people"] == ["@José Ñ"]


def test_person_alias_claimed_twice_or_shadowing_a_stem_names_nobody(tmp_path):
    vault, cfg = build(tmp_path)
    P = vault / "Notes/People"
    (P / "@First One.md").write_text("---\ntype: person\naliases:\n  - Shared Name\n  - Second Two\n  - Solo\n---\n")
    (P / "@Second Two.md").write_text("---\ntype: person\naliases:\n  - Shared Name\n---\n")
    index = ps.index_vault(pc.load_config(cfg), [])
    assert "shared name" not in index.people                                    # two pages claim it
    assert index.people["second two"] == "@Second Two" and index.people["solo"] == "@First One"   # a stem beats another page's alias


def test_backfill_refuses_a_week_the_store_would_trim_and_skips_an_unchanged_write(tmp_path, monkeypatch):
    vault, cfg = build(tmp_path)
    set_week(vault, tmp_path, "2026-W49")
    c = pc.load_config(cfg)
    row = ps.SignalRow("project", "", "active", False, "", False, backfilled=True)
    store = ps.store_path(c)
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(ps.dump_store({f"2026-W{n:02d}": {"Project - Gamma": row} for n in range(38, 50)}))
    with pytest.raises(pc.PortfolioError) as e:
        ps.backfill_row(c, "2026-W30")
    assert e.value.code == 2 and "trimmed" in str(e.value)
    ps.backfill_row(c, "2026-W48")
    calls = []
    monkeypatch.setattr(ps, "write_changes", lambda changes: calls.append(changes))
    monkeypatch.setattr(ps, "tag_mirror", lambda *a: calls.append(a))
    ps.backfill_row(c, "2026-W48")
    assert calls == []


def test_repo_keys_canonical_and_scoped_to_their_project(tmp_path):
    vault, cfg = build(tmp_path)
    alias = tmp_path / "alias-of-alpha"
    alias.symlink_to(tmp_path / "alpha-ops")
    other = tmp_path / "elsewhere" / "alpha-ops"
    other.mkdir(parents=True)
    git(other, "init", "-q", "-b", "main")
    (other / "lib").mkdir()
    (other / "lib/z.py").write_text("z")
    git(other, "add", "-A")
    git(other, "commit", "-q", "-m", "z", date="2026-12-02")
    queue = set_week(vault, tmp_path, "2026-W49")
    alpha = vault / "Notes/Projects/Project - Alpha.md"
    alpha.write_text(alpha.read_text().replace(f"  - {tmp_path}/alpha-ops\n", f"  - {tmp_path}/alpha-ops\n  - {alias}\n"))
    gamma = vault / "Notes/Projects/Project - Gamma.md"
    gamma.write_text(gamma.read_text().replace("repos: []", f"repos:\n  - {other}"))
    data = pw.collect(pc.load_config(cfg), pw.parse_week("2026-W49"), pw.load_queue_pack(queue), "2026-12-06", None)
    a = data.signals["Project - Alpha"]
    assert (a.commits, a.homes, a.repo_dirs) == (5, 1, {"alpha-ops": ["sorter"]})   # the alias is the same repo; Gamma's namesake renames nothing
    assert data.signals["Project - Gamma"].repo_dirs == {"alpha-ops": ["lib"]}


def test_store_week_keys_and_version_are_strict(tmp_path):
    vault, cfg = build(tmp_path)
    c = pc.load_config(cfg)
    for bad in ('{"version": 1, "weeks": {"2027-W53": {}}}', '{"version": true, "weeks": {}}', '{"version": 1.0, "weeks": {}}'):
        with pytest.raises(pc.PortfolioError) as e:
            ps.load_store(c, bad)
        assert e.value.code == 4, bad
    assert ps.load_store(c, '{"version": 1, "weeks": {"2026-W53": {}}}')[0] == {"2026-W53": {}}


# ------------------------------------------------------------ weekly --signals-only through the CLI (2)
def test_signals_only_prints_the_rows_then_writes_them_with_apply(tmp_path):
    vault, cfg = build(tmp_path)
    set_week(vault, tmp_path, "2026-W49")
    c = pc.load_config(cfg)
    rc, out, err = run(cfg, "--signals-only", "--week", "2026-W48", "--json", today="2026-12-03")
    assert rc == 0, err
    dry = json.loads(out)
    assert (dry["result"], dry["apply"], dry["week"], dry["backfilled"]) == ("rows", False, "2026-W48", True)
    assert dry["rows"]["Project - Alpha"]["backfilled"] is True and "dry-run" in err
    assert not ps.store_path(c).exists()                                         # a dry run writes nothing
    rc, out, err = run(cfg, "--signals-only", "--week", "2026-W48", today="2026-12-03")
    assert rc == 0 and any(ln.startswith("Project - Alpha\t{") for ln in out.splitlines()) and not ps.store_path(c).exists()
    rc, out, err = run(cfg, "--signals-only", "--week", "2026-W48", "--apply", "--json", today="2026-12-03")
    assert rc == 0, err
    assert json.loads(out)["result"] == "applied" and json.loads(out)["rows"] == dry["rows"]
    weeks, _ = ps.load_store(c)
    assert list(weeks) == ["2026-W48"] and all(r.backfilled for r in weeks["2026-W48"].values())
    assert not (vault / "Notes/Projects/Weekly/Weekly 2026-W48.md").exists()   # the rows only: no report, daily line or ledger
    assert not list((vault / "Daily Notes").glob("*.md"))


def test_signals_only_refusals_print_json_too(tmp_path):
    vault, cfg = build(tmp_path)
    rc, out, _ = run(cfg, "--signals-only", "--json", today="2026-12-03")                                 # no --week
    assert rc == 2 and json.loads(out)["result"] == "error" and "needs --week" in json.loads(out)["reason"]
    assert run(cfg, "--signals-only", "--week", "2026-W48", "--no-model", today="2026-12-03")[0] == 2     # a render flag
    rc, _, err = render_week(cfg, vault, tmp_path, "2026-W44", "--apply")
    assert rc == 0, err
    rc, out, err = run(cfg, "--signals-only", "--week", "2026-W44", "--json", today="2026-12-03")
    assert rc == 3 and "has rows from a render" in err and json.loads(out)["result"] == "already so"


def add_mirror(tmp_path: Path, vault: Path, cfg: Path) -> Path:
    gd = tmp_path / "mirror.git"
    for args in (["init", "-q", "--bare", "-b", "main", str(gd)], ["--git-dir", str(gd), "config", "core.bare", "false"],
                 ["--git-dir", str(gd), "config", "core.worktree", str(vault)], ["--git-dir", str(gd), "--work-tree", str(vault), "add", "-A"],
                 ["--git-dir", str(gd), "--work-tree", str(vault), "commit", "-q", "-m", "seed"]):
        subprocess.run(["git", *args], check=True, env=GIT_ENV, capture_output=True)
    cfg.write_text(cfg.read_text().replace('git_dir = ""', f'git_dir = "{gd}"'))
    return gd


def test_signals_only_apply_tags_the_mirror_and_a_rerun_changes_nothing(tmp_path):
    vault, cfg = build(tmp_path)
    set_week(vault, tmp_path, "2026-W49")
    gd = add_mirror(tmp_path, vault, cfg)
    rc, _, err = run(cfg, "--signals-only", "--week", "2026-W48", "--apply", today="2026-12-03")
    assert rc == 0, err
    tags = subprocess.run(["git", "--git-dir", str(gd), "tag"], capture_output=True, text=True, env=GIT_ENV, check=True).stdout.split()
    assert len(tags) == 1 and tags[0].startswith("pre-signals-")
    store = ps.store_path(pc.load_config(cfg))
    once = store.read_text()
    rc, _, err = run(cfg, "--signals-only", "--week", "2026-W48", "--apply", today="2026-12-03")
    assert rc == 0 and store.read_text() == once, err
    assert subprocess.run(["git", "--git-dir", str(gd), "tag"], capture_output=True, text=True, env=GIT_ENV, check=True).stdout.split() == tags


def test_signals_only_refuses_future_old_and_unreadable_weeks(tmp_path, monkeypatch):
    _, cfg = build(tmp_path)
    rc, out, _ = run(cfg, "--signals-only", "--week", "2026-W50", "--json", today="2026-12-03")
    assert rc == 2 and "after the current week 2026-W49" in json.loads(out)["reason"]
    c = pc.load_config(cfg)
    ps.store_path(c).parent.mkdir(parents=True, exist_ok=True)
    weeks = {w: {} for w in ("2026-W37", "2026-W38", "2026-W39", "2026-W40", "2026-W41", "2026-W42", "2026-W43", "2026-W44", "2026-W45",
                             "2026-W46", "2026-W47", "2026-W48")}
    ps.store_path(c).write_text(ps.dump_store({w: {"Project - Alpha": ps.SignalRow.from_json(dict(ZERO, type="project", program="", status="active", milestone=""))}
                                              for w in weeks}))
    rc, out, _ = run(cfg, "--signals-only", "--week", "2026-W30", "--json", today="2026-12-03")
    assert rc == 2 and "older than the 12 weeks" in json.loads(out)["reason"]
    ps.store_path(c).unlink()
    repo = next(tmp_path / n for n in SPEC["repos"])
    repo.rename(tmp_path / "moved-away")
    rc, out, _ = run(cfg, "--signals-only", "--week", "2026-W48", "--json", today="2026-12-03")
    assert rc == 6 and "git could not read every repo" in json.loads(out)["reason"]

    def unreadable(*a, **k):
        raise PermissionError("store dir")

    monkeypatch.setattr(pf, "backfill_row", unreadable)
    rc, out, _ = run(cfg, "--signals-only", "--week", "2026-W48", "--json", today="2026-12-03")
    assert rc == 4 and json.loads(out)["result"] == "error" and "file error" in json.loads(out)["reason"]


# ------------------------------------------------------------ scorer: the seven rows of §4.2 (7)
def row(**kw) -> ps.SignalRow:
    return ps.SignalRow.from_json({**ZERO, "type": "project", "program": "", "status": "active", "milestone": "", **kw})


def config(tmp_path: Path) -> pc.Config:
    return pc.load_config(build(tmp_path)[1])


def test_score_row1_alpha_is_a_candidate_on_streams_stakeholders_captures(rendered):
    cfg = pc.load_config(rendered["cfg"])
    sig = ps.score(rendered["store"], cfg)["Project - Alpha"]
    assert sig.weeks == WEEKS and sig.fired == ["streams", "stakeholders", "captures"]
    assert sig.streams == [["milestone", "alpha-ops:docs", "alpha-ops:sorter"], ["alpha-ops:ops"]]   # W44, W46, W47, W49 and W45, W48: disjoint
    assert (sig.homes, sig.stakeholders, sig.captures, sig.tasks, sig.state_lines) == (1, ["@Client A", "@Partner B"], {"sorter": 5}, 14, 24)
    assert sig.milestones == ["Widget sorting M2", "Audit alpha A0", "Widget sorting M3"]
    assert [c.page for c in ps.candidates(ps.score(rendered["store"], cfg), {}, "2026-12-06", cfg.structure.min_signals)] == ["Project - Alpha"]


def test_score_row2_beta_has_one_signal_and_row3_gamma_none(rendered):
    scores = ps.score(rendered["store"], pc.load_config(rendered["cfg"]))
    beta, gamma = scores["Project - Beta"], scores["Project - Gamma"]
    assert beta.streams == [["beta-api:src"]] and beta.fired == ["homes"]   # no milestone move, so no track
    assert gamma.streams == [] and gamma.fired == []
    assert "Program - Delta" not in scores and set(scores) >= {"Project - Delta One", "Project - Epsilon Solo"}   # leaves only


def test_score_row7_single_stream_repo_with_root_files_does_not_fire(tmp_path):
    """Zeta: one milestone track moved in W44 and W47, commits every week touching scripts, tests, Makefile and PROJECT.md."""
    repo = tmp_path / "zeta-tool"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    window = {}
    for i, week in enumerate(WEEKS):
        w = pw.parse_week(week)
        for f in ("scripts/run.py", "tests/test_run.py", "Makefile", "PROJECT.md"):
            (repo / f).parent.mkdir(parents=True, exist_ok=True)
            (repo / f).write_text(f"{week}\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", week, date=(w.monday + pw.dt.timedelta(days=2)).isoformat())
        data = pw.WeeklyData(week, w.monday.isoformat(), w.sunday.isoformat(), w.sunday.isoformat(), False)
        data.projects = [pw.ProjectInfo("Project - Zeta", "project", "active", "work", None, f"Zeta M{i // 3 + 1}", "", "", None, [str(repo)], [], "", "",
                                        "Notes/Projects/Project - Zeta.md", people=["@Client A"])]
        if i in (0, 3):
            data.moved = [pw.MoveRow("Project - Zeta", w.monday.isoformat(), "milestone", "", f"Zeta M{i // 3 + 1}", "next", "user")]
        pw.collect_commits(w, data)
        window[week] = ps.collect_signals(data, week)
    assert window["2026-W44"]["Project - Zeta"].repo_dirs == {"zeta-tool": ["scripts", "tests"]}   # Makefile and PROJECT.md name no directory
    sig = ps.score(window, config(tmp_path))["Project - Zeta"]
    assert sig.streams == [["milestone", "zeta-tool:scripts", "zeta-tool:tests"]] and sig.fired == []
    assert ps.candidates({"Project - Zeta": sig}, {}, "2026-12-06") == []


def delta_window(busy: tuple[str, ...], weeks: int = 8) -> dict[str, dict[str, ps.SignalRow]]:
    out = {}
    for n in range(42, 42 + weeks):
        rows = {"Program - Delta": ps.SignalRow.from_json(dict(ZERO, type="program", program="", status="", milestone=""))}
        for leaf in ("Delta One", "Delta Two", "Delta Three"):
            moved = leaf in busy and n % 2 == 0
            rows[f"Project - {leaf}"] = row(program="Program - Delta", moved=moved, commits=1 if leaf in busy and n == 45 else 0)
        out[f"2026-W{n:02d}"] = rows
    return out


def test_fold_back_row4_program_where_only_one_leaf_moved(tmp_path):
    cfg = config(tmp_path)
    got = ps.fold_back_candidates(delta_window(("Delta One",)), cfg)
    assert [(f.program, f.active, f.idle, f.weeks[0], f.weeks[-1]) for f in got] == \
        [("Program - Delta", "Project - Delta One", ["Project - Delta Three", "Project - Delta Two"], "2026-W42", "2026-W49")]
    assert ps.fold_back_candidates(delta_window(("Delta One",), weeks=7), cfg) == []               # fewer than idle_weeks rows: not judged
    assert ps.fold_back_candidates(delta_window(("Delta One", "Delta Two")), cfg) == []            # two leaves at work
    assert ps.fold_back_candidates(delta_window(()), cfg) == []                                    # nobody at work: nothing to fold into
    backfilled = delta_window(("Delta One",))
    for r in backfilled["2026-W42"].values():
        r.backfilled = True
    assert ps.fold_back_candidates(backfilled, cfg) == []                                          # a backfilled week is not counted


def test_name_only_row5_programs_with_fewer_than_two_children(rendered):
    data = rendered["collected"]["2026-W49"]
    assert ps.name_only_programs(data) == [("Program - Epsilon", ["Project - Epsilon Solo"]), ("Program - Omega", ["Project - Alpha"])]


def test_candidates_row6_structure_suppression_until_its_date(rendered):
    cfg = pc.load_config(rendered["cfg"])
    scores = ps.score(rendered["store"], cfg)
    held = {"structure:Project - Alpha": "2027-03-01"}
    assert ps.candidates(scores, held, "2026-12-06") == [] and ps.candidates(scores, held, "2027-03-01") == []
    assert [c.page for c in ps.candidates(scores, held, "2027-03-02")] == ["Project - Alpha"]
    assert [c.page for c in ps.candidates(scores, {"revive:Project - Alpha": "2027-03-01", "Project - Alpha": "2027-03-01"}, "2026-12-06")] == ["Project - Alpha"]


# ------------------------------------------------------------ candidate timing, threshold and window (3)
def split_history(split: int) -> dict[str, dict[str, ps.SignalRow]]:
    """A synthetic page from W38: two disjoint streams and one ``sorter:`` capture every week, @Client A throughout; @Partner B
    joins in week ``split - 2`` (the third signal) and in week ``split`` the page is split by hand, so its row is a program's."""
    out = {}
    for n in range(38, split + 1):
        if n >= split:
            r = ps.SignalRow.from_json({**ZERO, "type": "program", "program": "", "status": "", "milestone": ""})
        else:
            r = row(repo_dirs={"alpha-ops": ["sorter" if n % 2 else "ops"]}, commits=1, capture_tokens={"sorter": 1},
                    people=["@Client A"] + (["@Partner B"] if n >= split - 2 else []))
        out[f"2026-W{n:02d}"] = {"Project - Alpha": r}
    return out


def test_candidate_fires_two_weeks_before_the_hand_split_and_not_three(tmp_path):
    cfg = config(tmp_path)
    split = 49
    history = split_history(split)
    first = None
    for n in range(43, split + 1):
        window = {w: rows for w, rows in history.items() if w <= f"2026-W{n:02d}"}
        if ps.candidates(ps.score(window, cfg), {}, "2026-12-06") and first is None:
            first = n
    assert first == split - 2
    at = lambda n: ps.candidates(ps.score({w: r for w, r in history.items() if w <= f"2026-W{n:02d}"}, cfg), {}, "2026-12-06")   # noqa: E731
    assert [c.signals.fired for c in at(split - 2)] == [["streams", "stakeholders", "captures"]]
    assert at(split - 3) == [] and ps.score({w: r for w, r in history.items() if w <= f"2026-W{split - 3:02d}"}, cfg)["Project - Alpha"].fired == ["streams", "captures"]
    assert at(split) == []   # from the split the page's row is a program's: it is no longer scored as a leaf


def test_candidate_needs_three_signals_not_two(rendered):
    cfg = pc.load_config(rendered["cfg"])
    store = json.loads(ps.dump_store(rendered["store"]))
    for week in store["weeks"].values():
        week["Project - Alpha"]["people"] = [p for p in week["Project - Alpha"]["people"] if p != "@Partner B"]   # stakeholders falls to 1
    window = ps.weeks_from_json(store["weeks"])
    sig = ps.score(window, cfg)["Project - Alpha"]
    assert sig.fired == ["streams", "captures"] and ps.candidates({"Project - Alpha": sig}, {}, "2026-12-06") == []


def test_score_needs_six_rendered_rows_and_never_counts_backfilled_ones(rendered):
    cfg = pc.load_config(rendered["cfg"])
    five = {w: rows for w, rows in rendered["store"].items() if w != "2026-W49"}
    assert ps.score(five, cfg) == {}                                    # W44 to W48: a window of five weeks scores nothing
    raw = json.loads(ps.dump_store(rendered["store"]))
    for r in raw["weeks"]["2026-W44"].values():
        r["backfilled"] = True
    assert ps.score(ps.weeks_from_json(raw["weeks"]), cfg) == {}         # a backfilled week documents the past, never counts
    raw["weeks"]["2026-W43"] = json.loads(ps.dump_store({"x": rendered["store"]["2026-W45"]}))["weeks"]["x"]
    assert ps.score(ps.weeks_from_json(raw["weeks"]), cfg)["Project - Alpha"].weeks == ["2026-W43", *WEEKS[1:]]


# ------------------------------------------------------------ §9 and §10 of the W49 report (2)
def test_w49_report_lists_the_candidate_and_proposes_candidate_no(rendered):
    report = (rendered["vault"] / "Notes/Projects/Weekly/Weekly 2026-W49.md").read_text()
    hygiene = report.split("## 9. ", 1)[1].split("\n## ", 1)[0]
    decisions = report.split("## 10. ", 1)[1]
    line = next(ln for ln in hygiene.split("\n") if ln.startswith("- [[Project - Alpha]] looks like a program"))
    n = next(int(m.group(1)) for m in re.finditer(r"^- \[ \] (\d+) · candidate \[\[Project - Alpha\]\] no$", decisions, re.M))
    assert line == ("- [[Project - Alpha]] looks like a program (3 signals over 2026-W44 to 2026-W49): streams: 2 (milestone (Widget sorting M2 → "
                    "Audit alpha A0 → Widget sorting M3), alpha-ops:docs, alpha-ops:sorter | alpha-ops:ops); stakeholders: [[@Client A]], "
                    "[[@Partner B]]; captures: sorter ×5. Proposed split: {milestone (Widget sorting M2 → Audit alpha A0 → Widget sorting M3), "
                    f"alpha-ops:docs, alpha-ops:sorter}} and {{alpha-ops:ops}}. Proposal {n} in §10 (`candidate [[Project - Alpha]] no`) silences it for 90 days.")
    assert "Programs in name only:" in hygiene and "- [[Program - Epsilon]] has one child, [[Project - Epsilon Solo]]." in hygiene
    assert "Fold-back candidates:" not in hygiene and "[[Project - Beta]] looks like" not in hygiene
    for page in ("Program - Epsilon", "Program - Omega"):
        assert re.search(rf"^- \[ \] \d+ · candidate \[\[{page}\]\] no$", decisions, re.M)
    w48 = (rendered["vault"] / "Notes/Projects/Weekly/Weekly 2026-W48.md").read_text()
    assert "looks like a program" not in w48 and "candidate [[Project - Alpha]] no" not in w48   # five rows: not scored yet


def test_from_pack_rebuilds_the_candidate_proposals_and_a_suppression_rides_in_the_pack(tmp_path):
    vault, cfg = build(tmp_path)
    for week in WEEKS[:5]:
        rc, _, err = render_week(cfg, vault, tmp_path, week, "--apply")
        assert rc == 0, err
    c = pc.load_config(cfg)
    sup = vault / "Notes/Projects/Weekly/suppressed.json"
    sup.write_text(json.dumps({"structure:Program - Omega": "2027-01-31", "Program - Epsilon": "2027-01-31"}))   # the legacy key is a revive: key
    pack = tmp_path / "pack.json"
    rc, out1, err = render_week(cfg, vault, tmp_path, "2026-W49", "--pack-out", str(pack), "--json")
    assert rc == 0, err
    lines = [p["line"] for p in json.loads(out1)["proposals"] if p["kind"] == "candidate"]
    assert lines == ["candidate [[Project - Alpha]] no", "candidate [[Program - Epsilon]] no"]   # Omega silenced; the legacy key silences no structure line
    assert pw.WeeklyData.from_json(pack.read_text()).structure_suppressed == {"structure:Program - Omega": "2027-01-31"}
    sup.write_text(json.dumps({"structure:Project - Alpha": "2027-01-31"}))   # changed on disk after the freeze: the pack decides
    rc, out2, err = run(cfg, "--week", "2026-W49", "--now", "2026-12-06T18:00", "--from-pack", str(pack), "--json", today="2026-12-06")
    assert rc == 0, err
    assert json.loads(out2)["proposals"] == json.loads(out1)["proposals"]
    assert c.structure.min_signals == 3


# ------------------------------------------------------------ namespaced suppression and the legacy key (2)
def test_structure_and_revive_suppressions_are_independent(tmp_path):
    vault, cfg = build(tmp_path)
    c = pc.load_config(cfg)
    gamma = vault / "Notes/Projects/Project - Gamma.md"
    gamma.write_text(gamma.read_text().replace("status: active", "status: icebox\nrevive_when: \"2026-11-01\"", 1))
    sup = vault / "Notes/Projects/Weekly/suppressed.json"
    sup.parent.mkdir(parents=True, exist_ok=True)

    def found(entries: dict) -> tuple[list[str], list[str]]:
        sup.write_text(json.dumps(entries))
        data = pw.collect(c, pw.parse_week("2026-W49"), {"held": [], "routed": []}, "2026-12-06", None)
        cand = [p.line for p in data.proposals if p.kind == "candidate"]
        return [x.name for x in data.revive_candidates], cand

    revive, cand = found({})
    assert revive == ["Project - Gamma"] and "candidate [[Program - Omega]] no" in cand
    assert found({"structure:Project - Gamma": "2027-01-31", "revive:Program - Omega": "2027-01-31"}) == (revive, cand)   # each namespace silences only its own list
    assert found({"revive:Project - Gamma": "2027-01-31"}) == ([], cand)
    assert found({"structure:Program - Omega": "2027-01-31"}) == (revive, [x for x in cand if "Omega" not in x])


def test_legacy_unnamespaced_entry_is_read_as_revive(tmp_path):
    vault, cfg = build(tmp_path)
    c = pc.load_config(cfg)
    assert pw.load_suppressed(c, json.dumps({"Project - Cold": "2027-03-06", "structure:Project - Alpha": "2027-01-01"})) == \
        {"revive:Project - Cold": "2027-03-06", "structure:Project - Alpha": "2027-01-01"}
    assert pw.load_suppressed(c, json.dumps({"Project - Cold": "2027-03-06", "revive:Project - Cold": "2027-01-01"})) == \
        {"revive:Project - Cold": "2027-03-06"}   # both forms: the later date wins


# ------------------------------------------------------------ window: backfilled weeks, newest rows, an empty week (5)
def test_window_skips_backfilled_weeks_so_score_and_fold_back_keep_their_rows(tmp_path):
    cfg = config(tmp_path)
    stored = delta_window(("Delta One",), weeks=8)                          # W42 to W49, all rendered
    for name, r in stored["2026-W45"].items():                              # a backfilled week in the middle
        stored["2026-W45"][name] = ps.SignalRow.from_json({**ps.asdict(r), "backfilled": True})
    stored["2026-W41"] = delta_window(("Delta One",), weeks=8)["2026-W42"]   # one rendered week further back
    window = ps.window_before(stored, "2026-W50", max(cfg.structure.weeks, cfg.structure.idle_weeks) - 1)
    assert "2026-W45" not in window and sorted(window)[0] == "2026-W42" and len(window) == 7
    window = {**ps.window_before(stored, "2026-W49", 7), "2026-W49": stored["2026-W49"]}
    assert sorted(window) == ["2026-W41", "2026-W42", "2026-W43", "2026-W44", "2026-W46", "2026-W47", "2026-W48", "2026-W49"]
    assert [f.program for f in ps.fold_back_candidates(window, cfg)] == ["Program - Delta"]   # eight rendered rows despite W45
    assert ps.score(window, cfg)["Project - Delta One"].weeks == ["2026-W43", "2026-W44", "2026-W46", "2026-W47", "2026-W48", "2026-W49"]


def test_fold_back_ignores_a_leaf_that_just_moved_into_the_program(tmp_path):
    cfg = config(tmp_path)
    window = delta_window(("Delta One",))
    for w in sorted(window)[:-1]:   # Delta Three sat under another program until the newest week
        window[w]["Project - Delta Three"] = row(program="Program - Other")
    assert ps.fold_back_candidates(window, cfg) == []
    window = delta_window(("Delta One",))
    window["2026-W42"]["Project - Delta Two"] = row(program="Program - Delta", status="completed")   # a week as completed is no open-leaf row
    assert ps.fold_back_candidates(window, cfg) == []


def test_score_takes_type_from_the_newest_rendered_row_and_counts_only_leaf_rows(tmp_path):
    cfg = config(tmp_path)
    program = ps.SignalRow.from_json({**ZERO, "type": "program", "program": "", "status": "", "milestone": ""})
    window = {f"2026-W{n:02d}": {"Project - Folded": program if n < 49 else row()} for n in range(40, 50)}
    assert ps.score(window, cfg) == {}                        # one leaf row: a program folded into a leaf is not scored from program rows
    window = {f"2026-W{n:02d}": {"Project - Kept": row()} for n in range(40, 50)}
    window["2026-W50"] = {"Project - Kept": ps.SignalRow.from_json({**ps.asdict(program), "backfilled": True})}
    assert ps.score(window, cfg)["Project - Kept"].status == "active"   # a newest week of backfilled rows decides nothing


def test_an_empty_week_scores_nothing_from_earlier_weeks(rendered):
    cfg = pc.load_config(rendered["cfg"])
    data = pw.WeeklyData.from_json(rendered["collected"]["2026-W49"].to_json())
    data.store_window = dict(rendered["store"])   # W44 to W49: six rows that would score Alpha if W49 were the newest week
    data.week, data.monday, data.sunday = "2026-W50", "2026-12-07", "2026-12-13"
    assert ps.score(data.store_window, cfg)["Project - Alpha"].fired
    data.signals, data.projects = {}, []
    found = pw.structure_findings(cfg, data)
    assert (found.scores, found.candidates, found.fold_backs, found.name_only) == ({}, [], [], [])


# ------------------------------------------------------------ evidence, §9 lines and the pack field (5)
def test_weight_pause_and_homes_fire_with_their_evidence(tmp_path):
    cfg = config(tmp_path)
    window = {f"2026-W{n:02d}": {"Project - Heavy": row(homes=2, tasks=30 if n == 47 else 3, state_lines=12, parked=n == 48,
                                                       milestone="Wait for the vendor (parked)" if n == 48 else "Ship")} for n in range(44, 50)}
    sig = ps.score(window, cfg)["Project - Heavy"]
    assert sig.fired == ["homes", "weight", "pause"] and sig.parked == ["Wait for the vendor (parked)"]
    assert pw.signal_evidence(sig) == ["homes: 2 repos", "weight: 30 tasks, 12 state lines", "pause: Wait for the vendor (parked)"]
    window["2026-W47"]["Project - Heavy"].tasks = 29
    assert ps.score(window, cfg)["Project - Heavy"].fired == ["homes", "pause"]
    window["2026-W46"]["Project - Heavy"].state_lines = 40   # state_lines alone reaches weight at >= 40
    assert ps.score(window, cfg)["Project - Heavy"].fired == ["homes", "weight", "pause"]


def structure_data(rendered, window: dict, suppressed: dict | None = None) -> pw.WeeklyData:
    data = pw.WeeklyData.from_json(rendered["collected"]["2026-W49"].to_json())
    data.store_window = {w: r for w, r in window.items() if w < "2026-W49"}
    data.signals = window["2026-W49"]
    data.projects = [p for p in data.projects if p.type == "project"]   # no program in name only
    data.structure_suppressed = suppressed or {}
    return data


def test_fold_back_line_and_proposal_and_its_suppression(rendered):
    cfg = pc.load_config(rendered["cfg"])
    data = structure_data(rendered, delta_window(("Delta One",)))
    data.proposals = pw.build_proposals(cfg, pw.parse_week("2026-W49"), data)
    n = next(p.n for p in data.proposals if p.line == "candidate [[Program - Delta]] no")
    lines = pw.render_structure(cfg, data)
    assert lines[:3] == ["Structure review: no structure candidate (3 page(s) scored over 2026-W44 to 2026-W49).", "", "Fold-back candidates:"]
    assert lines[4] == ("- [[Program - Delta]]: only [[Project - Delta One]] moved or committed over 2026-W42 to 2026-W49; [[Project - Delta Three]], "
                        f"[[Project - Delta Two]] did neither. Fold back into one project? Proposal {n} in §10 (`candidate [[Program - Delta]] no`) silences it for 90 days.")
    held = structure_data(rendered, delta_window(("Delta One",)), {"structure:Program - Delta": "2027-03-01"})
    held.proposals = pw.build_proposals(cfg, pw.parse_week("2026-W49"), held)
    assert not any("Program - Delta" in p.line for p in held.proposals) and not any("Fold-back" in ln for ln in pw.render_structure(cfg, held))


def test_pack_needs_a_well_formed_structure_suppressed(rendered):
    raw = json.loads(rendered["collected"]["2026-W49"].to_json())
    for bad in ({k: v for k, v in raw.items() if k != "structure_suppressed"}, dict(raw, structure_suppressed={"Project - Alpha": "2027-01-01"}),
                dict(raw, structure_suppressed={"structure:Project - Alpha": 5}), dict(raw, structure_suppressed=[])):
        with pytest.raises(pc.PortfolioError) as e:
            pw.WeeklyData.from_json(json.dumps(bad))
        assert e.value.code == 2
    ok = dict(raw, structure_suppressed={"structure:Project - Alpha": "2027-01-01"})
    assert pw.WeeklyData.from_json(json.dumps(ok)).structure_suppressed == {"structure:Project - Alpha": "2027-01-01"}


def test_paused_leaf_is_never_a_structure_candidate(rendered):
    cfg = pc.load_config(rendered["cfg"])
    store = json.loads(ps.dump_store(rendered["store"]))
    store["weeks"]["2026-W49"]["Project - Alpha"]["status"] = "paused"
    scores = ps.score(ps.weeks_from_json(store["weeks"]), cfg)
    assert len(scores["Project - Alpha"].fired) == 3 and ps.candidates(scores, {}, "2026-12-06") == []

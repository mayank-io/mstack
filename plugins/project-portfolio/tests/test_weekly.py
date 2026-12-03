"""Tests for portfolio_weekly.py (phase 6b): week math, every collector with its boundaries, the deterministic render,
escaping, proposals and their ledger hashes, the §10 block, --apply, --force, the model pack and slot fill.
Each test builds a throwaway vault under tmp_path; nothing touches a real vault, repo or git dir.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import portfolio as pf  # noqa: E402
import portfolio_core as pc  # noqa: E402
import portfolio_weekly as pw  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
TODAY = "2026-12-06"
NOW = "2026-12-06T18:00"
W49 = pw.parse_week("2026-W49")   # Mon 2026-11-30 .. Sun 2026-12-06, the first Sunday of December: a monthly review
W50 = pw.parse_week("2026-W50")

GIT_ENV = dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")},   # a hook's GIT_DIR must not leak into the fixtures
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")


def git(cwd: Path, *args: str, date: str | None = None) -> str:
    env = dict(GIT_ENV)
    if date:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"{date}T12:00:00"
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    return r.stdout


def project(name: str, status: str = "active", area: str = "personal", program: str = "Program - Tooling", repos: tuple[str, ...] = (),
            milestone: str = "", revive_when: str = "", history: tuple[str, ...] = (), inputs: tuple[str, ...] = (), state: tuple[str, ...] = (),
            aliases: tuple[str, ...] = ()) -> str:
    repo_lines = "repos:\n" + "".join(f"  - {r}\n" for r in repos) if repos else "repos: []\n"
    alias_lines = "aliases:\n" + "".join(f"  - {a}\n" for a in aliases) if aliases else ""
    hist = "\n".join(history)
    return f"""---
type: project
status: {status}
status_since: 2026-11-30
area: {area}
program: "[[{program}]]"
goal: "a goal"
milestone: "{milestone}"
{repo_lines}revive_when: "{revive_when}"
{alias_lines}created: 2026-11-01
---

# {name}

## Overview

Words.

## Inputs

{chr(10).join(inputs)}

## Current State & Next Steps

**Last updated:** 2026-11-30

{chr(10).join(state)}

**Next steps:**
- [x] done thing
- [ ] First open step for {name}
- [ ] Second step

## Status history

| Date | From | To | Reason | By |
|---|---|---|---|---|
{hist}

## Notes
"""


PROGRAM = """---
type: program
area: {area}
---

# {name}

## Inputs

{inputs}

## Status history

| Date | From | To | Reason | By |
|---|---|---|---|---|
{hist}
"""


def note(kind: str, name: str, status: str, project: str, created: str, **extra: str) -> str:
    fm = "".join(f'{k}: "{v}"\n' if v else f"{k}:\n" for k, v in extra.items())
    return f"""---
type: {kind}
project: "[[{project}]]"
status: {status}
created: {created}
{fm}---

# {name}

Body of {name}.
Second body line.
"""


def row(date: str, field: str, old: str, new: str, reason: str, by: str = "user") -> str:
    return pc.format_history_row(date, field, old, new, reason, by)


def make_vault(tmp_path: Path, *, mirror: bool = True, repo_commits: bool = True) -> tuple[Path, Path, Path | None]:
    """A vault with every shape the collectors read. Returns (vault, config path, repo path)."""
    vault = tmp_path / "vault"
    for d in ("Notes/Projects/Archived", "Notes/Projects/Tasks", "Notes/Projects/Ideas", "Notes/Projects/Lessons", "Daily Notes", "Templates"):
        (vault / d).mkdir(parents=True)
    repo = tmp_path / "repo"
    shared = tmp_path / "shared"
    for r in (repo, shared):
        r.mkdir()
        git(r, "init", "-q", "-b", "main")
        (r / "README.md").write_text("x\n")
        git(r, "add", "-A")
        git(r, "commit", "-q", "-m", "seed", date="2026-11-20")
        if repo_commits:
            (r / "a.txt").write_text("in week\n")
            git(r, "add", "-A")
            git(r, "commit", "-q", "-m", f"in-week commit in {r.name} | with pipe", date="2026-12-02")
            (r / "b.txt").write_text("next week\n")
            git(r, "add", "-A")
            git(r, "commit", "-q", "-m", "after the week", date="2026-12-07")
    P = vault / "Notes/Projects"
    (P / "Program - Tooling.md").write_text(PROGRAM.format(area="personal", name="Program - Tooling", inputs="- 2026-12-01 · [[Clip P]] · program input",
                                                           hist=row("2026-12-01", "area", "", "personal", "regrouped")))
    (P / "Program - Work.md").write_text(PROGRAM.format(area="work", name="Program - Work", inputs="", hist=""))
    (P / "Project - Example.md").write_text(project(
        "Example", repos=(str(repo),), milestone="ship M2", aliases=("Example",),
        history=(row("2026-11-30", "status", "paused", "active", "back on"),          # Monday counts
                 row("2026-12-06", "milestone", "", "ship M2", "set"),               # Sunday counts
                 row("2026-12-07", "status", "active", "paused", "next Monday does not"),
                 row("2026-11-29", "area", "", "personal", "Sunday before does not"),
                 row("2026-12-02", "status", "active", "active", "same value"),
                 row("2026-12-02", "status", "", "active", "created in the M1 migration", "session:m1"),
                 row("2026-12-03", "milestone", "", "ship M2", "fix (recorded; value unchanged)")),   # the real shape: From differs
        inputs=("- 2026-12-01 · [[Clip A]] · answers \"x\"", "- 2026-11-29 · [[Clip B]] · before the week", "- not dated", "- 2026-12-02: colon separator")))
    (P / "Project - Shared.md").write_text(project("Shared", repos=(str(shared),), aliases=("Shared",)))
    (P / "Project - Also Shared.md").write_text(project("Also Shared", repos=(str(shared),), program="Program - Work", area="work"))
    (P / "Project - Waiting.md").write_text(project(
        "Waiting", status="paused", revive_when="2027-01-15",
        history=(row("2026-11-10", "status", "active", "paused", "waiting on a reply from the lawyer"),),
        state=("**Waiting on you:** sign the engagement letter",)))
    (P / "Project - Cold.md").write_text(project(
        "Cold", status="icebox", revive_when="2026-12-01",
        history=(row("2026-11-30", "status", "paused", "icebox", "created in the M1 migration", "session:m1"),)))
    (P / "Project - Frozen.md").write_text(project(
        "Frozen", status="icebox", revive_when="when the market turns",
        history=(row("2026-10-01", "status", "active", "paused", "pause"), row("2026-11-30", "status", "paused", "icebox", "ice"))))
    (P / "Project - Done.md").write_text(project("Done", status="completed"))
    (P / "Project - Hash Title.md").write_text(project("# not a heading", status="active", milestone="# heading [[link]] <!-- x --> | pipe"))
    (P / "Archived/Project - Old.md").write_text(project("Old", status="archived"))
    T = vault / "Notes/Projects/Tasks"
    (T / "Fresh task.md").write_text(note("task", "Fresh task", "todo", "Project - Example", "2026-11-20"))
    (T / "Stale task.md").write_text(note("task", "Stale task", "inbox", "Project - Example", "2026-02-18"))
    (T / "Sixty days.md").write_text(note("task", "Sixty days", "todo", "Project - Example", "2026-10-07"))      # 60 days before the Sunday: not stale
    (T / "Sixty one days.md").write_text(note("task", "Sixty one days", "todo", "Project - Example", "2026-10-06"))   # 61: stale
    (T / "Done task.md").write_text(note("task", "Done task", "done", "Project - Example", "2026-01-01"))
    (T / "Cold task.md").write_text(note("task", "Cold task", "inbox", "Project - Cold", "2026-01-01"))
    (T / "Old task.md").write_text(note("task", "Old task", "todo", "Project - Old", "2026-01-01"))
    (T / "Program task.md").write_text(note("task", "Program task", "inbox", "Program - Tooling", "2026-11-01"))
    (T / "Parked program task.md").write_text(note("task", "Parked program task", "dropped", "Program - Tooling", "2026-11-01"))
    (T / "Touched task.md").write_text(note("task", "Touched task", "todo", "Project - Example", "2026-01-01"))   # a mirror commit on 2026-11-25 makes it fresh
    (T / "No date task.md").write_text("---\ntype: task\nproject: \"[[Project - Example]]\"\nstatus: todo\n---\n\n# No date task\n")
    I = vault / "Notes/Projects/Ideas"
    (I / "Old idea.md").write_text(note("idea", "Old idea", "inbox", "Project - Example", "2026-09-01"))
    (I / "New idea.md").write_text(note("idea", "New idea", "inbox", "Project - Shared", "2026-11-28"))
    (I / "Exploring idea.md").write_text(note("idea", "Exploring idea", "exploring", "Project - Example", "2026-11-01"))
    (I / "Parked passed.md").write_text(note("idea", "Parked passed", "parked", "Project - Example", "2026-06-01", revive_when="2026-12-01"))
    (I / "Parked future.md").write_text(note("idea", "Parked future", "parked", "Project - Example", "2026-06-01", revive_when="2027-06-01"))
    (I / "Parked text.md").write_text(note("idea", "Parked text", "parked", "Project - Example", "2026-06-01", revive_when="when a client asks"))
    (I / "Program idea.md").write_text(note("idea", "Program idea", "inbox", "Program - Tooling", "2026-11-01"))
    (I / "No status idea.md").write_text("---\ntype: idea\nproject: \"[[Project - Example]]\"\ncreated: 2026-11-01\n---\n\n# No status idea\n")
    L = vault / "Notes/Projects/Lessons"
    (L / "Measure from entry.md").write_text(note("lesson", "Measure from entry", "inbox", "Project - Example", "2026-11-30",
                                                 rule="Measure age from entry into the state", promote_to="repo-agents"))
    (L / "Promoted lesson.md").write_text(note("lesson", "Promoted lesson", "promoted", "Project - Example", "2026-10-30", rule="r", promote_to="memory"))
    D = vault / "Daily Notes"
    (D / "2026-12-01.md").write_text("## Notes\n\n- capture | [[A todo]] | todo → [[Project - Example]] | item 3 | triage\n- capture | held | ? | no capture type | item 4 | triage\n"
                                    "- ingest | [[Clip A]] | touched: [[Project - Example]]\n- something else\n\n## Tomorrow\n")
    (D / "2026-12-06.md").write_text("## Notes\n\n- capture | [[An idea]] | idea → [[Project - Shared]] | item 5 | triage\n\n## Tomorrow\n")
    (D / "2026-12-07.md").write_text("## Notes\n\n- capture | held | clip | next week | item 9 | triage\n")
    (vault / "Templates/Daily Note Template.md").write_text("---\ntags: [daily]\n---\n## Notes\n\n## Tomorrow\n")
    git_dir = ""
    if mirror:
        gd = tmp_path / "mirror.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(gd)], check=True, env=GIT_ENV)
        subprocess.run(["git", "--git-dir", str(gd), "config", "core.bare", "false"], check=True, env=GIT_ENV)
        subprocess.run(["git", "--git-dir", str(gd), "config", "core.worktree", str(vault)], check=True, env=GIT_ENV)

        def mcommit(msg: str, date: str, *paths: str):
            env = dict(GIT_ENV, GIT_AUTHOR_DATE=f"{date}T12:00:00", GIT_COMMITTER_DATE=f"{date}T12:00:00")
            subprocess.run(["git", "--git-dir", str(gd), "--work-tree", str(vault), "add", "-A", "--", *paths], check=True, env=env)
            subprocess.run(["git", "--git-dir", str(gd), "--work-tree", str(vault), "commit", "-q", "--allow-empty", "-m", msg], check=True, env=env)
        mcommit("root commit with everything", "2026-11-28", ".")                              # the root commit never ages a task
        (T / "Stale task.md").write_text(note("task", "Stale task", "inbox", "Project - Example", "2026-02-18") + "\nedited\n")
        mcommit("M1 Stream 3: tasks", "2026-11-29", "Notes/Projects/Tasks")                  # a migration commit never ages a task
        (T / "Touched task.md").write_text(note("task", "Touched task", "todo", "Project - Example", "2026-01-01") + "\nedited\n")
        mcommit("edit touched task", "2026-11-25", "Notes/Projects/Tasks")
        (T / "Fresh task.md").write_text(note("task", "Fresh task", "todo", "Project - Example", "2026-11-20") + "\nedit\n")
        mcommit("portfolio: snapshot before set-status", "2026-12-05", "Notes/Projects/Tasks")   # a snapshot never ages a task
        git_dir = str(gd)
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'''
[vault]
path = "{vault}"
git_dir = "{git_dir}"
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
    return vault, cfg, repo


def load(cfg: Path) -> pc.Config:
    return pc.load_config(cfg)


def collect(cfg_path: Path, week: pw.Week = W49, queue: dict | None = None) -> pw.WeeklyData:
    cfg = load(cfg_path)
    return pw.collect(cfg, week, queue, TODAY, pc.validate_git_dir(cfg))


def run(cfg: Path, *args: str, capsys, today: str = TODAY) -> tuple[int, str, str]:
    rc = pf.main(["--config", str(cfg), "--today", today, "weekly", *args])
    out = capsys.readouterr()
    return rc, out.out, out.err


# ------------------------------------------------------------ week math: w1–w9 + monthly (11)
@pytest.mark.parametrize("now,iso", [
    ("2026-12-06T17:59", "2026-W48"), ("2026-12-06T18:00", "2026-W49"), ("2026-12-07T09:00", "2026-W49"), ("2026-12-12T23:00", "2026-W49"),
    ("2027-01-03T18:00", "2026-W53"), ("2027-01-04T18:00", "2026-W53"), ("2026-03-08T18:00", "2026-W10"),
])
def test_w1_to_w7_report_week(now, iso):
    assert pw.report_week(pw.parse_now(now)).iso == iso


def test_w8_explicit_week_refused_until_due(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False, repo_commits=False)
    rc, _, err = run(cfg, "--week", "2026-W49", "--now", "2026-12-06T17:59", capsys=capsys)
    assert rc == 2 and "not due" in err
    rc, out, _ = run(cfg, "--week", "2026-W47", "--now", "2026-12-06T17:59", capsys=capsys)
    assert rc == 0 and "# Weekly 2026-W47" in out


def test_w9_not_a_week():
    for bad in ("2026-W60", "2026-W00", "2026-49", "2026-W1", "W49"):
        with pytest.raises(pc.PortfolioError) as e:
            pw.parse_week(bad)
        assert e.value.code == 2 and "not a week" in str(e.value)
    assert pw.parse_week("2026-W53").sunday == dt.date(2027, 1, 3)


def test_week_fields_and_file_stem():
    w = pw.parse_week("2026-W49")
    assert (w.monday, w.sunday, w.due) == (dt.date(2026, 11, 30), dt.date(2026, 12, 6), dt.datetime(2026, 12, 6, 18, 0))
    assert w.file_stem == "Weekly 2026-W49"
    with pytest.raises(pc.PortfolioError):
        pw.parse_now("2026-12-06 18:00")


def test_monthly_review_is_the_first_sunday():
    assert pw.is_monthly_review(W49) and not pw.is_monthly_review(W50)
    assert pw.is_monthly_review(pw.parse_week("2027-W01")) is False      # Sunday 2027-01-10
    assert pw.is_monthly_review(pw.parse_week("2026-W53")) is True       # Sunday 2027-01-03
    assert pw.is_monthly_review(pw.parse_week("2027-W09")) is True       # Sunday 2027-03-07, the 7th counts
    assert pw.is_monthly_review(pw.parse_week("2027-W10")) is False      # Sunday 2027-03-14


# ------------------------------------------------------------ collectors: s1–s11, s13, s14 (28)
def test_s1_projects_with_every_field_and_unreadable_page_in_hygiene(tmp_path):
    vault, cfg, repo = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Project - Broken.md").write_text("---\ntype: project\nstatus: [\n---\n")
    data = collect(cfg)
    ex = next(p for p in data.projects if p.name == "Project - Example")
    assert (ex.status, ex.area, ex.program, ex.milestone, ex.repos, ex.aliases) == ("active", "personal", "Program - Tooling", "ship M2", [str(repo)], ["Example"])
    assert ex.next_step == "First open step for Example" and ex.status_since == "2026-11-30"
    assert any(p.type == "program" and p.name == "Program - Tooling" for p in data.projects)
    assert any("Project - Broken" in l for l in data.lint) and not any("Project - Broken" in h for h in data.hygiene)   # lint reports it once


def test_s2_moved_rows_boundaries_and_excluded_reasons(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    ex = [(m.date, m.field, m.old, m.new) for m in data.moved if m.page == "Project - Example"]
    assert ex == [("2026-11-30", "status", "paused", "active"), ("2026-12-06", "milestone", "", "ship M2")]
    assert any(m.page == "Program - Tooling" and m.field == "area" for m in data.moved)   # program pages too
    assert not any("Cold" in m.page for m in data.moved)                                  # the real M1 reason is excluded


def test_s3_inputs_in_week_and_malformed_counted_once(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    ex = [(i.date, i.text) for i in data.inputs if i.page == "Project - Example"]
    assert ex == [("2026-12-01", '[[Clip A]] · answers "x"'), ("2026-12-02", "colon separator")]
    assert any(i.page == "Program - Tooling" for i in data.inputs)
    assert sum(1 for h in data.hygiene if h.startswith("Project - Example: 1 undated")) == 1


def test_s4_commits_in_week_only_and_shared_repo_credited_to_both(tmp_path):
    vault, cfg, repo = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    commits = data.commits[str(repo)]
    assert [c.date for c in commits] == ["2026-12-02"] and commits[0].subject.startswith("in-week commit in repo")
    shared = str(tmp_path / "shared")
    assert sorted(data.repo_pages[shared]) == ["Project - Also Shared", "Project - Shared"]
    moved = pw.find_moved_pages(data)
    assert moved["Project - Shared"] == "(shared)" and moved["Project - Also Shared"] == "(shared)" and moved["Project - Example"] == "rows"


def test_s4_quiet_repo_missing_repo_and_subdirectory(tmp_path):
    vault, cfg, repo = make_vault(tmp_path, mirror=False, repo_commits=False)
    sub = repo / "sub"
    sub.mkdir()
    (vault / "Notes/Projects/Project - Sub.md").write_text(project("Sub", repos=(str(sub), str(tmp_path / "nowhere"), "mstack")))
    data = collect(cfg)
    assert data.commits[str(repo)] == []
    assert any("inside another repo" in e for e in data.repo_errors) and any("not a directory" in e for e in data.repo_errors)
    assert any("nowhere" in e for e in data.repo_errors) and "mstack" not in data.repo_pages


def test_s5_daily_capture_and_ingest_lines_in_week(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    assert [(r.date, r.cells[0]) for r in data.routed] == [("2026-12-01", "[[A todo]]"), ("2026-12-06", "[[An idea]]")]
    assert [(h.date, h.cells[2]) for h in data.held] == [("2026-12-01", "no capture type")]   # the 12-07 hold is next week
    assert data.ingests == ["[[Clip A]] | touched: [[Project - Example]]"]


def test_s6_ideas_statuses_missing_status_and_revive_candidate(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    by = {i.name: i for i in data.ideas}
    assert by["No status idea"].status == "inbox" and any("No status idea: idea without status" in h for h in data.hygiene)
    assert by["Parked passed"].revive_when == "2026-12-01"
    cands = [c.name for c in data.revive_candidates if c.status == "parked idea"]
    assert cands == ["Parked passed"]   # future date and free text never trip


def test_s7_lessons(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    inbox = [l for l in data.lessons if l.status == "inbox"]
    assert len(inbox) == 1 and inbox[0].promote_to == "repo-agents" and inbox[0].rule.startswith("Measure age")
    assert any(p.line == "lesson [[Measure from entry]] promote to repo-agents" for p in data.proposals)


def test_s7b_lessons_carry_rule_moment_promote_to_and_promoted_to(tmp_path):
    # M4 7c1: the four fields promotion reads ride in LessonInfo, so a --from-pack render sees what the live one saw
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Lessons/With moment.md").write_text(note("lesson", "With moment", "promoted", "Project - Example", "2026-11-30",
                                                                      rule="a rule", moment="the review", promote_to="project",
                                                                      promoted_to="[[Project - Example]]"))
    data = collect(cfg)
    by = {l.name: l for l in data.lessons}
    assert (by["With moment"].rule, by["With moment"].moment, by["With moment"].promote_to, by["With moment"].promoted_to) == \
        ("a rule", "the review", "project", "Project - Example")
    assert by["Measure from entry"].moment == ""
    again = pw.WeeklyData.from_json(data.to_json())
    assert {l.name: l.moment for l in again.lessons} == {l.name: l.moment for l in data.lessons}
    raw = json.loads(data.to_json())   # a version 2 pack written before 7c1 has no moment: it still loads, as empty
    for item in raw["lessons"]:
        del item["moment"]
    assert all(l.moment == "" for l in pw.WeeklyData.from_json(json.dumps(raw)).lessons)
    raw["lessons"][0]["moment"] = 7
    with pytest.raises(pc.PortfolioError):
        pw.WeeklyData.from_json(json.dumps(raw))


def test_s8_task_ages_from_mirror_created_and_mtime(tmp_path):
    vault, cfg, _ = make_vault(tmp_path)
    data = collect(cfg)
    by_name = {Path(t.path).stem: t for t in data.stale_tasks}
    assert by_name["Stale task"].age_source == "created" and by_name["Stale task"].last_change == "2026-02-18"   # root + M1 Stream commits ignored
    assert "Touched task" not in by_name   # a real commit on 2026-11-25 made it fresh
    assert "Fresh task" not in by_name and "Done task" not in by_name
    assert "Sixty one days" in by_name and "Sixty days" not in by_name
    assert by_name["Sixty one days"].age_source == "created"
    assert "No date task" not in by_name   # no created and no qualifying commit: aged from today's mtime, so fresh


def test_s8_stale_tasks_oldest_first_and_capped(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    cfg.write_text(cfg.read_text() + "\n[weekly]\nproposal_cap = 1\n")
    data = collect(cfg)
    assert [Path(t.path).stem for t in data.stale_tasks] == ["Touched task"]   # no mirror: created 2026-01-01 is the oldest
    cfg.write_text(cfg.read_text().replace("proposal_cap = 1", "proposal_cap = 10"))
    data = collect(cfg)
    stems = [Path(t.path).stem for t in data.stale_tasks]
    assert stems[:2] == ["Touched task", "Stale task"] and stems == sorted(stems, key=lambda s: next(t.last_change for t in data.stale_tasks if Path(t.path).stem == s))


def test_s8_icebox_and_archived_tasks_go_to_batches_and_program_inbox_by_status(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    assert data.batch_tasks == {"Project - Cold": ["Notes/Projects/Tasks/Cold task.md"], "Project - Old": ["Notes/Projects/Tasks/Old task.md"]}
    assert not any(Path(t.path).stem in ("Cold task", "Old task") for t in data.stale_tasks)
    inbox = {(i["kind"], i["name"]) for i in data.program_inbox}
    assert inbox == {("task", "Program task"), ("idea", "Program idea")}   # the dropped program task is filed


def test_s9_lint_capped_with_total(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    cfg.write_text(cfg.read_text() + "\n[weekly]\nhygiene_cap = 2\n")
    data = collect(cfg)
    assert data.lint_total > 2 and len(data.lint) == 2 and all(" | " in l for l in data.lint)   # the total is the uncapped count


def test_s10_icebox_ages_since_before_and_revive_candidates(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    by = {e.name: e for e in data.icebox}
    assert by["Project - Cold"].since == "before 2026-11-30" and by["Project - Cold"].tripped
    assert by["Project - Frozen"].since == "2026-10-01" and not by["Project - Frozen"].tripped
    assert by["Project - Waiting"].since == "2026-11-10" and not by["Project - Waiting"].tripped   # 2027-01-15 has not passed
    assert [c.name for c in data.revive_candidates if c.status != "parked idea"] == ["Project - Cold"]
    assert data.completed == ["Project - Done"]


def test_s11_queue_pack_or_not_read(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    assert data.queue is None and "queue not read" in data.hygiene
    pack = json.loads((FIXTURES / "weekly_queue_pack.json").read_text())
    data = collect(cfg, queue=pack)
    assert data.queue == pack and "queue not read" not in data.hygiene


def test_s13_excerpts_and_pack_truncation(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    assert "Project - Example" in data.excerpts["projects"] and data.excerpts["projects"]["Project - Example"][0].startswith("**Last updated:**")
    assert set(data.excerpts["ideas"]) == {"Old idea", "New idea", "Program idea", "No status idea"}
    assert any(s.startswith("in-week commit") for v in data.excerpts["commits"].values() for s in v)
    assert not data.truncated
    data.excerpts["projects"]["Project - Example"] = ["x" * 500_000]
    pw.shrink_pack(data)
    assert data.truncated and data.excerpts["projects"] == {} and data.excerpts["ideas"] and len(data.to_json().encode()) <= pw.PACK_LIMIT   # projects go first


def test_s13_idea_and_commit_excerpt_caps(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Ideas/Long idea.md").write_text(note("idea", "Long idea", "inbox", "Project - Example", "2026-11-01") + "\n".join(f"line {i}" for i in range(31)))
    data = collect(cfg)
    ex = data.excerpts["ideas"]["Long idea"]
    assert len(ex) == pw.IDEA_EXCERPT_LINES + 1 and ex[-1] == "(truncated)"
    repo = next(iter(data.commits))
    data.commits[repo] = [pw.Commit("abc1234", "2026-12-02", f"c{i}") for i in range(41)]
    pw.collect_excerpts(load(cfg), [], data)
    assert len(data.excerpts["commits"][repo]) == pw.REPO_COMMIT_SUBJECTS + 1 and data.excerpts["commits"][repo][-1] == "(truncated)"


def test_s13_excerpt_line_cap(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    cfg.write_text(cfg.read_text() + "\n[weekly]\nexcerpt_lines = 2\n")
    data = collect(cfg)
    ex = data.excerpts["projects"]["Project - Example"]
    assert len(ex) == 3 and ex[-1] == "(truncated)"


def test_s14_waiting_from_state_line_and_paused_reason(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    assert data.waiting == [{"page": "Project - Waiting", "text": "sign the engagement letter"}]   # the state line wins; the paused reason is not duplicated
    (vault / "Notes/Projects/Project - Waiting.md").write_text(project(
        "Waiting", status="paused", revive_when="2027-01-15", history=(row("2026-11-10", "status", "active", "paused", "waiting on a reply"),)))
    data = collect(cfg)
    assert data.waiting == [{"page": "Project - Waiting", "text": "waiting on a reply"}]


def test_pack_round_trip(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    again = pw.WeeklyData.from_json(data.to_json())
    assert again == data
    with pytest.raises(pc.PortfolioError):
        pw.WeeklyData.from_json("{}")
    with pytest.raises(pc.PortfolioError):
        pw.WeeklyData.from_json("not json")


# ------------------------------------------------------------ render snapshot (6)
def render(cfg_path: Path, week: pw.Week = W49, model: dict | None = None, queue: dict | None = None) -> tuple[str, pw.WeeklyData]:
    cfg = load(cfg_path)
    data = collect(cfg_path, week, queue)
    return pw.render_report(cfg, data, model, None, "<!-- decisions %s 0123456789abcdef -->" % week.iso), data


def test_render_frontmatter_and_section_order(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    text, data = render(cfg)
    head = text.split("\n---\n", 1)[0]
    assert head.startswith("---\ntype: weekly-report\nweek: 2026-W49\nfrom: 2026-11-30\nto: 2026-12-06\ngenerated: 2026-12-06\nnarrated: false\n")
    assert f"proposals: {len(data.proposals)}" in head and "decisions_applied: 0" in head
    assert pw.numbered_headings(text) == [1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 10]
    assert text.rstrip("\n").endswith("- ")


def test_render_active_table_per_area_with_shared_and_waiting(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    text, _ = render(cfg)
    s2 = text.split("## 2. Active projects")[1].split("## 3.")[0]
    assert "### personal" in s2 and "### work" in s2 and s2.index("### personal") < s2.index("### work")
    assert "| [[Program - Tooling]] | [[Project - Example]] | active | rows | — |" in s2
    assert "| [[Program - Work]] | [[Project - Also Shared]] | active | (shared) | — |" in s2
    assert "[[Project - Waiting]]" not in s2   # paused projects sit in §4


def test_render_moved_blocked_ideas_lessons_next_week(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    text, _ = render(cfg)
    s3 = text.split("## 3. What moved")[1].split("## 4.")[0]
    assert "### [[Project - Example]]" in s3 and "| 2026-11-30 | status | paused | active | back on | user |" in s3
    assert "- 2026-12-01 · [[Clip A]] · answers \"x\"" in s3 and "`repo`" in s3 and "in-week commit in repo | with pipe" in s3   # a list item, not a cell
    assert "### Shared repos" in s3 and s3.count("in-week commit in shared") == 1
    s4 = text.split("## 4. Blocked and waiting")[1].split("## 5.")[0]
    assert "| [[Project - Waiting]] | sign the engagement letter |" in s4 and "| [[Project - Waiting]] | 2026-11-30 | 2027-01-15 |" in s4
    s5 = text.split("## 5. Ideas review")[1].split("## 6.")[0]
    assert "| [[Exploring idea]] | exploring |" in s5 and "[[Parked passed]] (2026-12-01)" in s5 and "Parked future" not in s5
    s6 = text.split("## 6. Lessons")[1].split("## 7.")[0]
    assert "| [[Measure from entry]] | inbox | Measure age from entry into the state | repo-agents |" in s6
    s7 = text.split("## 7. Next week")[1].split("## 8.")[0]
    assert "- [[Project - Example]]: ship M2" in s7 and "- [[Project - Shared]]: First open step for Shared (from next steps)" in s7


def test_render_unrouted_hygiene_and_monthly_icebox(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    pack = json.loads((FIXTURES / "weekly_queue_pack.json").read_text())
    text, _ = render(cfg, queue=pack)
    s8 = text.split("## 8. Unrouted and program inbox")[1].split("## 9.")[0]
    assert "| 17 | &#35; Fwd: a clip with a heading | unknown_scope | 3d |" in s8 and "voice note \\| with a pipe" in s8
    assert "Behind a login wall: 1 item(s)." in s8 and "Sender holds (not routed): 2." in s8
    old = json.loads((FIXTURES / "weekly_queue_pack.json").read_text())   # a pack from the M2 queue names the state needs_mac: read as needs_login
    old["needs_mac"], old["metrics"]["needs_mac"] = old.pop("needs_login"), old["metrics"].pop("needs_login")
    assert pw.validate_queue_pack(old)["needs_login"] == [{"id": 22, "subject": "https://x.com/u/status/1"}] and old["metrics"] == {"received": 9, "routed": 6, "median_route_minutes": 14, "needs_login": 1, "dropped": 0} and "needs_mac" not in old
    both = {"held": [], "needs_mac": "bad", "needs_login": [{"id": 1, "subject": "x"}], "metrics": {"needs_mac": 9, "needs_login": 1}}   # both keys: the new one wins, the old one goes
    assert pw.validate_queue_pack(both) == {"held": [], "needs_login": [{"id": 1, "subject": "x"}], "metrics": {"needs_login": 1}}
    with pytest.raises(pw.PortfolioError, match="needs_login must be a list"):
        pw.validate_queue_pack({"held": [], "needs_mac": "bad"})
    old_file = tmp_path / "old_pack.json"
    old_file.write_text(json.dumps({"held": [], "needs_mac": [{"id": 5, "subject": "https://x.com/u/status/5"}], "sender_holds": 0, "replies": 0, "metrics": {"routed": 1, "needs_mac": 1}}))
    text_old, _ = render(cfg, queue=pw.load_queue_pack(old_file))
    s8_old = text_old.split("## 8. Unrouted and program inbox")[1].split("## 9.")[0]
    assert "Behind a login wall: 1 item(s)." in s8_old and "needs_login 1" in s8_old and "needs_mac" not in s8_old
    assert "| task | [[Program task]] | [[Program - Tooling]] | inbox |" in s8 and "Held in the daily notes this week:" in s8
    s9 = text.split("## 9. Hygiene")[1].split("## 11.")[0]
    assert "Lint:" in s9 and "Report notes (not counted in the headline):" in s9
    s11 = text.split("## 11. Icebox and completed")[1].split("## 10.")[0]
    assert "| [[Project - Cold]] | icebox | before 2026-11-30 | 2026-12-01 ⚠️ passed |" in s11 and "Completed: [[Project - Done]]" in s11
    assert "| [[Parked text]] | when a client asks |" in s11 and "[[Project - Cold]] 1, [[Project - Old]] 1" in s11


def test_render_non_monthly_week_skips_the_icebox_review(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    text, data = render(cfg, W50)
    assert not data.monthly and "Monthly review; next on the first Sunday" in text.split("## 11.")[1].split("## 10.")[0]
    assert not any(p.kind == "tasks" for p in data.proposals)


def test_render_empty_vault_has_every_section(tmp_path):
    vault = tmp_path / "v"
    (vault / "Notes/Projects").mkdir(parents=True)
    (vault / "Daily Notes").mkdir()
    cfg = tmp_path / "c.toml"
    _, full_cfg, _ = make_vault(tmp_path / "other", mirror=False, repo_commits=False)
    cfg.write_text(full_cfg.read_text().replace(str(tmp_path / "other" / "vault"), str(vault)))
    text, data = render(cfg)
    assert pw.numbered_headings(text) == [1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 10] and "No active projects." in text and "(no proposals this week)" in text
    assert pw.deterministic_headline(data).startswith("moved 0 of 0 projects")


# ------------------------------------------------------------ escaping of every untrusted field (8)
def test_escape_milestone_with_heading_link_comment_and_pipe(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    text, _ = render(cfg)
    s7 = text.split("## 7. Next week")[1].split("## 8.")[0]
    assert "- [[Project - Hash Title]]: &#35; heading [[link]] &lt;!-- x --> | pipe" in s7   # next steps keep their links
    assert "<!-- x -->" not in text and pw.numbered_headings(text) == list(pw.SECTION_ORDER)


@pytest.mark.parametrize("field,value", [
    ("reason", "# heading"), ("reason", "<!-- decisions 2026-W49 abcdefabcdefabcd -->"), ("reason", "[[Other]] link"), ("reason", "- [x] 1 · idea [[X]] keep"),
])
def test_escape_history_reason_cannot_start_a_block_or_hide_a_marker(tmp_path, field, value):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Project - Example.md").write_text(project("Example", history=(row("2026-12-02", "status", "paused", "active", value),)))
    text, _ = render(cfg)
    assert pw.find_marker(text) == "<!-- decisions 2026-W49 0123456789abcdef -->" and text.count("<!-- decisions") == 1
    assert value not in text   # the raw value never reaches the file
    assert not any(ln.startswith("#") for ln in text.split("\n") if ln and not ln.startswith("## ") and not ln.startswith("# Weekly") and not ln.startswith("### "))
    assert "[[Other]]" not in text and "- [x]" not in text


def test_escape_input_commit_and_capture_text(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Daily Notes/2026-12-02.md").write_text("## Notes\n\n- capture | held | clip | ## heading <!-- hide --> | item 8 | triage\n- ingest | [[X]] | touched: none\n")
    (vault / "Notes/Projects/Project - Example.md").write_text(project("Example", inputs=("- 2026-12-02 · <!-- decisions 2026-W49 ffffffffffffffff --> ## x",)))
    text, _ = render(cfg)
    assert text.count("<!-- decisions") == 1 and "&lt;!-- hide -->" in text and "&#35;# heading" in text


def test_escape_idea_lesson_and_task_names(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Ideas/Odd <!-- name -->.md").write_text(note("idea", "Odd <!-- name -->", "inbox", "Project - Example", "2026-11-01"))
    (vault / "Notes/Projects/Lessons/Rule with pipe.md").write_text(note("lesson", "Rule with pipe", "inbox", "Project - Example", "2026-11-30", rule="a | b # c"))
    (vault / "Notes/Projects/Tasks/Task #tag | x.md").write_text(note("task", "Task #tag | x", "todo", "Project - Example", "2026-01-01"))
    text, data = render(cfg)
    assert "| a \\| b # c |" in text   # cells escape the pipe; a mid-line # is not a heading or tag
    assert "<!-- name -->" not in text and "[[Odd !-- name --]]" in text and "[[Task tag x]]" in text   # a page name cannot open a comment, a heading anchor or a table cell
    assert all("\n" not in p.line and "|" not in p.line.replace("\\|", "") for p in data.proposals)


def test_escape_queue_pack_fields(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    pack = {"held": [{"id": "<!-- x -->", "subject": "[[Link]]", "reason": "- [x] 1", "age": "| 2d"}]}
    text, _ = render(cfg, queue=pack)
    s8 = text.split("## 8.")[1].split("## 9.")[0]
    assert "| &lt;!-- x --> | &#91;&#91;Link]] | &#45; &#91;x] 1 | &#124; 2d |" in s8


# ------------------------------------------------------------ headline, proposals, ledger hashes (6)
def test_deterministic_headline_counts(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg, queue=json.loads((FIXTURES / "weekly_queue_pack.json").read_text()))
    h = pw.deterministic_headline(data)
    assert h.startswith("moved 3 of 4 projects · waiting on you 1 · proposals ") and "· not understood 0 · captures held 3 · hygiene " in h


def test_proposals_every_kind_numbered_in_order(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    kinds = [p.kind for p in data.proposals]
    assert [p.n for p in data.proposals] == list(range(1, len(kinds) + 1))
    assert kinds.index("lesson") < kinds.index("status") < kinds.index("task") < kinds.index("tasks") < kinds.index("candidate") and kinds[-1] == "candidate"
    lines = {p.line for p in data.proposals}
    assert "idea [[Old idea]] park until 2027-03-06: in inbox since September 2026" in lines
    assert "idea [[New idea]] keep" in lines and "idea [[Parked passed]] keep" in lines
    assert "status [[Project - Cold]] active: revive condition passed (2026-12-01)" in lines
    assert "task [[Stale task]] drop: untouched since 2026-02-18" in lines
    assert "tasks [[Project - Cold]] drop: 1 open task(s) of an icebox or archived project" in lines


def test_proposal_hash_ignores_checkbox_number_and_markers():
    base = pw.proposal_hash("idea [[X]] park until 2027-02-01: no capture")
    for variant in ("- [ ] 1 · idea [[X]] park until 2027-02-01: no capture", "- [x] 1 · idea [[X]] park until 2027-02-01: no capture",
                    "* [X] 12 · idea  [[X]]  park until 2027-02-01: no capture", "idea [[X]] park until 2027-02-01: no capture · applied 2026-12-07",
                    "1) [ ] idea [[X]] park until 2027-02-01: no capture · not understood: x"):
        assert pw.proposal_hash(variant) == base, variant
    assert pw.proposal_hash("idea [[X]] park until 2027-02-01: no capture!") != base


def test_apply_writes_proposal_hashes_and_batches_to_the_ledger_last(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    order: list[str] = []
    real = pw.write_changes

    def spy(changes):
        order.extend(c.path.name for c in changes)
        return real(changes)
    monkeypatch.setattr(pw, "write_changes", spy)
    rc, out, err = run(cfg, "--now", NOW, "--apply", "--json", capsys=capsys)
    assert rc == 0, err
    assert order[:3] == [".structure-signals.json", "Weekly 2026-W49.md", "2026-12-06.md"] and order[-1] == ".decisions-ledger.json"   # the store row lands with the report
    ledger = json.loads((vault / "Notes/Projects/Weekly/.decisions-ledger.json").read_text())
    summary = json.loads(out)
    assert set(ledger["proposals"]["2026-W49"]) == {str(p["n"]) for p in summary["proposals"]}
    assert all(ledger["proposals"]["2026-W49"][str(p["n"])] == {"hash": p["hash"], "line": p["line"], "kind": p["kind"]} for p in summary["proposals"])
    assert ledger["batches"]["2026-W49"] == {"Project - Cold": ["Notes/Projects/Tasks/Cold task.md"], "Project - Old": ["Notes/Projects/Tasks/Old task.md"]}
    assert ledger["keys"] == {}


def test_rendered_checkbox_lines_hash_to_the_ledger(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    run(cfg, "--now", NOW, "--apply", capsys=capsys)
    text = (vault / "Notes/Projects/Weekly/Weekly 2026-W49.md").read_text()
    ledger = json.loads((vault / "Notes/Projects/Weekly/.decisions-ledger.json").read_text())["proposals"]["2026-W49"]
    boxes = [ln for ln in text.split("\n") if ln.startswith("- [ ] ")]
    assert len(boxes) == len(ledger) > 0
    for ln in boxes:
        n = ln.split("·")[0].split("]")[1].strip()
        assert pw.proposal_hash(ln) == ledger[n]["hash"]


def test_headline_out_carries_proposals_and_open_items(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    out_file = tmp_path / "headline.txt"
    rc, _, _ = run(cfg, "--now", NOW, "--headline-out", str(out_file), capsys=capsys)
    body = out_file.read_text()
    assert rc == 0 and body.startswith("moved 3 of 4 projects") and "Proposed:\n1. " in body and "Waiting on you:\n- Project - Waiting: sign the engagement letter" in body


# ------------------------------------------------------------ §10 CommonMark shape (3)
def test_decisions_block_shape(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    text, data = render(cfg)
    s10 = text.split("## 10. Decisions and overrides\n")[1].split("\n")
    assert s10[0] == "" and s10[1] == "> Applied since last report: none" and s10[2] == ""
    assert s10[3].startswith("Proposed (tick a box") and s10[4] == "" and s10[5].startswith("- [ ] 1 · ")
    i = s10.index("<!-- decisions 2026-W49 0123456789abcdef -->")
    assert s10[i - 1] == "" and s10[i + 1] == "" and s10[i + 2].startswith("Your lines") and s10[i + 3] == "" and s10[i + 4] == "- "


def test_decisions_block_renders_no_setext_heading_and_one_empty_item(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    text, _ = render(cfg)
    s10 = text.split("## 10. Decisions and overrides\n")[1].split("\n")
    for i, ln in enumerate(s10):
        if ln.strip() in ("-", "- "):
            assert s10[i - 1] == "", "an empty item right under text would be a setext underline"
    assert s10.count("- ") == 1 and pw.numbered_headings(text)[-1] == 10
    assert not any(ln.startswith("> Proposed") for ln in s10)


def test_decisions_block_proposed_line_outside_the_blockquote_with_applied_list(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    c = load(cfg)
    data = collect(cfg)
    data.applied_since_last = ["status Example paused (2026-12-02)", "# not a heading"]
    text = pw.render_report(c, data, None, None, "<!-- decisions 2026-W49 0123456789abcdef -->")
    s10 = text.split("## 10. Decisions and overrides\n\n")[1]
    assert s10.startswith("> Applied since last report: status Example paused (2026-12-02); &#35; not a heading\n\nProposed (")


# ------------------------------------------------------------ --apply twice (2), --force keeps §10 (2)
def test_apply_writes_file_daily_line_register_and_second_apply_is_3(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path)
    rc, out, err = run(cfg, "--now", NOW, "--apply", capsys=capsys)
    assert rc == 0 and out == "" and "restore point: tag pre-weekly-" in err and "wrote Notes/Projects/Weekly/Weekly 2026-W49.md" in err
    weekly = (vault / "Notes/Projects/Weekly/Weekly 2026-W49.md").read_text()
    assert weekly.startswith("---\ntype: weekly-report\nweek: 2026-W49\n")
    daily = (vault / "Daily Notes/2026-12-06.md").read_text()
    assert "\n- weekly | [[Weekly 2026-W49]] | moved 5 | decisions 0 applied, 0 not understood | hygiene " in daily and "| tag pre-weekly-" in daily
    assert (vault / "Notes/Projects/Project Portfolio.md").read_text().startswith("---\ntype: register\n")
    rc, _, err = run(cfg, "--now", NOW, "--apply", capsys=capsys)
    assert rc == 3 and "up to date" in err
    assert (vault / "Daily Notes/2026-12-06.md").read_text() == daily


def test_apply_creates_the_daily_note_from_the_template_and_the_weekly_dir(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Daily Notes/2026-12-06.md").unlink()
    rc, _, err = run(cfg, "--now", NOW, "--apply", capsys=capsys)
    assert rc == 0, err
    daily = (vault / "Daily Notes/2026-12-06.md").read_text()
    assert daily.startswith("---\ntags: [daily]\n---\n## Notes\n\n- weekly | [[Weekly 2026-W49]]")


def test_force_rerenders_and_keeps_the_decisions_block_and_ledger(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path)   # mirror on: the production branch, where the daily line carries the tag
    run(cfg, "--now", NOW, "--apply", capsys=capsys)
    path = vault / "Notes/Projects/Weekly/Weekly 2026-W49.md"
    text = path.read_text()
    marker = pw.find_marker(text)
    edited = text.replace("\n- \n", "\n- status [[Project - Example]] paused until 2027-01-01: typed by hand\n- \n").replace("- [ ] 1 ·", "- [x] 1 ·")
    path.write_text(edited)
    ledger_before = (vault / "Notes/Projects/Weekly/.decisions-ledger.json").read_text()
    (vault / "Notes/Projects/Project - Example.md").write_text(project("Example", milestone="changed later"))
    (vault / "Notes/Projects/Ideas/Late idea.md").write_text(note("idea", "Late idea", "inbox", "Project - Example", "2026-12-05"))   # today's proposals differ
    (vault / "Notes/Projects/Tasks/Late cold task.md").write_text(note("task", "Late cold task", "todo", "Project - Cold", "2026-12-05"))   # and today's batches differ
    rc, _, err = run(cfg, "--now", NOW, "--apply", "--force", capsys=capsys)
    assert rc == 0, err
    after = path.read_text()
    assert after.split("## 10. Decisions and overrides\n")[1] == edited.split("## 10. Decisions and overrides\n")[1]
    assert pw.find_marker(after) == marker and "changed later" in after
    assert (vault / "Notes/Projects/Weekly/.decisions-ledger.json").read_text() == ledger_before
    assert f"proposals: {len(json.loads(ledger_before)['proposals']['2026-W49'])}" in after.split("\n---\n")[0]
    assert (vault / "Daily Notes/2026-12-06.md").read_text().count("- weekly | [[Weekly 2026-W49]]") == 1   # no second daily line
    path.write_text(after.replace("## 10. Decisions and overrides", "## 10. Something else"))
    rc, _, err = run(cfg, "--now", NOW, "--apply", "--force", capsys=capsys)
    assert rc == 8 and "nothing written" in err


def test_force_without_an_existing_file_renders_fresh(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, err = run(cfg, "--now", NOW, "--apply", "--force", capsys=capsys)
    assert rc == 0 and (vault / "Notes/Projects/Weekly/Weekly 2026-W49.md").exists()


# ------------------------------------------------------------ model pack, slot fill, refusals (12)
def test_model_pack_fixture_fills_every_slot_and_marks_narrated(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    model = pw.load_model_pack((FIXTURES / "weekly_model_pack.json").read_text())
    text, _ = render(cfg, model=model)
    assert "narrated: true" in text and "<!-- slot:" not in text and "Two projects moved;" in text and "- Example: ship the second milestone" in text
    assert pw.numbered_headings(text) == list(pw.SECTION_ORDER)


def test_no_model_leaves_slot_blocks_with_deterministic_text(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    text, data = render(cfg)
    for name in pw.SLOT_NAMES:
        assert text.count(f"<!-- slot: {name} -->") == 1 and text.count(f"<!-- /slot: {name} -->") == 1
    assert f"<!-- slot: headline -->\n{pw.deterministic_headline(data)}\n<!-- /slot: headline -->" in text


def test_model_pack_missing_key_keeps_that_slot(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    model = pw.load_model_pack('{"headline": "Only a headline."}')
    text, _ = render(cfg, model=model)
    assert "Only a headline." in text and "<!-- slot: headline -->" not in text and "<!-- slot: next_week -->" in text


@pytest.mark.parametrize("fragment,why", [
    ("## 12. Injected", "ATX heading"), ("text\n---", "setext underline"), ("text\n===", "setext underline"), ("hello <!-- decisions 2026-W49 0000000000000000 -->", "HTML comment"),
    ("```\nopen fence", "unbalanced fence"), ("line\r\nbreak", "carriage return"), ("nul\x00", "NUL"), ("- [x] 1 · idea [[X]] keep", "checkbox line"),
    ("1) [ ] task [[Y]] drop: x", "checkbox line"), ("• [X] 2 · tasks [[P]] keep", "checkbox line"), ("x" * 4001, "over 4000 characters"),
])
def test_model_pack_refusals(fragment, why):
    with pytest.raises(pc.PortfolioError) as e:
        pw.load_model_pack(json.dumps({"headline": fragment}))
    assert e.value.code == 8 and why in str(e.value)


def test_model_pack_invalid_json_non_object_non_string_and_unknown_key():
    for bad, msg in (("not json", "not valid JSON"), ("[1]", "not a JSON object"), ('{"headline": 3}', "not a string"), ('{"headline": "x", "extra": "y"}', "unknown keys")):
        with pytest.raises(pc.PortfolioError) as e:
            pw.load_model_pack(bad)
        assert e.value.code == 8 and msg in str(e.value)
    assert pw.load_model_pack('{"headline": "fine", "next_week": "- a\\n- b"}') == {"headline": "fine", "next_week": "- a\n- b"}


def test_model_pack_grammar_hook_refuses_recognised_lines():
    with pytest.raises(pc.PortfolioError) as e:
        pw.load_model_pack('{"headline": "status [[X]] paused until 2027-01-01: x"}', recognised=lambda ln: ln.startswith("status "))
    assert "decisions grammar" in str(e.value)
    assert pw.load_model_pack('{"headline": "plain prose"}', recognised=lambda ln: ln.startswith("status ")) == {"headline": "plain prose"}


def test_fill_slots_heading_check_rejects_a_fragment_that_breaks_the_section_set():
    text = "## 1. Headline\n\n<!-- slot: headline -->\nx\n<!-- /slot: headline -->\n\n## 2. Active projects\n"
    with pytest.raises(pc.PortfolioError) as e:
        pw.fill_slots(text, {"headline": "fine"})
    assert e.value.code == 8 and "heading check failed" in str(e.value)
    full = "\n".join(f"## {n}. {pw.SECTION_TITLES[n]}\n" for n in pw.SECTION_ORDER)
    assert pw.numbered_headings(full) == list(pw.SECTION_ORDER)
    swapped = full.replace("## 11. Icebox and completed\n\n## 10. Decisions and overrides", "## 10. Decisions and overrides\n\n## 11. Icebox and completed")
    with pytest.raises(pc.PortfolioError):
        pw.check_headings(swapped)


def test_numbered_headings_is_atx_only_and_skips_fences():
    text = "## 1. Headline\n\n2. Active projects\n---\n\n```\n## 3. What moved\n```\n"
    assert pw.numbered_headings(text) == [1]   # "2. x" over "---" is a list item and a thematic break, not a heading


def test_fill_slots_requires_exactly_one_block_per_named_slot():
    text = "## 1. Headline\n<!-- slot: headline -->\na\n<!-- /slot: headline -->\n<!-- slot: headline -->\nb\n<!-- /slot: headline -->\n"
    with pytest.raises(pc.PortfolioError) as e:
        pw.fill_slots(text, {"headline": "x"})
    assert "exactly one slot block" in str(e.value)
    with pytest.raises(pc.PortfolioError) as e:
        pw.fill_slots("<!-- slot: headline -->\nno close\n", {"headline": "x"})
    assert "no closing line" in str(e.value)


def test_fill_slots_in_place_then_exit_3(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    run(cfg, "--now", NOW, "--apply", capsys=capsys)
    path = vault / "Notes/Projects/Weekly/Weekly 2026-W49.md"
    before = path.read_text()
    rc, out, _ = run(cfg, "--week", "2026-W49", "--now", NOW, "--fill-slots", "--model-pack", str(FIXTURES / "weekly_model_pack.json"), capsys=capsys)
    assert rc == 0 and "narrated: true" in out and path.read_text() == before   # dry run prints only
    rc, _, err = run(cfg, "--week", "2026-W49", "--now", NOW, "--model-pack", str(FIXTURES / "weekly_model_pack.json"), capsys=capsys)
    assert rc == 2 and "needs --from-pack" in err
    rc, out, _ = run(cfg, "--week", "2026-W49", "--now", NOW, "--fill-slots", "--model-pack", str(FIXTURES / "weekly_model_pack.json"), "--apply", capsys=capsys)
    after = path.read_text()
    assert rc == 0 and "narrated: true" in after and "<!-- slot:" not in after
    assert after.split("## 10. Decisions and overrides")[1] == before.split("## 10. Decisions and overrides")[1]
    rc, _, err = run(cfg, "--week", "2026-W49", "--now", NOW, "--fill-slots", "--model-pack", str(FIXTURES / "weekly_model_pack.json"), "--apply", capsys=capsys)
    assert rc == 3 and "already narrated" in err


def test_fill_slots_refused_pack_writes_nothing_and_is_8(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    run(cfg, "--now", NOW, "--apply", capsys=capsys)
    path = vault / "Notes/Projects/Weekly/Weekly 2026-W49.md"
    before = path.read_text()
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"headline": "## 12. New section"}))
    rc, _, err = run(cfg, "--week", "2026-W49", "--now", NOW, "--fill-slots", "--model-pack", str(bad), "--apply", capsys=capsys)
    assert rc == 8 and path.read_text() == before and "refused" in err


def test_pack_out_and_from_pack_render_the_same_report(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    pack = tmp_path / "pack.json"
    rc, out1, _ = run(cfg, "--now", NOW, "--pack-out", str(pack), capsys=capsys)
    assert rc == 0 and pack.exists()
    (vault / "Notes/Projects/Project - Example.md").write_text(project("Example", milestone="changed after the freeze"))
    rc, out2, _ = run(cfg, "--now", NOW, "--from-pack", str(pack), capsys=capsys)
    strip = lambda s: "\n".join(ln for ln in s.split("\n") if not ln.startswith("<!-- decisions"))
    assert rc == 0 and strip(out1) == strip(out2) and "changed after the freeze" not in out2
    rc, _, err = run(cfg, "--week", "2026-W48", "--now", NOW, "--from-pack", str(pack), capsys=capsys)
    assert rc == 2 and "pack is for 2026-W49" in err


def test_s14_waiting_reason_comes_from_the_newest_paused_row(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Project - Waiting.md").write_text(project(
        "Waiting", status="paused", revive_when="2027-01-15",
        history=(row("2026-11-20", "status", "active", "paused", "waiting on the newest reply"), row("2026-11-15", "status", "paused", "active", "resumed"),
                 row("2026-11-10", "status", "active", "paused", "waiting on an old reply"))))
    data = collect(cfg)
    assert data.waiting == [{"page": "Project - Waiting", "text": "waiting on the newest reply"}]


def test_s10_pause_start_is_the_current_spell_not_the_first_ever(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Project - Frozen.md").write_text(project(
        "Frozen", status="icebox", revive_when="",
        history=(row("2026-11-30", "status", "paused", "icebox", "ice"), row("2026-11-20", "status", "active", "paused", "second pause"),
                 row("2026-11-15", "status", "icebox", "active", "revived"), row("2026-10-01", "status", "active", "icebox", "first ice"))))
    data = collect(cfg)
    assert next(e for e in data.icebox if e.name == "Project - Frozen").since == "2026-11-20"


def test_s8_non_ascii_task_path_gets_its_commit_date(tmp_path):
    vault, cfg, _ = make_vault(tmp_path)
    name = "Caf\u00e9 task"
    (vault / "Notes/Projects/Tasks" / f"{name}.md").write_text(note("task", name, "todo", "Project - Example", "2026-01-01"))
    gd = tmp_path / "mirror.git"
    env = dict(GIT_ENV, GIT_AUTHOR_DATE="2026-11-26T12:00:00", GIT_COMMITTER_DATE="2026-11-26T12:00:00")
    subprocess.run(["git", "--git-dir", str(gd), "--work-tree", str(vault), "add", "-A", "--", "Notes/Projects/Tasks"], check=True, env=env)
    subprocess.run(["git", "--git-dir", str(gd), "--work-tree", str(vault), "commit", "-q", "-m", "add the accented task"], check=True, env=env)
    data = collect(cfg)
    assert not any(Path(t.path).stem == name for t in data.stale_tasks)   # aged from the 2026-11-26 commit, not from created


def test_no_model_and_model_pack_are_exclusive(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    with pytest.raises(SystemExit):
        run(cfg, "--no-model", "--model-pack", str(FIXTURES / "weekly_model_pack.json"), capsys=capsys)


def test_shrink_pack_falls_back_to_the_commit_lists(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    repo = next(iter(data.commits))
    data.commits[repo] = [pw.Commit("abc1234", "2026-12-02", "x" * 1000) for _ in range(500)]
    pw.shrink_pack(data)
    assert data.truncated and len(data.commits[repo]) == pw.REPO_COMMIT_SUBJECTS and len(data.to_json().encode()) <= pw.PACK_LIMIT


def test_shrink_pack_bounds_the_model_copy_only_so_large_signals_keep_excerpts_and_commits(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    excerpts_before, commits_before = json.dumps(data.excerpts, sort_keys=True), {k: len(v) for k, v in data.commits.items()}
    row = pw.SignalRow("project", "", "active", False, "m", False, people=["@P" * 50] * 100)
    data.signals = {f"Project - S{i}": row for i in range(200)}
    data.store_window = {"2026-W48": dict(data.signals)}
    data.routed_rows = [{"id": i, "subject": "x" * 500, "pages": [], "people": []} for i in range(200)]
    assert len(data.to_json().encode()) > pw.PACK_LIMIT and pw.model_pack_bytes(data) <= pw.PACK_LIMIT
    pw.shrink_pack(data)
    assert not data.truncated and json.dumps(data.excerpts, sort_keys=True) == excerpts_before and {k: len(v) for k, v in data.commits.items()} == commits_before
    assert len(json.loads(data.to_json())["signals"]) == 200   # the pack file still holds the signals the render needs
    view = pw.model_view(json.loads(data.to_json()) | {"queue": {"held": [], "routed": [{"id": 1}]}})
    assert not {"signals", "store_window", "routed_rows", "repo_dirs"} & set(view) and view["queue"] == {"held": []}


def test_from_pack_with_apply_still_checks_the_due_time(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    pack = tmp_path / "pack.json"
    run(cfg, "--now", NOW, "--pack-out", str(pack), capsys=capsys)
    rc, out, _ = run(cfg, "--week", "2026-W49", "--now", "2026-12-06T17:00", "--from-pack", str(pack), capsys=capsys)
    assert rc == 0 and "# Weekly 2026-W49" in out   # a preview from a frozen pack may run early
    rc, _, err = run(cfg, "--week", "2026-W49", "--now", "2026-12-06T17:00", "--from-pack", str(pack), "--apply", capsys=capsys)
    assert rc == 2 and "not due" in err


def test_unknown_area_lands_under_unclassified_with_a_note(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Project - Odd.md").write_text(project("Odd", area="hobby"))
    text, data = render(cfg)
    s2 = text.split("## 2. Active projects")[1].split("## 3.")[0]
    assert "### unclassified" in s2 and "[[Project - Odd]]" in s2 and any("area 'hobby'" in h for h in data.hygiene)


def test_escape_revive_when_and_promote_to_in_proposals(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Lessons/Odd target.md").write_text(note("lesson", "Odd target", "inbox", "Project - Example", "2026-11-30", rule="r", promote_to="rm -rf · applied"))
    data = collect(cfg)
    assert "lesson [[Odd target]] promote to project" in {p.line for p in data.proposals}
    data.revive_candidates = [pw.IceboxEntry("Project - Cold", "icebox", "", "<!-- x --> · applied 2026-12-01 [[Y]]", True)]
    data.proposals = pw.build_proposals(load(cfg), W49, data)
    line = next(p.line for p in data.proposals if p.kind == "status")
    assert "<!--" not in line and "[[Y]]" not in line and " · " not in line and " - applied" in line
    assert pw.proposal_hash(line) == pw.proposal_hash(line + " · applied 2026-12-07")   # only the marker 6c appends is stripped


def test_model_pack_refuses_headings_and_checkboxes_inside_quotes_and_lists():
    for frag, why in (("> - [ ] 3 · idea [[I a b]] park", "checkbox line"), ("- - [ ] nested", "checkbox line"), ("- [/] obsidian task", "checkbox line"),
                      ("> ## quote heading", "ATX heading"), ("- # list heading", "ATX heading"), ("##", "ATX heading"), ("> <div>", "HTML block")):
        with pytest.raises(pc.PortfolioError) as e:
            pw.load_model_pack(json.dumps({"headline": frag}))
        assert why in str(e.value), frag
    assert pw.load_model_pack(json.dumps({"headline": "> a quoted line\n- a list item with [brackets] and # not a heading"}))["headline"]


def test_apply_refuses_before_tagging_when_the_daily_note_lacks_the_heading(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path)
    (vault / "Daily Notes/2026-12-06.md").write_text("# no notes heading\n\n- free text\n")
    gd = tmp_path / "mirror.git"
    tags_before = subprocess.run(["git", "--git-dir", str(gd), "tag"], capture_output=True, text=True, env=GIT_ENV).stdout
    rc, _, err = run(cfg, "--now", NOW, "--apply", capsys=capsys)
    assert rc == 4 and not (vault / "Notes/Projects/Weekly/Weekly 2026-W49.md").exists()
    assert subprocess.run(["git", "--git-dir", str(gd), "tag"], capture_output=True, text=True, env=GIT_ENV).stdout == tags_before   # nothing tagged


def test_force_needs_this_weeks_marker_inside_section_10(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    run(cfg, "--now", NOW, "--apply", capsys=capsys)
    report = vault / "Notes/Projects/Weekly/Weekly 2026-W49.md"
    text = report.read_text()
    marker = pw.find_marker(text)
    report.write_text(text.replace(marker, "").replace("## 1. Headline\n", f"## 1. Headline\n\n{marker}\n"))   # marker above §10 only
    rc, _, err = run(cfg, "--now", NOW, "--apply", "--force", capsys=capsys)
    assert rc == 8 and "this week's marker" in err and report.read_text().count(marker) == 1
    report.write_text(text.replace(marker, marker.replace("2026-W49", "2026-W48")))
    rc, _, err = run(cfg, "--now", NOW, "--apply", "--force", capsys=capsys)
    assert rc == 8


def test_fill_slots_rejects_an_empty_model_pack(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    run(cfg, "--now", NOW, "--apply", capsys=capsys)
    empty = tmp_path / "empty.json"; empty.write_text("{}")
    rc, _, err = run(cfg, "--week", "2026-W49", "--now", NOW, "--fill-slots", "--model-pack", str(empty), "--apply", capsys=capsys)
    assert rc == 2 and "narrated: false" in (vault / "Notes/Projects/Weekly/Weekly 2026-W49.md").read_text()


def test_escape_text_keeping_links_blocks_an_invisible_embed():
    assert pw.escape_text_keeping_links("!\u200b[[Secret]]") == "&#33;[[Secret]]"
    assert pw.escape_text_keeping_links("!\x00[[Secret]]") == "&#33;[[Secret]]"


def test_pack_and_ledger_lines_reject_math_comment_tag_and_separator_characters(tmp_path, capsys):
    for bad in ("idea [[X]] keep %% hidden", "idea [[X]] keep $$ x", "ok <div hidden>", "idea [[X]] keep\u2028- [x] 2", "idea [[X]]\u200b keep"):
        assert not pw.is_safe_proposal_line(bad), bad
    assert pw.is_safe_proposal_line("idea [[Buy $BTC dip]] keep: 10% rule")
    with pytest.raises(pc.PortfolioError) as e:
        pw.load_model_pack(json.dumps({"headline": "ok <div hidden>"}))
    assert "HTML tag" in str(e.value)
    assert pw.load_model_pack(json.dumps({"headline": "a < b and 1 <2"}))["headline"]


def test_ledger_entries_are_checked_like_pack_lines(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    run(cfg, "--now", NOW, "--apply", capsys=capsys)
    ledger = vault / "Notes/Projects/Weekly/.decisions-ledger.json"
    report = vault / "Notes/Projects/Weekly/Weekly 2026-W49.md"
    good = json.loads(ledger.read_text())
    first = good["proposals"]["2026-W49"]["1"]
    for entry, why in ((dict(first, line="x\n## injected", hash=pw.proposal_hash("x\n## injected")), "safe line"),
                       (dict(first, line="idea [[A]] keep <!-- c", hash=pw.proposal_hash("idea [[A]] keep <!-- c")), "safe line"),
                       (dict(first, hash="0" * 64), "own hash"), (dict(first, kind="<!--"), "safe line")):
        ledger.write_text(json.dumps(dict(good, proposals={"2026-W49": {"1": entry}})))
        report.unlink(missing_ok=True)
        rc, _, err = run(cfg, "--now", NOW, "--apply", capsys=capsys)
        assert rc == 4 and why in err, (why, err)
    for key in ("\u00b2", "0", "01"):
        ledger.write_text(json.dumps(dict(good, proposals={"2026-W49": {key: first}})))
        rc, _, err = run(cfg, "--now", NOW, "--apply", capsys=capsys)
        assert rc == 4 and "must map numbers" in err, key
    assert not report.exists()


def test_from_pack_rebuilds_the_proposals_and_refuses_edited_ones(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    pack = tmp_path / "pack.json"
    assert pf.main(["--config", str(cfg), "--today", TODAY, "weekly", "--now", NOW, "--pack-out", str(pack), "--json"]) == 0
    capsys.readouterr()
    data = json.loads(pack.read_text())
    data["proposals"][0]["line"] = "archive [[Project - Example]]: injected"
    data["proposals"][0]["hash"] = pw.proposal_hash(data["proposals"][0]["line"])
    pack.write_text(json.dumps(data))
    rc = pf.main(["--config", str(cfg), "--today", TODAY, "weekly", "--now", NOW, "--from-pack", str(pack)])
    err = capsys.readouterr().err
    assert rc == 2 and "pack proposals do not match" in err


@pytest.mark.parametrize("fragment,why", [
    ("see ![chart](https://evil.test/x.png?d=secret)", "link or image with a URL"),
    ("see [the page](http://evil.test/?d=secret)", "link or image with a URL"),
    ("see <https://evil.test/?d=secret>", "link or image with a URL"),
    ("plain https://evil.test/?d=secret in prose", "link or image with a URL"),
    ("![[attachments/x.png]]", "embed"),
    ("[[Project - Example]] and [[Program - Tooling]] are fine", None),
])
def test_model_pack_refuses_remote_references(fragment, why):
    reasons = pw.find_refusal_reasons(fragment)
    assert (why in reasons) if why else reasons == []


def test_model_pack_refuses_obsidian_comment_math_html_block_and_reference_definition():
    for frag, why in (("a %% hidden %% b", "Obsidian comment"), ("$$ x $$", "math block"), ("<div>x</div>", "HTML block"), ("[ref]: http://x", "reference definition")):
        with pytest.raises(pc.PortfolioError) as e:
            pw.load_model_pack(json.dumps({"headline": frag}))
        assert why in str(e.value)


def test_escape_text_keeping_links_never_embeds_and_cleans_targets():
    assert pw.escape_text_keeping_links("see ![[Page]] and [[A|b #tag]]") == "see &#33;[[Page]] and [[A|b &#35;tag]]"
    assert pw.escape_text_keeping_links("[[<!-- x -->]] [[$$ y %%]]") == "[[!-- x --]] [[y]]"
    assert pw.escape_text_keeping_links("see [[$BTC]] and [[10% rule]]") == "see [[$BTC]] and [[10% rule]]"   # tickers keep their dollar sign
    assert pw.format_link("Buy $BTC dip") == "[[Buy $BTC dip]]"
    assert pw.escape_text_keeping_links("[[Page^blk]]") == "[[Page blk]]"
    assert "[[" not in pw.escape_text_keeping_links("[[Page#Heading]]")   # a heading link is not a page reference; it is escaped as text


def test_s2_recorded_value_unchanged_row_is_excluded_by_reason(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    assert not any("value unchanged" in m.reason for m in data.moved)
    assert any(m.date == "2026-12-06" and m.field == "milestone" for m in data.moved)   # the same shape without the marker counts


def test_s8_task_age_is_the_newest_qualifying_commit(tmp_path):
    vault, cfg, _ = make_vault(tmp_path)
    task = vault / "Notes/Projects/Tasks/Twice.md"
    gd = tmp_path / "mirror.git"
    for when, body in (("2026-08-01", "first"), ("2026-11-26", "second")):
        task.write_text(note("task", "Twice", "todo", "Project - Example", "2026-01-01") + body)
        env = dict(GIT_ENV, GIT_AUTHOR_DATE=f"{when}T12:00:00", GIT_COMMITTER_DATE=f"{when}T12:00:00")
        subprocess.run(["git", "--git-dir", str(gd), "--work-tree", str(vault), "add", "-A", "--", "Notes/Projects/Tasks"], check=True, env=env)
        subprocess.run(["git", "--git-dir", str(gd), "--work-tree", str(vault), "commit", "-q", "-m", f"edit {body}"], check=True, env=env)
    data = collect(cfg)
    assert not any(Path(t.path).stem == "Twice" for t in data.stale_tasks)   # 2026-11-26, not 2026-08-01, is the age


def test_proposals_idea_park_threshold_and_sunday_revive(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Ideas/Sixty.md").write_text(note("idea", "Sixty", "inbox", "Project - Example", "2026-10-07"))
    (vault / "Notes/Projects/Ideas/Sixty one.md").write_text(note("idea", "Sixty one", "inbox", "Project - Example", "2026-10-06"))
    (vault / "Notes/Projects/Ideas/Sunday parked.md").write_text(note("idea", "Sunday parked", "parked", "Project - Example", "2026-01-01", revive_when="2026-12-06"))
    (vault / "Notes/Projects/Lessons/No target.md").write_text(note("lesson", "No target", "inbox", "Project - Example", "2026-11-30", rule="r", promote_to=""))
    data = collect(cfg)
    lines = {p.line for p in data.proposals}
    assert "idea [[Sixty]] keep" in lines and any(l.startswith("idea [[Sixty one]] park until 2027-03-06") for l in lines)
    assert any(c.name == "Sunday parked" for c in data.revive_candidates)   # the Sunday itself counts
    assert "lesson [[No target]] promote to project" in lines


def test_error_paths_lint_register_and_repo_timeout_land_in_hygiene(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path)
    monkeypatch.setattr(pw, "lint_vault", lambda *a, **k: (_ for _ in ()).throw(pc.PortfolioError(4, "lint broke")))
    monkeypatch.setattr(pw, "git_run", lambda *a, **k: None)   # every repo git call times out
    data = collect(cfg)
    assert any("lint did not run: lint broke" in h for h in data.hygiene) and data.lint_total == 0
    assert all(v == [] for v in data.commits.values()) and data.repo_errors
    monkeypatch.setattr(pw, "plan_register", lambda *a, **k: (_ for _ in ()).throw(pc.PortfolioError(2, "register broke")))
    rc, out, err = run(cfg, "--now", NOW, "--apply", "--json", capsys=capsys)
    assert rc == 0 and any("register not regenerated: register broke" in n for n in json.loads(out)["register_notes"])


def test_two_undated_input_lines_are_counted_once_per_page(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Project - Example.md").write_text(project("Example", inputs=("- first undated", "- second undated", "```", "- fenced undated", "```")))
    data = collect(cfg)
    assert [h for h in data.hygiene if "Project - Example" in h and "undated" in h] == ["Project - Example: 2 undated line(s) under ## Inputs"]


def test_s11_queue_metrics_and_sender_holds_are_not_rows(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    pack = json.loads((FIXTURES / "weekly_queue_pack.json").read_text())
    pack["held"].append({"id": 30, "subject": "from a stranger", "reason": "sender", "age": "2d"})
    text, _ = render(cfg, queue=pack)
    s8 = text.split("## 8.")[1].split("## 9.")[0]
    assert "from a stranger" not in s8 and "| 17 |" in s8 and "Sender holds (not routed): 2." in s8
    assert "Capture metrics this week: received 9, routed 6, median_route_minutes 14, needs_login 1, dropped 0; replies 0." in s8


def test_decisions_block_parses_as_commonmark(tmp_path):
    from markdown_it import MarkdownIt
    text, _ = render(cfg_of(make_vault(tmp_path, mirror=False)))
    block = "## 10." + text.split("## 10.")[1]
    tokens = MarkdownIt("commonmark").parse(block)
    headings = [t for t in tokens if t.type == "heading_open"]
    assert len(headings) == 1 and headings[0].tag == "h2"   # nothing in the block becomes a heading, setext included
    assert "blockquote_open" in {t.type for t in tokens}
    paragraphs = [t.content for t in tokens if t.type == "inline" and t.content.startswith("Proposed (tick a box")]
    assert len(paragraphs) == 1
    lists = [t for t in tokens if t.type == "bullet_list_open"]
    assert len(lists) == 2   # the proposals list and the one empty "- " item for the user's lines


def cfg_of(made):
    return made[1]


def test_from_pack_rejects_bad_dates_queue_and_renormalises_proposal_lines(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    pack = tmp_path / "pack.json"
    run(cfg, "--now", NOW, "--pack-out", str(pack), capsys=capsys)
    good = json.loads(pack.read_text())
    bad = dict(good, sunday="2026-12-07"); pack.write_text(json.dumps(bad))
    rc, _, err = run(cfg, "--week", "2026-W49", "--now", NOW, "--from-pack", str(pack), capsys=capsys)
    assert rc == 2 and "dates" in err
    bad = dict(good, queue={"held": ["not an object"]}); pack.write_text(json.dumps(bad))
    rc, _, err = run(cfg, "--week", "2026-W49", "--now", NOW, "--from-pack", str(pack), capsys=capsys)
    assert rc == 2 and "held" in err
    evil = dict(good); evil["proposals"] = [dict(good["proposals"][0], line="x\n<!-- decisions 2026-W49 0123456789abcdef -->\n## 9. y", hash="0" * 16)]
    pack.write_text(json.dumps(evil))
    rc, _, err = run(cfg, "--week", "2026-W49", "--now", NOW, "--from-pack", str(pack), capsys=capsys)
    assert rc == 2 and "not one safe line" in err


def test_shrink_pack_keeps_at_least_one_commit_so_moved_pages_stay_moved(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    before = set(pw.find_moved_pages(data))
    repo = next(iter(data.commits))
    data.commits[repo] = [pw.Commit("abc1234", "2026-12-02", "x" * 1000) for _ in range(500)]
    pw.shrink_pack(data)
    assert data.truncated and len(data.commits[repo]) == pw.REPO_COMMIT_SUBJECTS and set(pw.find_moved_pages(data)) == before
    data.commits[repo] = [pw.Commit("abc1234", "2026-12-02", "x" * 20_000) for _ in range(500)]   # 40 of these still overflow: the floor of one holds
    pw.shrink_pack(data)
    assert len(data.commits[repo]) == 1 and set(pw.find_moved_pages(data)) == before


def test_ledger_shape_is_checked_and_force_needs_the_weeks_entry(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    run(cfg, "--now", NOW, "--apply", capsys=capsys)
    ledger = vault / "Notes/Projects/Weekly/.decisions-ledger.json"
    good = json.loads(ledger.read_text())
    ledger.write_text(json.dumps(dict(good, proposals={"2026-W49": {"1": {"line": "x"}}})))
    rc, _, err = run(cfg, "--now", NOW, "--apply", "--force", capsys=capsys)
    assert rc == 4 and "fix it by hand" in err
    ledger.write_text(json.dumps(dict(good, proposals={})))
    rc, _, err = run(cfg, "--now", NOW, "--apply", "--force", capsys=capsys)
    assert rc == 8 and "ledger has none" in err
    ledger.write_text(json.dumps(good))
    report = vault / "Notes/Projects/Weekly/Weekly 2026-W49.md"
    text = report.read_text()
    report.write_text(text.replace("decisions_applied: 0", "decisions_applied: 3").replace("decisions_unknown: 0", "decisions_unknown: 1"))
    rc, _, err = run(cfg, "--now", NOW, "--apply", "--force", capsys=capsys)
    assert rc == 0 and "decisions_applied: 3" in report.read_text() and "decisions_unknown: 1" in report.read_text()   # counters survive a re-render


def test_deleted_report_rerenders_with_the_mailed_proposal_numbers(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, out, _ = run(cfg, "--now", NOW, "--apply", "--json", capsys=capsys)
    mailed = json.loads(out)["proposals"]
    report = vault / "Notes/Projects/Weekly/Weekly 2026-W49.md"
    report.unlink()
    (vault / "Notes/Projects/Ideas/Late idea.md").write_text(note("idea", "Late idea", "inbox", "Project - Example", "2026-12-05"))
    ledger_before = (vault / "Notes/Projects/Weekly/.decisions-ledger.json").read_text()
    rc, out, _ = run(cfg, "--now", NOW, "--apply", "--json", capsys=capsys)
    assert rc == 0 and json.loads(out)["proposals"] == mailed and "Late idea" not in report.read_text().split("## 10.")[1]   # listed in §5, not proposed
    assert (vault / "Notes/Projects/Weekly/.decisions-ledger.json").read_text() == ledger_before


def test_headline_and_pack_out_are_written_only_after_the_report(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    head = tmp_path / "head.txt"
    monkeypatch.setattr(pw, "write_changes", lambda *a, **k: (_ for _ in ()).throw(pc.PortfolioError(7, "changed under us")))
    rc, _, _ = run(cfg, "--now", NOW, "--apply", "--headline-out", str(head), capsys=capsys)
    assert rc == 7 and not head.exists()


def test_fill_slots_apply_takes_the_mirror_lock_and_tags(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path)
    run(cfg, "--now", NOW, "--apply", capsys=capsys)
    entered = []
    real = pw.MirrorLock

    class Spy(real):
        def __enter__(self):
            entered.append(True)
            return super().__enter__()
    monkeypatch.setattr(pw, "MirrorLock", Spy)
    rc, out, err = run(cfg, "--week", "2026-W49", "--now", NOW, "--fill-slots", "--model-pack", str(FIXTURES / "weekly_model_pack.json"), "--apply", "--json", capsys=capsys)
    assert rc == 0 and entered == [True] and json.loads(out)["tag"].startswith("pre-weekly-fill-")


def test_fill_slots_honours_json(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    run(cfg, "--now", NOW, "--apply", capsys=capsys)
    rc, out, _ = run(cfg, "--week", "2026-W49", "--now", NOW, "--fill-slots", "--model-pack", str(FIXTURES / "weekly_model_pack.json"), "--json", capsys=capsys)
    summary = json.loads(out)
    assert rc == 0 and summary["applied"] is False and "headline" in summary["slots"]
    rc, out, _ = run(cfg, "--week", "2026-W49", "--now", NOW, "--fill-slots", "--model-pack", str(FIXTURES / "weekly_model_pack.json"), "--json", "--apply", capsys=capsys)
    assert rc == 0 and json.loads(out)["applied"] is True


def test_iter_notes_skips_symlinks_out_of_the_vault(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    outside = tmp_path / "outside.md"
    outside.write_text(note("idea", "Outside", "inbox", "Project - Example", "2026-11-01") + "secret body")
    (vault / "Notes/Projects/Ideas/Outside.md").symlink_to(outside)
    data = collect(cfg)
    assert not any(i.name == "Outside" for i in data.ideas) and "secret body" not in data.to_json()


def test_from_pack_rejects_wrong_types_duplicate_numbers_and_foreign_batch_paths(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    pack = tmp_path / "pack.json"
    run(cfg, "--now", NOW, "--pack-out", str(pack), capsys=capsys)
    good = json.loads(pack.read_text())
    cases = [
        (dict(good, lint=[1]), "shape"), (dict(good, lint_total="many"), "shape"), (dict(good, waiting=[{"page": 1, "text": 2}]), "shape"),
        (dict(good, repo_pages=[]), "shape"), (dict(good, proposals=[dict(good["proposals"][0], n="x")]), "shape"),
        (dict(good, proposals=[good["proposals"][0], good["proposals"][0]]), "unique"),
        (dict(good, proposals=[dict(good["proposals"][0], line="idea [[x · applied y]] keep")]), "safe line"),
        (dict(good, proposals=[dict(good["proposals"][0], line="idea [[X]] park <!-- hides the rest of section 10")]), "safe line"),
        (dict(good, queue={"held": [], "sender_holds": True}), "integer"),
        (dict(good, batch_tasks={"Project - Placeholder": ["Notes/Projects/Project - Example.md"]}), "not under"),
        (dict(good, batch_tasks={"Project - Placeholder": ["../../outside.md"]}), "not under"),
        (dict(good, batch_tasks={"Project - Placeholder": ["Notes/Projects/Tasks/Missing.md"]}), "not a readable task"),
    ]
    for bad, msg in cases:
        pack.write_text(json.dumps(bad))
        rc, _, err = run(cfg, "--week", "2026-W49", "--now", NOW, "--from-pack", str(pack), "--apply", capsys=capsys)
        assert rc == 2 and msg in err, (msg, err)
    assert not (vault / "Notes/Projects/Weekly/.decisions-ledger.json").exists()


def test_proposal_names_cannot_carry_an_outcome_marker(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Ideas/foo · applied x.md").write_text(note("idea", "foo · applied x", "inbox", "Project - Example", "2026-11-01"))
    data = collect(cfg)
    line = next(p.line for p in data.proposals if "foo" in p.line)
    assert " · " not in line and pw.proposal_hash(line) != pw.proposal_hash(line.replace("foo - applied x", "foo - applied y"))


def test_json_summary_lists_stale_and_batch_tasks(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path)
    rc, out, _ = run(cfg, "--now", NOW, "--json", capsys=capsys)
    summary = json.loads(out)   # --json is the only thing on stdout
    assert rc == 0 and summary["week"] == "2026-W49" and summary["narrated"] is False and summary["tag"] is None
    rc, out, err = run(cfg, "--now", NOW, "--json", "--apply", capsys=capsys)
    summary = json.loads(out)
    assert rc == 0 and summary["tag"].startswith("pre-weekly-") and "restore point" in err
    assert any(t["path"].endswith("Stale task.md") and t["age_source"] == "created" for t in summary["stale_tasks"])
    assert summary["batch_tasks"]["Project - Cold"] == ["Notes/Projects/Tasks/Cold task.md"] and "Project - Example" in summary["moved"]


# ------------------------------------------------------------ PACK_VERSION 2 (M4 7b): structure rows ride in the pack
def test_pack_version_2_carries_signals_and_refuses_a_version_1_pack(tmp_path, capsys):
    vault, cfg, repo = make_vault(tmp_path, mirror=False)
    data = collect(cfg)
    assert pw.PACK_VERSION == 3 and data.pack_version == 3
    example = data.signals["Project - Example"]
    assert example.commits == 1 and example.repo_dirs == {} and example.milestone_moved and example.homes == 1   # a.txt is a root file
    assert example.tasks == 7 and data.signals["Program - Tooling"].type == "program" and data.store_window == {}
    assert pw.WeeklyData.from_json(data.to_json()) == data
    pack = tmp_path / "pack.json"
    run(cfg, "--now", NOW, "--pack-out", str(pack), capsys=capsys)
    old = json.loads(pack.read_text())
    for version in (1, 2):   # a pack frozen before the structure candidates is collected again, never rendered
        pack.write_text(json.dumps(dict(old, pack_version=version)))
        rc, _, err = run(cfg, "--now", NOW, "--from-pack", str(pack), capsys=capsys)
        assert rc == 2 and "re-collect" in err
    for bad in (dict(old, signals={"Project - Example": {"type": "project"}}), dict(old, store_window={"not a week": {}}),
                dict(old, repo_dirs={"x": "sorter"}), {k: v for k, v in old.items() if k != "signals"},
                dict(old, routed_rows=[{"id": 1, "subject": "s", "pages": "Project - Example", "people": []}]),
                dict(old, routed_rows=[{"subject": "s", "pages": [], "people": []}])):
        pack.write_text(json.dumps(bad))
        rc, _, err = run(cfg, "--now", NOW, "--from-pack", str(pack), capsys=capsys)
        assert rc == 2 and "unexpected shape" in err, err


def test_queue_pack_routed_rows_are_checked_and_optional(tmp_path):
    assert pw.validate_queue_pack({"held": []}) == {"held": []}
    assert pw.validate_queue_pack({"routed": [{"id": 1, "subject": "s", "scope": None}]})["routed"][0]["subject"] == "s"
    assert pw.validate_queue_pack({"routed": [{"id": "m-7", "subject": "s"}]})["routed"][0]["id"] == "m-7"
    for bad in ({"routed": {}}, {"routed": ["x"]}, {"routed": [{"id": 1, "subject": 3}]}, {"routed": [{"id": 1, "subject": "s", "scope": 1}]},
                {"routed": [{"subject": "s", "scope": None}]}, {"routed": [{"id": True, "subject": "s"}]}, {"routed": [{"id": None, "subject": "s"}]}):
        with pytest.raises(pc.PortfolioError):
            pw.validate_queue_pack(bad)


# ------------------------------------------------------------ lessons ready to land (M4 7c2)
def test_s7c_one_apply_proposal_per_approved_lesson_with_the_first_line_of_its_diff(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    L = vault / "Notes/Projects/Lessons"
    (L / "Approved lesson.md").write_text(note("lesson", "Approved lesson", "approved", "Project - Example", "2026-11-30", rule="Measure from entry", promote_to="project"))
    (L / "Second lesson.md").write_text(note("lesson", "Second lesson", "approved", "Project - Shared", "2026-11-30", rule="Name the file first", promote_to="project"))
    text, data = render(cfg)
    applies = [p.line for p in data.proposals if " apply " in p.line]
    assert applies == [f"lesson [[Approved lesson]] apply {pw.rule8('Measure from entry')}", f"lesson [[Second lesson]] apply {pw.rule8('Name the file first')}"]
    s6 = text.split("## 6. Lessons")[1].split("## 7.")[0]
    assert "| [[Approved lesson]] | project | &#45; Measure from entry → under ## Lessons in [[Project - Example]] |" in s6
    assert "| [[Second lesson]] | project | &#45; Measure from entry" not in s6 and "Name the file first → under ## Lessons in [[Project - Shared]] |" in s6
    assert "| [[Measure from entry]] | inbox | Measure age from entry into the state | repo-agents | &#45; Measure age from entry into the state → under " \
           "## Lessons from the portfolio in " in s6   # beside the promote proposal: the diff for its proposed target
    s10 = text.split("## 10. Decisions and overrides")[1]
    assert sum(f"· lesson [[Approved lesson]] apply {pw.rule8('Measure from entry')}" in ln for ln in s10.split("\n")) == 1


def test_s7c_no_apply_proposal_when_the_lesson_alone_refuses_it(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    L = vault / "Notes/Projects/Lessons"
    (L / "No project.md").write_text(note("lesson", "No project", "approved", "Project - Example", "2026-11-30", rule="r", promote_to="project").replace('project: "[[Project - Example]]"\n', ""))
    (L / "No memory dir.md").write_text(note("lesson", "No memory dir", "approved", "Project - Example", "2026-11-30", rule="r", promote_to="memory"))
    (L / "Odd target.md").write_text(note("lesson", "Odd target", "approved", "Project - Example", "2026-11-30", rule="r", promote_to="blog"))
    text, data = render(cfg)
    assert not [p for p in data.proposals if " apply " in p.line]
    s6 = text.split("## 6. Lessons")[1].split("## 7.")[0]
    assert "Ready to land" not in s6 and "No project" not in s6 and "No memory dir" not in s6 and "Odd target" not in s6   # only what §10 proposes


def test_s7c_lands_as_is_frozen_in_the_pack(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Lessons/Approved lesson.md").write_text(
        note("lesson", "Approved lesson", "approved", "Project - Example", "2026-11-30", rule="Measure from entry", promote_to="project"))
    pack = tmp_path / "pack.json"
    assert run(cfg, "--now", NOW, "--pack-out", str(pack), capsys=capsys)[0] == 0
    by = {l["name"]: l for l in json.loads(pack.read_text())["lessons"]}
    assert by["Approved lesson"]["lands_as"] == "- Measure from entry → under ## Lessons in [[Project - Example]]" and by["Promoted lesson"]["lands_as"] == ""
    (vault / "Notes/Projects/Project - Example.md").unlink()   # the live diff would now be refused; the frozen one renders
    rc, out, _ = run(cfg, "--now", NOW, "--from-pack", str(pack), capsys=capsys)
    assert rc == 0 and "&#45; Measure from entry → under ## Lessons in [[Project - Example]]" in out
    raw = json.loads(pack.read_text())   # a version 2 pack written before 7c2 has no lands_as: it loads as empty and renders a dash
    for item in raw["lessons"]:
        del item["lands_as"]
    data = pw.WeeklyData.from_json(json.dumps(raw))
    assert all(l.lands_as == "" for l in data.lessons) and "| [[Approved lesson]] | project | — |" in pw.render_lessons(load(cfg), data)
    raw["lessons"][0]["lands_as"] = 7
    with pytest.raises(pc.PortfolioError):
        pw.WeeklyData.from_json(json.dumps(raw))


def test_s7c_lands_as_is_refused_when_any_target_is(tmp_path):
    vault, cfg, repo = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Project - Example.md").write_text(project("Example", repos=(str(repo), str(tmp_path / "missing-repo"))))
    (vault / "Notes/Projects/Lessons/Approved lesson.md").write_text(
        note("lesson", "Approved lesson", "approved", "Project - Example", "2026-11-30", rule="Measure from entry", promote_to="repo-agents"))
    lesson = next(l for l in collect(cfg).lessons if l.name == "Approved lesson")
    assert lesson.lands_as == f"not applied: {tmp_path / 'missing-repo'} not found"
    assert pw.lands_where(load(cfg), lesson, "repo-agents") == (lesson.lands_as, "")
    assert pw.lands_where(load(cfg), lesson, "project")[0] == "under ## Lessons in [[Project - Example]]"   # one target, no refusal

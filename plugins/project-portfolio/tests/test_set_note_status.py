"""Phase 6c, plan §5.3 and §7 row I: ``set-note-status`` (24) and ``set-status --revive-when`` with its lint WARN (7)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import portfolio as pf  # noqa: E402
import portfolio_core as pc  # noqa: E402
import portfolio_report as pr  # noqa: E402
import portfolio_transitions as pt  # noqa: E402
from test_weekly import TODAY, make_vault, note, project  # noqa: E402


def run(cfg: Path, *args: str, capsys) -> tuple[int, str, str]:
    rc = pf.main(["--config", str(cfg), "--today", TODAY, *args])
    out = capsys.readouterr()
    return rc, out.out, out.err


def read(vault: Path, rel: str) -> str:
    return (vault / rel).read_text()


def daily(vault: Path) -> str:
    return (vault / "Daily Notes" / f"{TODAY}.md").read_text()


# ------------------------------------------------------------- set-note-status (24)
def test_dry_run_prints_the_diff_and_writes_nothing(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    before = read(vault, "Notes/Projects/Tasks/Fresh task.md")
    rc, out, err = run(cfg, "set-note-status", "Fresh task", "done", "--reason", "shipped", capsys=capsys)
    assert rc == 0 and "-status: todo" in out and "+status: done" in out and "dry-run" in err
    assert read(vault, "Notes/Projects/Tasks/Fresh task.md") == before and "[[Fresh task]]" not in daily(vault)


def test_apply_rewrites_status_adds_history_table_before_notes_and_daily_line(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Tasks/Fresh task.md").write_text(note("task", "Fresh task", "todo", "Project - Example", "2026-11-20") + "\n## Notes\n\nfree text\n")
    rc, _, _ = run(cfg, "set-note-status", "Fresh task", "done", "--reason", "shipped", "--apply", capsys=capsys)
    text = read(vault, "Notes/Projects/Tasks/Fresh task.md")
    assert rc == 0 and "\nstatus: done\n" in text
    assert text.index("## Status history") < text.index("## Notes") and f"| {TODAY} | status: todo | status: done | shipped | user |" in text
    assert "- project-portfolio | [[Fresh task]] | status: todo → done | shipped | user" in daily(vault)


def test_history_table_goes_at_the_end_when_the_note_has_no_notes_heading(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, _ = run(cfg, "set-note-status", "Fresh task", "done", "--reason", "r", "--apply", capsys=capsys)
    text = read(vault, "Notes/Projects/Tasks/Fresh task.md")
    assert rc == 0 and text.rstrip().endswith("| user |") and text.count("## Status history") == 1 and text.endswith("\n")


@pytest.mark.parametrize("kind,name,bad", [("task", "Fresh task", "exploring"), ("idea", "New idea", "todo"), ("lesson", "Measure from entry", "parked")])
def test_status_is_validated_per_type(tmp_path, capsys, kind, name, bad):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, err = run(cfg, "set-note-status", name, bad, "--reason", "r", capsys=capsys)
    assert rc == 2 and f"{kind} status {bad!r} not in" in err


def test_every_vocabulary_word_is_accepted(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    c = pc.load_config(cfg)
    for status in c.task_statuses:
        if status != "todo":
            assert run(cfg, "set-note-status", "Fresh task", status, "--reason", "r", capsys=capsys)[0] == 0
    for status in c.idea_statuses:
        if status != "inbox":
            assert run(cfg, "set-note-status", "New idea", status, "--reason", "r", capsys=capsys)[0] == 0
    for status in c.lesson_statuses:
        if status != "inbox":
            assert run(cfg, "set-note-status", "Measure from entry", status, "--reason", "r", capsys=capsys)[0] == 0


def test_same_status_is_exit_3_and_writes_nothing(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, err = run(cfg, "set-note-status", "Fresh task", "todo", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 3 and "already" in err and "[[Fresh task]]" not in daily(vault)


def test_move_without_status_changes_project_only(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, _ = run(cfg, "set-note-status", "Fresh task", "--project", "[[Project - Shared]]", "--reason", "regrouped", "--apply", capsys=capsys)
    text = read(vault, "Notes/Projects/Tasks/Fresh task.md")
    assert rc == 0 and 'project: "[[Project - Shared]]"' in text and "\nstatus: todo\n" in text
    assert f"| {TODAY} | project: Project - Example | project: Project - Shared | regrouped | user |" in text
    assert "| [[Fresh task]] | project: Project - Example → Project - Shared | regrouped | user" in daily(vault)


def test_move_to_the_same_project_is_exit_3(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, err = run(cfg, "set-note-status", "Fresh task", "--project", "[[Project - Example]]", "--reason", "r", capsys=capsys)
    assert rc == 3 and "already under" in err


def test_move_to_a_program_is_allowed_and_to_a_task_is_refused(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    assert run(cfg, "set-note-status", "Fresh task", "--project", "Program - Tooling", "--reason", "r", capsys=capsys)[0] == 0
    rc, _, err = run(cfg, "set-note-status", "Fresh task", "--project", "Stale task", "--reason", "r", capsys=capsys)
    assert rc == 2


def test_move_and_status_together_write_two_rows_and_one_daily_line(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, _ = run(cfg, "set-note-status", "Fresh task", "done", "--project", "[[Project - Shared]]", "--reason", "r", "--apply", capsys=capsys)
    text = read(vault, "Notes/Projects/Tasks/Fresh task.md")
    assert rc == 0 and "| project: Project - Example | project: Project - Shared |" in text and "| status: todo | status: done |" in text
    assert daily(vault).count("[[Fresh task]]") == 1 and "project: Project - Example → Project - Shared; status: todo → done" in daily(vault)


def test_no_status_project_or_keep_is_refused(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, err = run(cfg, "set-note-status", "Fresh task", "--reason", "r", capsys=capsys)
    assert rc == 2 and "give a status" in err


def test_keep_writes_a_kept_row_once_a_day(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, _ = run(cfg, "set-note-status", "Fresh task", "--keep", "--reason", "still relevant", "--apply", capsys=capsys)
    text = read(vault, "Notes/Projects/Tasks/Fresh task.md")
    assert rc == 0 and f"| {TODAY} | kept: todo | kept: todo | still relevant | user |" in text and "\nstatus: todo\n" in text
    assert "| [[Fresh task]] | kept: todo | still relevant | user" in daily(vault)
    rc, _, err = run(cfg, "set-note-status", "Fresh task", "--keep", "--reason", "again", "--apply", capsys=capsys)
    assert rc == 3 and "already kept today" in err and text == read(vault, "Notes/Projects/Tasks/Fresh task.md")


def test_keep_takes_no_status_or_flag(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, err = run(cfg, "set-note-status", "Fresh task", "done", "--keep", "--reason", "r", capsys=capsys)
    assert rc == 2 and "kept row only" in err


def test_idea_park_writes_revive_when(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, _ = run(cfg, "set-note-status", "New idea", "parked", "--revive-when", "2027-02-01", "--reason", "quiet", "--apply", capsys=capsys)
    text = read(vault, "Notes/Projects/Ideas/New idea.md")
    assert rc == 0 and "\nstatus: parked\n" in text and 'revive_when: "2027-02-01"' in text
    assert "status: inbox → parked; revive_when: 2027-02-01" in daily(vault)


def test_lesson_promote_to_is_validated_and_written(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, err = run(cfg, "set-note-status", "Measure from entry", "approved", "--promote-to", "blog", "--reason", "r", capsys=capsys)
    assert rc == 2 and "promote_to 'blog' not in" in err
    rc, _, _ = run(cfg, "set-note-status", "Measure from entry", "approved", "--promote-to", "memory", "--reason", "r", "--apply", capsys=capsys)
    text = read(vault, "Notes/Projects/Lessons/Measure from entry.md")
    assert rc == 0 and "\npromote_to: memory\n" in text and "\nstatus: approved\n" in text


def test_promote_to_on_a_task_and_promoted_to_on_a_task_are_refused(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, err = run(cfg, "set-note-status", "Fresh task", "done", "--promote-to", "memory", "--reason", "r", capsys=capsys)
    assert rc == 2 and "lesson field" in err
    rc, _, err = run(cfg, "set-note-status", "Fresh task", "done", "--promoted-to", "x", "--reason", "r", capsys=capsys)
    assert rc == 2 and "idea or lesson field" in err


def test_idea_promote_writes_promoted_to_and_project(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, _ = run(cfg, "set-note-status", "New idea", "promoted", "--project", "[[Project - Example]]", "--promoted-to", "[[Project - Example]]",
                   "--reason", "r", "--apply", capsys=capsys)
    text = read(vault, "Notes/Projects/Ideas/New idea.md")
    assert rc == 0 and 'promoted_to: "[[Project - Example]]"' in text and 'project: "[[Project - Example]]"' in text and "\nstatus: promoted\n" in text


def test_flag_alone_with_same_status_still_writes(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, _ = run(cfg, "set-note-status", "New idea", "inbox", "--revive-when", "2027-01-01", "--reason", "r", "--apply", capsys=capsys)
    text = read(vault, "Notes/Projects/Ideas/New idea.md")
    assert rc == 0 and 'revive_when: "2027-01-01"' in text and "| status:" not in text   # no status row for an unchanged status


def test_project_page_is_refused_as_a_note(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, err = run(cfg, "set-note-status", "Project - Example", "done", "--reason", "r", capsys=capsys)
    assert rc == 2 and "no idea or task or lesson note named" in err


def test_alias_resolves_and_ambiguity_is_refused(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Tasks/Aliased.md").write_text(note("task", "Aliased", "todo", "Project - Example", "2026-11-20", aliases="").replace("aliases:\n", "aliases:\n  - Nick\n"))
    assert run(cfg, "set-note-status", "Nick", "done", "--reason", "r", capsys=capsys)[0] == 0
    (vault / "Notes/Projects/Ideas/Aliased too.md").write_text(note("idea", "Aliased too", "inbox", "Project - Example", "2026-11-20", aliases="").replace("aliases:\n", "aliases:\n  - Nick\n"))
    rc, _, err = run(cfg, "set-note-status", "Nick", "done", "--reason", "r", capsys=capsys)
    assert rc == 2 and "ambiguous" in err


def test_by_vocabulary_and_control_characters_are_refused(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, err = run(cfg, "set-note-status", "Fresh task", "done", "--reason", "r", "--by", "bot", capsys=capsys)
    assert rc == 2 and "not in vocab.bys" in err
    rc, _, err = run(cfg, "set-note-status", "Fresh task", "done", "--reason", "r\x07", capsys=capsys)
    assert rc == 2


def test_transition_note_composes_on_a_working_set(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    c = pc.load_config(cfg)
    ws = pt.WorkingSet(c, TODAY)
    pt.transition_note(c, "Fresh task", "done", "a", "user", TODAY, ws)
    plan = pt.transition_note(c, "Stale task", "dropped", "b", "user", TODAY, ws)
    assert len(plan.changes) == 3 and len(plan.daily_lines) == 2   # two notes and the daily note


def test_failed_transition_note_leaves_the_working_set_unchanged(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    c = pc.load_config(cfg)
    ws = pt.WorkingSet(c, TODAY)
    with pytest.raises(pc.PortfolioError):
        pt.transition_note(c, "Fresh task", "nonsense", "r", "user", TODAY, ws)
    assert not ws.texts and not ws.daily_lines


def test_crlf_note_keeps_its_line_endings(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    p = vault / "Notes/Projects/Tasks/Fresh task.md"
    p.write_text(p.read_text().replace("\n", "\r\n"))
    rc, _, _ = run(cfg, "set-note-status", "Fresh task", "done", "--reason", "r", "--apply", capsys=capsys)
    text = p.read_bytes().decode()
    assert rc == 0 and "\n" not in text.replace("\r\n", "") and "status: done\r\n" in text


# ------------------------------------------------------ set-status --revive-when (7)
def test_paused_and_icebox_need_revive_when(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    for status in ("paused", "icebox"):
        rc, _, err = run(cfg, "set-status", "Example", status, "--reason", "r", capsys=capsys)
        assert rc == 2 and "needs --revive-when" in err


def test_revive_when_is_written_as_a_date_or_a_condition(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, _ = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and 'revive_when: "2027-01-15"' in read(vault, "Notes/Projects/Project - Example.md")
    rc, _, _ = run(cfg, "set-status", "Example", "icebox", "--revive-when", "the review is done: for real", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and 'revive_when: "the review is done: for real"' in read(vault, "Notes/Projects/Project - Example.md")


def test_active_clears_revive_when(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    rc, _, _ = run(cfg, "set-status", "Example", "active", "--reason", "back", "--apply", capsys=capsys)
    assert rc == 0 and 'revive_when: ""' in read(vault, "Notes/Projects/Project - Example.md")


def test_revive_when_on_an_active_status_is_refused(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, err = run(cfg, "set-status", "Waiting", "active", "--revive-when", "note to self", "--reason", "r", capsys=capsys)
    assert rc == 2 and "goes with paused or icebox" in err


def test_paused_again_with_a_new_revive_when_updates_the_date(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 3
    rc, _, _ = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-02-01", "--reason", "slipped", "--apply", capsys=capsys)
    page = read(vault, "Notes/Projects/Project - Example.md")
    assert rc == 0 and 'revive_when: "2027-02-01"' in page and f"| {TODAY} | revive_when: 2027-01-15 | revive_when: 2027-02-01 | slipped | user |" in page
    assert "| [[Project - Example]] | revive_when: 2027-01-15 → 2027-02-01 | slipped | user" in daily(vault)


def test_lint_warns_on_paused_or_icebox_without_revive_when(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Project - Waiting.md").write_text(project("Waiting", status="paused", revive_when=""))
    found = pr.lint_vault(pc.load_config(cfg), None)
    hits = [f for f in found if f.check == "revive_when"]
    assert len(hits) == 1 and hits[0].page == "Project - Waiting" and hits[0].level == "WARN" and "without revive_when" in hits[0].message


def test_lint_is_silent_when_revive_when_is_set(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    found = pr.lint_vault(pc.load_config(cfg), None)
    assert not [f for f in found if f.check == "revive_when"]   # the fixture's paused and icebox pages all carry one


def test_transition_revive_when_kwarg_matches_the_cli(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    c = pc.load_config(cfg)
    with pytest.raises(pc.PortfolioError) as e:
        pt.transition(c, "set-status", "Example", "paused", "r", "user", TODAY)
    assert e.value.code == 2
    plan = pt.transition(c, "set-status", "Example", "paused", "r", "user", TODAY, revive_when="2027-01-15")
    assert any('revive_when: "2027-01-15"' in c_.after for c_ in plan.changes)
    assert json.dumps([c_.path.name for c_ in plan.changes])   # a plan is serialisable by name


# ------------------------------------------------------ review iteration 1 additions
@pytest.mark.parametrize("body,message", [
    ("# no frontmatter\n", "cannot be read"),
    ("---\ntype: task\nstatus: todo\nstatus: done\nproject: \"[[Project - Example]]\"\n---\n", "status"),
    ("---\ntype: task\nstatus:\n  - todo\nproject: \"[[Project - Example]]\"\n---\n", "status"),
])
def test_malformed_notes_are_refused(tmp_path, capsys, body, message):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Tasks/Odd.md").write_text(body)
    rc, _, err = run(cfg, "set-note-status", "Odd", "done", "--reason", "r", capsys=capsys)
    assert rc == 2 and message in err.lower()


def test_empty_status_writes_a_row_from_nothing(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Tasks/Blank.md").write_text("---\ntype: task\nstatus:\nproject: \"[[Project - Example]]\"\n---\n")
    rc, _, _ = run(cfg, "set-note-status", "Blank", "done", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and f"| {TODAY} | status: — | status: done | r | user |" in read(vault, "Notes/Projects/Tasks/Blank.md")


@pytest.mark.parametrize("value,warns", [('""', True), ("~", True), ("null", True), ('"  "', True), ('"2027-01-15"', False), ("2027-01-15", False), ("when the quarter ends", False)])
def test_lint_revive_when_values(tmp_path, value, warns):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    text = project("Waiting", status="paused", revive_when="2027-01-01")
    text = "\n".join(f"revive_when: {value}" if ln.startswith("revive_when:") else ln for ln in text.split("\n"))
    (vault / "Notes/Projects/Project - Waiting.md").write_text(text)
    hits = [f for f in pr.lint_vault(pc.load_config(cfg), None) if f.check == "revive_when" and f.page == "Project - Waiting"]
    assert bool(hits) == warns


def test_plan_next_step_refusals_and_placement(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    c = pc.load_config(cfg)
    with pytest.raises(pc.PortfolioError) as e:
        pt.plan_next_step(c, "Program - Tooling", "x", "user", TODAY)
    assert e.value.code == 2 and "program page" in str(e.value)
    p = vault / "Notes/Projects/Project - Example.md"
    page = p.read_text()
    p.write_text(page.replace("**Next steps:**", "**Steps:**"))
    with pytest.raises(pc.PortfolioError) as e:
        pt.plan_next_step(c, "Example", "x", "user", TODAY)
    assert e.value.code == 2 and "Next steps" in str(e.value)
    p.write_text(page.replace(pc.CURRENT_STATE_HEADING, "## Elsewhere"))
    with pytest.raises(pc.PortfolioError) as e:
        pt.plan_next_step(c, "Example", "x", "user", TODAY)
    assert e.value.code == 2 and "Current State" in str(e.value)
    p.write_text(page)
    ws = pt.WorkingSet(c, TODAY)
    pt.plan_next_step(c, "Example", "Third step", "user", TODAY, ws)
    with pytest.raises(pc.PortfolioError) as e:
        pt.plan_next_step(c, "Example", "Third step", "user", TODAY, ws)   # already listed in the set
    assert e.value.code == 3
    numbered = page.replace("- [ ] Second step", "1. numbered one\n   continued on the next line\n2. numbered two")
    p.write_text(numbered)
    plan = pt.plan_next_step(c, "Example", "after the list", "user", TODAY)
    after = next(ch.after for ch in plan.changes if ch.path == p)
    assert after.index("2. numbered two") < after.index(f"- [ ] {TODAY} (weekly): after the list")   # appended after the numbered list and its continuation
    assert "continued on the next line\n2. numbered two" in after


def test_plan_next_step_refuses_an_archived_project_and_bumps_last_updated_below_the_list(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    c = pc.load_config(cfg)
    (vault / "Notes/Projects/Project - Gone.md").write_text(project("Gone", status="archived"))
    with pytest.raises(pc.PortfolioError) as e:
        pt.plan_next_step(c, "Gone", "x", "user", TODAY)
    assert e.value.code == 2 and "archived" in str(e.value)
    p = vault / "Notes/Projects/Project - Example.md"
    page = p.read_text()
    moved = page.replace("**Last updated:** 2026-11-30\n", "").replace("- [ ] Second step\n", "- [ ] Second step\n\n**Last updated:** 2026-11-30\n")
    assert moved != page
    p.write_text(moved)
    plan = pt.plan_next_step(c, "Example", "after", "user", TODAY)
    after = next(ch.after for ch in plan.changes if ch.path == p)
    assert f"**Last updated:** {TODAY}" in after and "(weekly): after" in after

"""Tests for the project-portfolio scripts (portfolio.py, portfolio_core.py, portfolio_report.py): every smoke-table row plus one test per helper.

Each test builds a throwaway vault under tmp_path; nothing touches a real vault or git dir.
"""
from __future__ import annotations

import datetime as dt
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import portfolio as pf  # noqa: E402
import portfolio_core as pc  # noqa: E402
import portfolio_report as pr  # noqa: E402
import portfolio_transitions as pt  # noqa: E402

TODAY = "2026-12-01"

PAGE = """---
tags:
  - projects
type: project
status: active
area: personal
program: "[[Program - Tooling]]"
created: 2026-11-30
aliases:
  - Example
repos: []
---

# Example

## Overview

Body text that mentions status: active in prose and must not change.

## Watching For

- something
"""

PROGRAM = """---
type: program
area: personal
---

# Program - Tooling

Leaves live below.
"""

DAILY = """---
tags:
  - daily
---
## Notes

![Daily.base](Daily.base)

- [[Some note]] | a line the user wrote

## Predictions for Today

## Tomorrow
"""


def make_vault(tmp_path: Path, *, git: bool = False) -> tuple[Path, Path]:
    vault = tmp_path / "vault"
    (vault / "Notes/Projects/Archived").mkdir(parents=True)
    (vault / "Daily Notes").mkdir()
    (vault / "Notes/Projects/Project - Example.md").write_text(PAGE)
    (vault / "Notes/Projects/Program - Tooling.md").write_text(PROGRAM)
    (vault / "Notes/Projects/Program - Platform.md").write_text(PROGRAM.replace("Tooling", "Platform"))
    (vault / "Daily Notes" / f"{TODAY}.md").write_text(DAILY)
    git_dir = ""
    if git:
        gd = tmp_path / "mirror.git"
        env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(gd)], check=True, env=env)
        subprocess.run(["git", "--git-dir", str(gd), "config", "core.bare", "false"], check=True, env=env)
        subprocess.run(["git", "--git-dir", str(gd), "config", "core.worktree", str(vault)], check=True, env=env)
        subprocess.run(["git", "--git-dir", str(gd), "--work-tree", str(vault), "add", "-A"], check=True, env=env)
        subprocess.run(["git", "--git-dir", str(gd), "--work-tree", str(vault), "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-q", "-m", "seed"], check=True, env=env)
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
    return vault, cfg


def run(cfg: Path, *args: str, capsys) -> tuple[int, str, str]:
    rc = pf.main(["--config", str(cfg), "--today", TODAY, *args])
    out = capsys.readouterr()
    return rc, out.out, out.err


def page_text(vault: Path, name: str = "Project - Example.md") -> str:
    return (vault / "Notes/Projects" / name).read_text()


def daily_text(vault: Path) -> str:
    return (vault / "Daily Notes" / f"{TODAY}.md").read_text()


# ------------------------------------------------------------- smoke table ----
def test_01_dry_run_prints_diff_and_writes_nothing(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc, out, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 0
    assert "-status: active" in out and "+status: paused" in out
    assert f"+status_since: {TODAY}" in out
    assert "| status: active | status: paused | r | user |" in out
    assert "dry-run" in err
    assert page_text(vault) == PAGE
    assert daily_text(vault) == DAILY


def test_02_apply_writes_page_daily_line_and_tag(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    rc, out, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "pausing for M2", "--apply", capsys=capsys)
    assert rc == 0, err
    text = page_text(vault)
    assert "\nstatus: paused\n" in text and f"\nstatus_since: {TODAY}\n" in text
    assert "## Status history" in text
    assert f"| {TODAY} | status: active | status: paused | pausing for M2 | user |" in text
    # body untouched, including the prose "status: active"; the new table is appended after it
    assert text.split("## Overview", 1)[1].split("\n## Status history", 1)[0] == PAGE.split("## Overview", 1)[1]
    d = daily_text(vault)
    assert "- project-portfolio | [[Project - Example]] | status: active → paused | pausing for M2 | user" in d
    assert d.index("project-portfolio") < d.index("## Predictions for Today")
    assert d.index("- [[Some note]]") < d.index("- project-portfolio")
    tags = subprocess.run(["git", "--git-dir", str(tmp_path / "mirror.git"), "tag"], capture_output=True, text=True).stdout
    assert tags.startswith("pre-set-status-")
    assert "restore point: tag pre-set-status-" in err


def test_03_bad_status_rejected(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc, _, err = run(cfg, "set-status", "Example", "bogus", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 2 and "not in vocab.statuses" in err
    assert page_text(vault) == PAGE


def test_04_program_pages_carry_no_status(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc, _, err = run(cfg, "set-status", "Program - Tooling", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 2 and "program pages carry no status" in err


def test_05_no_change_is_exit_3(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    write_leaf(vault, "Example", LEAF_OK)   # key and newest history row agree
    rc, out, err = run(cfg, "set-status", "Example", "active", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 3 and "already" in err and out == ""
    assert page_text(vault) == LEAF_OK


def test_05b_unchanged_value_with_no_row_records_the_row(tmp_path, capsys):
    """Migration and hand-edit repair: the key is right but the history does not say so."""
    vault, cfg = make_vault(tmp_path)
    rc, _, err = run(cfg, "set-status", "Example", "active", "--reason", "migrate", "--apply", capsys=capsys)
    assert rc == 0, err
    text = page_text(vault)
    assert "status: active\n" in text and "status_since: " in text
    assert "| status: — | status: active | migrate (recorded; value unchanged) | user |" in text
    rc, _, err = run(cfg, "set-status", "Example", "active", "--reason", "again", "--apply", capsys=capsys)
    assert rc == 3   # now the row agrees
    # disagreeing row: key says active, newest row says paused
    disagree = LEAF_OK.replace("| status: — | status: active |", "| status: active | status: paused |")
    write_leaf(vault, "Example", disagree)
    rc, _, err = run(cfg, "set-status", "Example", "active", "--reason", "repair", "--apply", capsys=capsys)
    assert rc == 0 and "| status: paused | status: active | repair (recorded; value unchanged) |" in page_text(vault)
    assert page_text(vault).count("status_since:") == 1


def test_06_set_milestone_inserts_key_and_row(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc, out, _ = run(cfg, "set-milestone", "Example", "M2 capture", "--reason", "M1 shipped", "--apply", capsys=capsys)
    assert rc == 0
    text = page_text(vault)
    assert '\nmilestone: "M2 capture"\n' in text
    assert "status_since" not in text  # set-milestone does not touch status
    assert f"| {TODAY} | milestone: — | milestone: M2 capture | M1 shipped | user |" in text


def test_07_set_program_writes_wikilink(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc, _, _ = run(cfg, "set-program", "Example", "Program - Platform", "--reason", "moved", "--by", "weekly", "--apply", capsys=capsys)
    assert rc == 0
    text = page_text(vault)
    assert 'program: "[[Program - Platform]]"' in text
    assert f"| {TODAY} | program: Program - Tooling | program: Program - Platform | moved | weekly |" in text


def test_08_set_program_missing_target(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc, _, err = run(cfg, "set-program", "Example", "Program - Missing", "--reason", "r", capsys=capsys)
    assert rc == 2 and "no page named" in err
    rc, _, err = run(cfg, "set-program", "Example", "[[Project - Example]]", "--reason", "r", capsys=capsys)
    assert rc == 2 and "not a program page" in err


def test_09_archive_moves_page(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc, out, _ = run(cfg, "archive", "Example", "--reason", "done with it", "--apply", capsys=capsys)
    assert rc == 0
    assert not (vault / "Notes/Projects/Project - Example.md").exists()
    moved = (vault / "Notes/Projects/Archived/Project - Example.md").read_text()
    assert "\nstatus: archived\n" in moved
    assert "| status: active | status: archived | done with it |" in moved
    assert "Archived/Project - Example.md" in out  # the diff names the new path


def test_10_history_table_created_at_the_end_when_no_notes_heading(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    run(cfg, "set-status", "Example", "icebox", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    text = page_text(vault)
    hist = text.index("## Status history")
    assert text.index("## Overview") < hist and "\n## " not in text[hist + 3:]
    assert "| Date | From | To | Reason | By |\n|---|---|---|---|---|\n| 2026-12-01 |" in text


def test_10b_second_row_goes_on_top(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "one", "--apply", capsys=capsys)
    run(cfg, "set-status", "Example", "active", "--reason", "two", "--apply", capsys=capsys)
    text = page_text(vault)
    assert text.index("| two |") < text.index("| one |")
    page = pc.Page.read(vault / "Notes/Projects/Project - Example.md")
    assert pc.newest_history_row(page, "## Status history")["reason"] == "two"


def test_11_daily_note_without_notes_block(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Daily Notes" / f"{TODAY}.md").write_text("# free form\n\n- a line\n")
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 4 and "no '## Notes' block" in err
    assert page_text(vault) == PAGE


def test_11b_daily_note_missing(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Daily Notes" / f"{TODAY}.md").unlink()
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 4 and "daily note missing" in err


def test_12_mirror_lock_held_by_live_pid(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    lock = tmp_path / "mirror.git" / "writer.lock"
    lock.mkdir()
    (lock / "owner").write_text(f"{os.getpid()}\n")
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 5 and "mirror locked by pid" in err
    assert page_text(vault) == PAGE and daily_text(vault) == DAILY
    assert lock.is_dir()  # never removes a live holder's lock


def test_12b_stale_lock_with_dead_owner_is_removed_and_run_proceeds(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    lock = tmp_path / "mirror.git" / "writer.lock"
    lock.mkdir()
    (lock / "owner").write_text("999999\n")
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and "status: paused" in page_text(vault)
    assert not lock.exists()  # released after the run


def test_12c_fresh_ownerless_lock_means_being_taken(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    lock = tmp_path / "mirror.git" / "writer.lock"
    lock.mkdir()
    before = page_text(vault).encode()
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 5 and "being taken" in err
    assert (vault / "Notes/Projects/Project - Example.md").read_bytes() == before and lock.is_dir()


def test_12d_stale_lock_that_cannot_be_removed(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    lock = tmp_path / "mirror.git" / "writer.lock"
    lock.mkdir()
    (lock / "owner").write_text("999999\n")
    (lock / "junk").mkdir()   # a directory inside the lock cannot be unlinked
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 5 and "remove it by hand" in err


def test_13_apply_without_git_dir_warns_and_writes(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and "no mirror tag" in err
    assert "status: paused" in page_text(vault)


def test_14_missing_config_key(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    cfg.write_text(cfg.read_text().replace('history_heading = "## Status history"\n', ""))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 2 and "vocab.history_heading" in err
    rc, _, err = run(tmp_path / "nope.toml", "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 2 and "config not found" in err


def test_15_crlf_frontmatter_and_body_status_untouched(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    crlf = PAGE.replace("\n", "\r\n", 12)  # frontmatter and title in CRLF, body in LF
    with open(vault / "Notes/Projects/Project - Example.md", "w", newline="") as fh:
        fh.write(crlf)
    rc, _, _ = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0
    with open(vault / "Notes/Projects/Project - Example.md", newline="") as fh:
        text = fh.read()
    assert "status: paused\r\n" in text
    assert "mentions status: active in prose" in text  # body prose not rewritten
    assert text.count("status: paused") == 2  # frontmatter key + history row


# --------------------------------------------------------------- helpers ----
def test_page_read_rejects_missing_frontmatter(tmp_path):
    p = tmp_path / "x.md"
    p.write_text("# no frontmatter\n")
    with pytest.raises(pc.PortfolioError) as e:
        pc.Page.read(p)
    assert e.value.code == 2
    p.write_text("---\nstatus: a\n")
    with pytest.raises(pc.PortfolioError):
        pc.Page.read(p)


def test_page_get_and_set(tmp_path):
    p = tmp_path / "x.md"
    p.write_text('---\ntype: project\nstatus: active   # comment\nprogram: "[[P]]"\n---\n\n# T\n')
    page = pc.Page.read(p)
    assert page.get("type") == "project"
    assert page.get("program") == "[[P]]"
    assert page.get("missing") is None
    page.set("status", "paused")
    page.set("status_since", "2026-12-01")
    page.set("milestone", "M1")
    lines = page.render().split("\n")
    assert lines[2] == "status: paused   # comment"   # the comment survives and is not part of the value
    assert lines[3] == "status_since: 2026-12-01"
    assert lines[4] == "milestone: M1"
    assert lines[5] == 'program: "[[P]]"'
    assert lines[6] == "---"


def test_wikilink_and_link_target():
    assert pc.format_wikilink("Notes/Projects/Program - X.md") == '"[[Program - X]]"'
    assert pc.format_wikilink("Program - X") == '"[[Program - X]]"'
    assert pc.parse_link_target('"[[Program - X]]"') == "Program - X"
    assert pc.parse_link_target("[[Program - X|alias]]") == "Program - X"
    assert pc.parse_link_target("plain") == "plain"
    assert pc.parse_link_target(None) == ""


def test_history_insert_into_existing_table_without_title(tmp_path):
    p = tmp_path / "x.md"
    p.write_text("---\ntype: project\n---\n\nintro\n\n## Status history\n\n| Date | From | To | Reason | By |\n|---|---|---|---|---|\n| 2026-01-01 | a | b | c | d |\n\n## Next\n")
    page = pc.Page.read(p)
    pc.insert_history_row(page, "## Status history", "| 2026-02-02 | x | y | z | w |")
    text = page.render()
    assert text.index("2026-02-02") < text.index("2026-01-01")
    assert text.count("| Date |") == 1


def test_history_insert_heading_without_table(tmp_path):
    p = tmp_path / "x.md"
    p.write_text("---\ntype: project\n---\n\n# T\n\n## Status history\n\n## Next\n")
    page = pc.Page.read(p)
    pc.insert_history_row(page, "## Status history", "| d | f | t | r | b |")
    text = page.render()
    assert "## Status history\n\n| Date | From | To | Reason | By |\n|---|---|---|---|---|\n| d | f | t | r | b |\n\n## Next" in text


def test_history_row_escapes_pipes():
    row = pc.format_history_row("2026-12-01", "status", "a", "b", "why | not", "user")
    assert row == "| 2026-12-01 | status: a | status: b | why \\| not | user |"
    assert pc.format_history_row("d", "milestone", "", "M1", "r", "u").startswith("| d | milestone: — | milestone: M1 |")


def test_daily_line_insert_positions():
    text = "## Notes\n\n- a\n- b\n\n## Tomorrow\n- plan\n"
    out = pc.insert_daily_line(text, "## Notes", "- new")
    assert out == "## Notes\n\n- a\n- b\n- new\n\n## Tomorrow\n- plan\n"
    out = pc.insert_daily_line("## Notes\n\n## Tomorrow\n", "## Notes", "- new")
    assert out == "## Notes\n\n- new\n\n## Tomorrow\n"
    # fresh daily note from the template: embed, blank, rule; the line goes after the embed with a blank before it
    out = pc.insert_daily_line("## Notes\n\n![Daily.base](Daily.base)\n\n---\n## Next\n", "## Notes", "- new")
    assert out == "## Notes\n\n![Daily.base](Daily.base)\n\n- new\n\n---\n## Next\n"
    # continuation lines of the last item stay attached to it
    out = pc.insert_daily_line("## Notes\n- a\n  - sub\n\n## Next\n", "## Notes", "- new")
    assert out == "## Notes\n- a\n  - sub\n- new\n\n## Next\n"
    out = pc.insert_daily_line("## Notes\n- only\n", "## Notes", "- new")
    assert out == "## Notes\n- only\n- new\n"
    with pytest.raises(pc.PortfolioError) as e:
        pc.insert_daily_line("# x\n", "## Notes", "- new")
    assert e.value.code == 4


def test_find_page_ambiguous_and_prefixless(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Notes/Projects/Archived/Project - Example.md").write_text(PAGE)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 2 and "more than one page" in err
    rc, _, err = run(cfg, "set-status", "Nope", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 2 and "no page named" in err


def test_set_area_vocab(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc, _, err = run(cfg, "set-area", "Example", "office", "--reason", "r", capsys=capsys)
    assert rc == 2 and "vocab.areas" in err
    rc, _, _ = run(cfg, "set-area", "Example", "work", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and "\narea: work\n" in page_text(vault)


def test_help_runs():
    r = subprocess.run([sys.executable, str(Path(str(pf.__file__))), "--help"], capture_output=True, text=True)
    assert r.returncode == 0 and "set-status" in r.stdout and "--apply" in r.stdout


def test_bad_today_rejected(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc = pf.main(["--config", str(cfg), "--today", "yesterday", "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r"])
    assert rc == 2


# ---- regression tests for the review findings ----------------------------------
def test_inline_comment_is_not_part_of_the_value(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    p = vault / "Notes/Projects/Project - Example.md"
    p.write_text(PAGE.replace("status: active", "status: active # active | paused | icebox"))
    rc, out, err = run(cfg, "set-status", "Example", "active", "--reason", "r", capsys=capsys)
    assert rc == 0 and "-status:" not in out and "(recorded; value unchanged)" in out   # already active; the comment is not compared; only the row is recorded
    rc, _, _ = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and "status: paused # active | paused | icebox\n" in page_text(vault)
    assert f"| {TODAY} | status: active | status: paused | r | user |" in page_text(vault)


def test_list_or_block_values_are_refused(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    p = vault / "Notes/Projects/Project - Example.md"
    before = PAGE.replace('program: "[[Program - Tooling]]"', 'program:\n  - "[[Program - Tooling]]"')
    p.write_text(before)
    rc, _, err = run(cfg, "set-program", "Example", "Program - Platform", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 2 and "not a plain scalar" in err and p.read_text() == before
    p.write_text(PAGE.replace("status: active", "status: |\n  active"))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 2 and "not a plain scalar" in err


def test_duplicate_key_is_refused(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Notes/Projects/Project - Example.md").write_text(PAGE.replace("status: active\n", "status: active\nstatus: paused\n"))
    rc, _, err = run(cfg, "set-status", "Example", "icebox", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 2 and "appears 2 times" in err


def test_find_page_refuses_other_note_types(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Notes/Projects/Tasks").mkdir()
    (vault / "Notes/Projects/Tasks/Fix bug.md").write_text("---\ntype: task\nstatus: todo\n---\n")
    rc, _, err = run(cfg, "set-status", "Fix bug", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 2 and "type 'task'" in err
    assert "status: todo" in (vault / "Notes/Projects/Tasks/Fix bug.md").read_text()


def test_edit_during_run_is_detected_and_nothing_written(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path)
    page = vault / "Notes/Projects/Project - Example.md"
    original = pt.write_changes

    def racing(changes):
        page.write_text(PAGE + "\nnew line typed meanwhile\n")
        return original(changes)
    monkeypatch.setattr(pt, "write_changes", racing)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 7 and "changed since the plan" in err
    assert page.read_text() == PAGE + "\nnew line typed meanwhile\n" and daily_text(vault) == DAILY


def test_write_failure_restores_the_page(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path)
    daily = vault / "Daily Notes" / f"{TODAY}.md"
    real_replace = os.replace

    def flaky(src, dst):
        if Path(dst) == daily:
            raise OSError("disk full")
        return real_replace(src, dst)
    monkeypatch.setattr(os, "replace", flaky)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 4 and "originals were restored" in err
    assert page_text(vault) == PAGE and daily_text(vault) == DAILY
    assert not list(vault.rglob("*.portfolio-tmp"))


def test_tag_holds_the_current_page_and_daily_line_names_it(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    page = vault / "Notes/Projects/Project - Example.md"
    page.write_text(PAGE.replace("- something", "- something\n- an uncommitted edit"))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0
    tag = err.split("tag ")[1].split()[0]
    gd = str(tmp_path / "mirror.git")
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    shown = subprocess.run(["git", "--git-dir", gd, "show", f"{tag}:Notes/Projects/Project - Example.md"], capture_output=True, text=True, env=env, check=True).stdout
    assert "an uncommitted edit" in shown and "status: active" in shown
    assert f"| tag {tag}" in daily_text(vault)


def test_two_applies_in_one_second_get_distinct_tags(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    rc, _, err = run(cfg, "set-status", "Example", "icebox", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0
    gd = str(tmp_path / "mirror.git")
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    tags = subprocess.run(["git", "--git-dir", gd, "tag"], capture_output=True, text=True, env=env).stdout.split()
    assert len([t for t in tags if t.startswith("pre-set-status-")]) == 2


def test_history_row_round_trips_escaped_pipes(tmp_path):
    p = tmp_path / "x.md"
    p.write_text("---\ntype: project\n---\n\n# T\n")
    page = pc.Page.read(p)
    pc.insert_history_row(page, "## Status history", pc.format_history_row("d", "milestone", "a|b", "c", "why | not", "u"))
    row = pc.newest_history_row(page, "## Status history")
    assert row == {"date": "d", "from": "milestone: a|b", "to": "milestone: c", "reason": "why | not", "by": "u"}


def test_fully_crlf_page_and_daily_note_stay_crlf(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Notes/Projects/Project - Example.md").write_bytes(PAGE.replace("\n", "\r\n").encode())
    (vault / "Daily Notes" / f"{TODAY}.md").write_bytes(DAILY.replace("\n", "\r\n").encode())
    rc, _, _ = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0
    for f in (vault / "Notes/Projects/Project - Example.md", vault / "Daily Notes" / f"{TODAY}.md"):
        b = f.read_bytes()
        assert b.count(b"\n") == b.count(b"\r\n"), f.name


def test_milestone_values_are_yaml_safe_and_control_chars_refused(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc, _, _ = run(cfg, "set-milestone", "Example", 'say "hi"', "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and 'milestone: "say \\"hi\\""' in page_text(vault)
    rc, _, err = run(cfg, "set-milestone", "Example", "yes", "--reason", "line1\nline2", capsys=capsys)
    assert rc == 2 and "control characters" in err


def test_set_status_archived_points_at_archive(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc, _, err = run(cfg, "set-status", "Example", "archived", "--reason", "r", capsys=capsys)
    assert rc == 2 and "archive command" in err


def test_error_mapping(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    cfg.write_text(cfg.read_text() + "\nthis is = not toml\n")
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 2 and "not valid TOML" in err
    vault, cfg = make_vault(tmp_path / "b")
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--today", "2026-13-45", capsys=capsys)
    assert rc == 2 and "real date" in err


def test_bom_is_kept(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    p = vault / "Notes/Projects/Project - Example.md"
    p.write_bytes(("\ufeff" + PAGE).encode("utf-8"))
    rc, _, _ = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and p.read_bytes().startswith("\ufeff---".encode("utf-8")) and "status: paused" in p.read_text()


def test_history_block_is_not_inserted_inside_a_code_fence(tmp_path):
    p = tmp_path / "x.md"
    p.write_text("---\ntype: project\n---\n\nintro\n\n```bash\n# not a title\n```\n")
    page = pc.Page.read(p)
    pc.insert_history_row(page, "## Status history", "| d | f | t | r | b |")
    text = page.render()
    assert text.index("## Status history") > text.index("```bash") and text.endswith("| d | f | t | r | b |\n")


def test_interrupt_between_writes_rolls_back(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path)
    daily = vault / "Daily Notes" / f"{TODAY}.md"
    real_replace = os.replace

    def interrupted(src, dst):
        if Path(dst) == daily:
            raise KeyboardInterrupt
        return real_replace(src, dst)
    monkeypatch.setattr(os, "replace", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert page_text(vault) == PAGE and daily_text(vault) == DAILY
    assert not list(vault.rglob("*.portfolio-*"))


def test_restore_failure_is_reported_as_9(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path)
    daily = vault / "Daily Notes" / f"{TODAY}.md"
    real_replace = os.replace
    page = vault / "Notes/Projects/Project - Example.md"

    seen = []

    def flaky(src, dst):
        if Path(dst) == daily:
            raise OSError("disk full")
        if Path(dst) == page and page in seen:
            raise OSError("read-only")   # the second replace onto the page is the restore
        seen.append(Path(dst))
        return real_replace(src, dst)
    monkeypatch.setattr(os, "replace", flaky)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 9 and "could not be restored" in err and page.name in err


def test_tag_is_printed_before_the_write_and_lock_released_on_failure(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path, git=True)
    daily = vault / "Daily Notes" / f"{TODAY}.md"
    real_replace = os.replace

    def flaky(src, dst):
        if Path(dst) == daily:
            raise OSError("disk full")
        return real_replace(src, dst)
    monkeypatch.setattr(os, "replace", flaky)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 4 and "restore point: tag pre-set-status-" in err
    assert not (tmp_path / "mirror.git" / "writer.lock").exists()
    assert page_text(vault) == PAGE


def test_archive_of_already_archived_page_only_moves_it(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    page = vault / "Notes/Projects/Project - Example.md"
    page.write_text(PAGE.replace("status: active", "status: archived"))
    rc, _, _ = run(cfg, "archive", "Example", "--reason", "migration", "--apply", capsys=capsys)
    assert rc == 0 and not page.exists()
    moved = (vault / "Notes/Projects/Archived/Project - Example.md").read_text()
    assert "## Status history" not in moved and "status: archived" in moved
    assert "moved: archived → archived | migration" in daily_text(vault)


def test_pipes_in_reason_are_escaped_in_the_daily_line(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc, _, _ = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "a | b", "--apply", capsys=capsys)
    assert rc == 0
    line = next(ln for ln in daily_text(vault).splitlines() if ln.startswith("- project-portfolio"))
    assert pc.split_row("|" + line[2:] + "|")[3] == "a | b"
    assert len(pc.split_row("|" + line[2:] + "|")) == 5


def test_daily_block_ends_at_same_level_heading(tmp_path):
    out = pc.insert_daily_line("## Day\n### Log\n- a\n### Other\n- b\n", "### Log", "- new")
    assert out == "## Day\n### Log\n- a\n- new\n### Other\n- b\n"


@pytest.mark.parametrize("edit,code,needle", [
    (("[pages]", "[pagez]"), 2, "lacks section [pages]"),
    (('projects_dir = "Notes/Projects"', "projects_dir = 3"), 2, "must be a string"),
    (('daily_notes_heading = "## Notes"', 'daily_notes_heading = "Notes"'), 2, "Markdown heading"),
    (('statuses = ["active", "paused", "icebox", "completed", "archived"]', 'statuses = ["active"]'), 2, "must include 'archived'"),
    (('areas = ["personal", "family", "work"]', "areas = [1]"), 2, "vocab.areas"),
])
def test_config_errors(tmp_path, capsys, edit, code, needle):
    vault, cfg = make_vault(tmp_path)
    cfg.write_text(cfg.read_text().replace(*edit))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == code and needle in err


def test_vault_path_not_a_directory_is_4(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    cfg.write_text(cfg.read_text().replace(f'path = "{vault}"', f'path = "{vault}/nope"'))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 4 and "not a directory" in err


def test_git_dir_not_a_git_dir_is_6(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (tmp_path / "plain").mkdir()
    cfg.write_text(cfg.read_text().replace('git_dir = ""', f'git_dir = "{tmp_path / "plain"}"'))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 6 and "not a git dir" in err


def test_git_failure_releases_lock_and_writes_nothing(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path, git=True)
    real = pc.run_git

    def failing(git_dir, work_tree, *args):
        if args and args[0] == "tag":
            return subprocess.CompletedProcess(args, 128, "", "fatal: boom")
        return real(git_dir, work_tree, *args)
    monkeypatch.setattr(pc, "run_git", failing)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 6 and "fatal: boom" in err
    assert not (tmp_path / "mirror.git" / "writer.lock").exists() and page_text(vault) == PAGE


def test_unexpected_exception_is_9_and_oserror_is_4(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path)
    monkeypatch.setattr(pf, "plan_from_args", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 9 and "exit 9" in err
    monkeypatch.setattr(pf, "plan_from_args", lambda *a: (_ for _ in ()).throw(OSError("y")))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 4 and "file error" in err


def test_milestone_rewrite_and_daily_line(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Notes/Projects/Project - Example.md").write_text(PAGE.replace("status: active\n", "status: active\nmilestone: M1\n"))
    rc, _, _ = run(cfg, "set-milestone", "Example", "M2", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0
    text = page_text(vault)
    assert '\nmilestone: "M2"\n' in text and "milestone: M1" not in text.split("## Status history")[0]
    assert f"| {TODAY} | milestone: M1 | milestone: M2 | r | user |" in text
    assert "milestone: M1 → M2 | r | user" in daily_text(vault)


# ---- Stream B: lint and register ----------------------------------------------
LEAF_OK = PAGE.replace("status: active\n", "status: active\nstatus_since: 2026-11-01\n") + \
    "\n## Status history\n\n| Date | From | To | Reason | By |\n|---|---|---|---|---|\n| 2026-11-01 | status: — | status: active | seed | user |\n"


def write_leaf(vault: Path, name: str, text: str) -> Path:
    p = vault / "Notes/Projects" / f"Project - {name}.md"
    p.write_text(text)
    return p


def lint(cfg, capsys, *extra):
    return run(cfg, "lint", *extra, capsys=capsys)


def findings(out: str) -> list[list[str]]:
    return [[c.strip() for c in ln.split(" | ")] for ln in out.splitlines() if ln]


def test_b11_lint_clean_vault(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    write_leaf(vault, "Example", LEAF_OK)
    # the two seed programs have one leaf and none: give Tooling a second leaf so the WARN does not fire
    write_leaf(vault, "Second", LEAF_OK)
    (vault / "Notes/Projects/Program - Platform.md").unlink()
    rc, out, err = lint(cfg, capsys)
    assert rc == 0 and out == "" and "0 finding" in err


def test_b1_b2_lint_schema(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    write_leaf(vault, "Example", LEAF_OK.replace("status: active", "status: bogus"))
    write_leaf(vault, "NoSince", LEAF_OK.replace("status_since: 2026-11-01\n", ""))
    write_leaf(vault, "Mars", LEAF_OK.replace("area: personal", "area: mars"))
    write_leaf(vault, "BadDate", LEAF_OK.replace("status_since: 2026-11-01", "status_since: 2026-13-01"))
    rc, out, _ = lint(cfg, capsys)
    assert rc == 1
    f = findings(out)
    assert ["ERROR", "Project - Example", "schema", "status 'bogus' not in vocab.statuses"] in f
    assert any(r[1] == "Project - NoSince" and r[2] == "schema" and "status_since" in r[3] for r in f)
    assert any(r[1] == "Project - Mars" and "area 'mars'" in r[3] for r in f)
    assert any(r[1] == "Project - BadDate" and "not a date" in r[3] for r in f)


def test_b3_b4_lint_history_agreement(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    write_leaf(vault, "Example", LEAF_OK.replace("status: active\n", "status: paused\n"))
    write_leaf(vault, "Prog", LEAF_OK + "| 2026-11-02 | program: X | program: Program - Platform | r | user |\n")
    write_leaf(vault, "Mile", LEAF_OK.replace("status: active\n", "status: active\nmilestone: M1\n"))
    write_leaf(vault, "NoHist", PAGE.replace("status: active\n", "status: active\nstatus_since: 2026-11-01\n"))
    rc, out, _ = lint(cfg, capsys)
    assert rc == 1
    f = findings(out)
    assert ["ERROR", "Project - Example", "history", "status 'paused' disagrees with newest history row ('active')"] in f
    assert any(r[1] == "Project - Prog" and r[2] == "history" and "program" in r[3] and "Program - Platform" in r[3] for r in f)
    assert any(r[0] == "WARN" and r[1] == "Project - Mile" and "no history row for milestone" in r[3] for r in f)
    assert ["ERROR", "Project - NoHist", "history", "no history row for status"] in f


def test_b5_b6_lint_program_rules(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    write_leaf(vault, "Example", LEAF_OK)
    (vault / "Notes/Projects/Program - Tooling.md").write_text(PROGRAM.replace("area: personal", "area: personal\nstatus: active\nrepos: []"))
    write_leaf(vault, "Orphan", LEAF_OK.replace("Program - Tooling", "Program - Missing"))
    write_leaf(vault, "ToLeaf", LEAF_OK.replace("Program - Tooling", "Project - Example"))
    (vault / "Notes/Projects/Program - A.md").write_text('---\ntype: program\narea: personal\nprogram: "[[Program - B]]"\n---\n')
    (vault / "Notes/Projects/Program - B.md").write_text('---\ntype: program\narea: personal\nprogram: "[[Program - A]]"\n---\n')
    rc, out, _ = lint(cfg, capsys)
    assert rc == 1
    f = findings(out)
    assert any(r[1] == "Program - Tooling" and r[2] == "program" and "status" in r[3] for r in f)
    assert any(r[1] == "Program - Tooling" and r[2] == "program" and "repos" in r[3] for r in f)
    assert any(r[1] == "Project - Orphan" and "Program - Missing" in r[3] and "does not exist" in r[3] for r in f)
    assert any(r[1] == "Project - ToLeaf" and "not a program page" in r[3] for r in f)
    assert sum(1 for r in f if r[2] == "program" and "cycle" in r[3] and r[1] in ("Program - A", "Program - B")) == 2
    assert any(r[0] == "WARN" and r[1] == "Program - Platform" and "0 active children" in r[3] for r in f)


def make_repo(tmp_path: Path, name: str, project_md: str | None, commit_date: str = "2026-01-01T00:00:00Z") -> Path:
    repo = tmp_path / "repos" / name
    repo.mkdir(parents=True)
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_DATE=commit_date, GIT_COMMITTER_DATE=commit_date)
    subprocess.run(["git", "init", "-q", str(repo)], check=True, env=env)
    (repo / "README.md").write_text("x\n")
    if project_md is not None:
        (repo / "PROJECT.md").write_text(project_md)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "c"], check=True, env=env)
    return repo


def test_b7_b8_lint_repo_contract(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    wrong = make_repo(tmp_path, "wrong", '---\nname: wrong\nvault_pages:\n  - "[[Project - Other]]"\n---\n')
    nopm = make_repo(tmp_path, "nopm", None)
    prog = make_repo(tmp_path, "prog", '---\nname: prog\nvault_pages:\n  - "[[Program - Tooling]]"\n  - "[[Project - Example]]"\n---\n')
    write_leaf(vault, "Example", LEAF_OK.replace("repos: []", f"repos:\n  - {wrong}\n  - {nopm}\n  - {tmp_path}/repos/missing\n  - {prog}"))
    rc, out, _ = lint(cfg, capsys)
    assert rc == 1
    f = findings(out)
    assert any(r[0] == "ERROR" and r[2] == "repo" and "wrong" in r[3] and "does not list" in r[3] for r in f)
    assert any(r[0] == "WARN" and r[2] == "repo" and "nopm" in r[3] and "no PROJECT.md" in r[3] for r in f)
    assert any(r[0] == "WARN" and r[2] == "repo" and "missing" in r[3] and "not found" in r[3] for r in f)
    assert any(r[0] == "ERROR" and r[2] == "repo" and "Program - Tooling" in r[3] and "leaf pages" in r[3] for r in f)


def test_b9_lint_tracked_ignored(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    write_leaf(vault, "Example", LEAF_OK)
    write_leaf(vault, "Second", LEAF_OK)
    (vault / "Notes/Projects/Program - Platform.md").unlink()
    gd = tmp_path / "mirror.git"
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    subprocess.run(["git", "--git-dir", str(gd), "--work-tree", str(vault), "add", "-A"], check=True, env=env)
    subprocess.run(["git", "--git-dir", str(gd), "--work-tree", str(vault), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"], check=True, env=env)
    rc, out, _ = lint(cfg, capsys)
    assert rc == 0, out
    (gd / "info").mkdir(exist_ok=True)
    (gd / "info" / "exclude").write_text("Daily Notes/\n")
    rc, out, _ = lint(cfg, capsys)
    assert rc == 1 and any(r[2] == "mirror" and "tracked but ignored: 1 file" in r[3] for r in findings(out))


def test_b10_lint_duplicate_basename(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    write_leaf(vault, "Example", LEAF_OK)
    (vault / "Notes/Projects/Archived/Project - Example.md").write_text(LEAF_OK)
    rc, out, _ = lint(cfg, capsys)
    assert rc == 1 and any(r[2] == "duplicate" and r[1] == "Project - Example" for r in findings(out))


def register_fixture(tmp_path):
    vault, cfg = make_vault(tmp_path)
    write_leaf(vault, "Example", LEAF_OK.replace("repos: []", 'repos: []\ngoal: "ship it"\nmilestone: "M1"'))
    write_leaf(vault, "Second", LEAF_OK)
    write_leaf(vault, "Free", LEAF_OK.replace('program: "[[Program - Tooling]]"\n', ""))
    write_leaf(vault, "Cold", LEAF_OK.replace("status: active\n", 'status: icebox\nrevive_when: "when X ships"\n')
               .replace("status: active | seed", "status: icebox | seed").replace('program: "[[Program - Tooling]]"\n', "").replace("area: personal", "area: work"))
    (vault / "Notes/Projects/Program - Platform.md").unlink()
    return vault, cfg


def test_b12_register_dry_run(tmp_path, capsys):
    vault, cfg = register_fixture(tmp_path)
    rc, out, err = run(cfg, "register", capsys=capsys)
    assert rc == 0 and "dry-run" in err
    assert not (vault / "Notes/Projects/Project Portfolio.md").exists()
    body = "\n".join(ln[1:] for ln in out.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
    assert "## personal" in body and "## work" in body
    assert body.index("## personal") < body.index("## work")
    i_prog = body.index("| personal | [[Program - Tooling]] |")
    i_leaf = body.index("↳ [[Project - Example]]")
    i_free = body.index("[[Project - Free]]")
    i_cold = body.index("[[Project - Cold]]")
    assert i_prog < i_leaf < i_free < i_cold
    row = next(ln for ln in body.splitlines() if "[[Project - Cold]]" in ln)
    assert "| icebox |" in row and "when X ships" in row
    row = next(ln for ln in body.splitlines() if "[[Project - Example]]" in ln)
    assert "| ship it | M1 |" in row


def test_b13_register_apply_is_idempotent(tmp_path, capsys):
    vault, cfg = register_fixture(tmp_path)
    rc, _, _ = run(cfg, "register", "--apply", capsys=capsys)
    assert rc == 0
    text = (vault / "Notes/Projects/Project Portfolio.md").read_text()
    assert text.startswith("---\ntype: register\n") and f"generated: {TODAY}\n" in text
    rc, out, err = run(cfg, "register", "--apply", capsys=capsys)
    assert rc == 0 and out == "" and "no change" in err


def test_b14_b15_register_last_touched_and_beads(tmp_path, capsys):
    vault, cfg = register_fixture(tmp_path)
    repo = make_repo(tmp_path, "r", '---\nname: r\nvault_pages:\n  - "[[Project - Second]]"\nbeads: r-slug\n---\n', commit_date="2026-06-15T12:00:00Z")
    page = vault / "Notes/Projects/Project - Second.md"
    page.write_text(page.read_text().replace("repos: []", f"repos:\n  - {repo}") + "\n## Inputs\n\n- 2026-09-09 · [[x]] · note\n")
    os.utime(page, (0, 1700000000))  # 2023-11-14, older than both
    rc, out, _ = run(cfg, "register", capsys=capsys)
    assert rc == 0
    row = next(ln for ln in out.splitlines() if "[[Project - Second]]" in ln)
    assert "| r-slug |" in row and "| 2026-09-09 |" in row and "| r |" in row
    os.utime(page, None)
    page.write_text(page.read_text().replace("- 2026-09-09", "- 2020-01-01"))
    rc, out, _ = run(cfg, "register", capsys=capsys)
    row = next(ln for ln in out.splitlines() if "[[Project - Second]]" in ln)
    assert f"| {dt.date.today().isoformat()} |" in row  # page mtime (now, local) wins


def test_helpers_parse_date_and_repo_contract(tmp_path):
    assert pr.parse_date("2026-01-31") == dt.date(2026, 1, 31)
    assert pr.parse_date("2026-13-01") is None and pr.parse_date("") is None
    repo = tmp_path / "r"
    repo.mkdir()
    assert pr.read_repo_contract(repo) is None
    (repo / "PROJECT.md").write_text('---\nname: r\nvault_pages:\n  - "[[Project - A]]"\n  - "[[Project - B|alias]]"\nbeads: r\n---\nbody\n')
    c = pr.read_repo_contract(repo)
    assert c.name == "r" and c.vault_pages == ["Project - A", "Project - B"] and c.beads == "r"


# ---- regression tests from the Phase 3 reviews ------------------------------------
@pytest.fixture(autouse=True)
def _clear_caches():
    pr.read_last_commit_date.cache_clear()
    pr._CONTRACT_CACHE.clear()
    yield


def git_env():
    return dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")


def mirror_git(tmp_path, *args):
    return subprocess.run(["git", "--git-dir", str(tmp_path / "mirror.git"), *args], capture_output=True, text=True, env=git_env()).stdout


def test_edit_under_lock_leaves_no_commit_or_tag(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path, git=True)
    page = vault / "Notes/Projects/Project - Example.md"
    original = pc.MirrorLock.__enter__

    def racing(self):
        page.write_text(PAGE + "\nedited under the lock\n")
        return original(self)
    monkeypatch.setattr(pc.MirrorLock, "__enter__", racing)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 7 and "changed since the plan" in err
    assert mirror_git(tmp_path, "tag") == "" and mirror_git(tmp_path, "rev-list", "--count", "HEAD").strip() == "1"
    assert not (tmp_path / "mirror.git" / "writer.lock").exists()


def test_archive_rollback_restores_the_move(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path)
    daily = vault / "Daily Notes" / f"{TODAY}.md"
    real = os.replace

    def flaky(src, dst):
        if Path(dst) == daily:
            raise OSError("disk full")
        return real(src, dst)
    monkeypatch.setattr(os, "replace", flaky)
    rc, _, err = run(cfg, "archive", "Example", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 4 and "originals were restored" in err
    assert page_text(vault) == PAGE and not (vault / "Notes/Projects/Archived/Project - Example.md").exists()
    assert not list(vault.rglob("*.portfolio-tmp"))


def test_archive_destination_appearing_is_refused(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path)
    dest = vault / "Notes/Projects/Archived/Project - Example.md"
    original = pc.verify_unchanged

    def racing(changes):
        dest.symlink_to(tmp_path / "elsewhere")
        return original(changes)
    monkeypatch.setattr(pc, "verify_unchanged", racing)
    rc, _, err = run(cfg, "archive", "Example", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 7 and "appeared since the plan" in err and page_text(vault) == PAGE


def test_run_git_ignores_inherited_git_env_and_literal_pathspecs(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path, git=True)
    other = tmp_path / "other.git"
    subprocess.run(["git", "init", "-q", "--bare", str(other)], check=True, env=git_env())
    monkeypatch.setenv("GIT_DIR", str(other))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "bogus-index"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.hooksPath")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(tmp_path / "hooks"))
    monkeypatch.chdir(tmp_path)
    # a page whose name is a glob, and a dirty sibling it would match without GIT_LITERAL_PATHSPECS
    glob_page = vault / "Notes/Projects/Project - a*.md"
    glob_page.write_text(LEAF_OK.replace("Example", "a*"))
    sibling = vault / "Notes/Projects/Project - ab.md"
    sibling.write_text(LEAF_OK)
    subprocess.run(["git", "--git-dir", str(tmp_path / "mirror.git"), "--work-tree", str(vault), "add", "-A"], check=True, env=git_env())
    subprocess.run(["git", "--git-dir", str(tmp_path / "mirror.git"), "--work-tree", str(vault), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"], check=True, env=git_env())
    sibling.write_text(LEAF_OK + "\ndirty sibling\n")
    glob_page.write_text(glob_page.read_text() + "\ndirty self\n")
    rc, _, err = run(cfg, "set-status", "Project - a*", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0, err
    tags = mirror_git(tmp_path, "tag").split()
    assert len(tags) == 1 and subprocess.run(["git", "--git-dir", str(other), "tag"], capture_output=True, text=True, env=git_env()).stdout == ""
    snapshot = mirror_git(tmp_path, "show", "--name-only", "--format=", tags[0])
    assert "Project - a*.md" in snapshot and "Project - ab.md" not in snapshot


def test_restore_deletes_a_file_that_did_not_exist(tmp_path):
    p = tmp_path / "new.md"
    p.write_text("x")
    assert pc._restore([pc.Change(p, "", "x")]) == [] and p.read_text() == ""   # "" is a real empty file by the time _restore runs
    p.write_text("y")
    assert pc._restore([pc.Change(p, None, "y")]) == [] and not p.exists()


def test_mode_is_preserved_and_new_files_get_umask_mode(tmp_path, capsys):
    vault, cfg = register_fixture(tmp_path)
    page = vault / "Notes/Projects/Project - Example.md"
    page.chmod(0o600)
    rc, _, _ = run(cfg, "archive", "Example", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0
    assert (vault / "Notes/Projects/Archived/Project - Example.md").stat().st_mode & 0o777 == 0o600
    rc, _, _ = run(cfg, "register", "--apply", capsys=capsys)
    assert (vault / "Notes/Projects/Project Portfolio.md").stat().st_mode & 0o777 == 0o666 & ~pc.UMASK


def test_symlinked_target_is_not_followed(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text(PAGE)
    page = vault / "Notes/Projects/Project - Example.md"
    page.unlink()
    page.symlink_to(outside)
    rc, _, _ = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and outside.read_text() == PAGE and not page.is_symlink() and "status: paused" in page.read_text()


def test_lock_release_leaves_a_lock_it_did_not_create(tmp_path):
    gd = tmp_path / "gd"
    gd.mkdir()
    lock = pc.MirrorLock(gd)
    lock.__enter__()
    shutil.rmtree(gd / "writer.lock")           # another writer reaped ours as stale...
    (gd / "writer.lock").mkdir()                # ...and took a fresh lock (new inode)
    (gd / "writer.lock" / "owner").write_text("424242\n")
    lock.__exit__()
    assert (gd / "writer.lock").is_dir() and (gd / "writer.lock" / "owner").read_text().strip() == "424242"


@pytest.mark.parametrize("owner,age", [(str(os.getpid()), 4000), ("", 400)])
def test_old_locks_are_reaped(tmp_path, capsys, owner, age):
    vault, cfg = make_vault(tmp_path, git=True)
    lock = tmp_path / "mirror.git" / "writer.lock"
    lock.mkdir()
    if owner:
        (lock / "owner").write_text(owner + "\n")
    t = dt.datetime.now().timestamp() - age
    os.utime(lock, (t, t))
    rc, _, _ = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and not lock.exists()


def test_reap_detects_a_live_lock_swapped_in(tmp_path, monkeypatch):
    gd = tmp_path / "gd"
    gd.mkdir()
    lock = gd / "writer.lock"
    lock.mkdir()
    (lock / "owner").write_text("999999\n")
    real_rename = os.rename
    calls = []

    def swap(src, dst):
        real_rename(src, dst)
        if not calls:   # first call: our rename of the stale lock; replace the moved dir with a live writer's lock
            calls.append(1)
            shutil.rmtree(dst)
            Path(dst).mkdir()
            (Path(dst) / "owner").write_text("4242\n")
    monkeypatch.setattr(os, "rename", swap)
    with pytest.raises(pc.PortfolioError) as e:
        pc.MirrorLock(gd).__enter__()
    assert e.value.code == 5 and "contention" in str(e.value)
    assert (lock / "owner").read_text().strip() == "4242"   # the live lock was put back


def test_rename_failures_during_reap(tmp_path, monkeypatch):
    gd = tmp_path / "gd"
    gd.mkdir()
    lock = gd / "writer.lock"
    lock.mkdir()
    (lock / "owner").write_text("999999\n")
    monkeypatch.setattr(os, "rename", lambda s, d: (_ for _ in ()).throw(PermissionError("nope")))
    with pytest.raises(pc.PortfolioError) as e:
        pc.MirrorLock(gd).__enter__()
    assert e.value.code == 5 and "remove it by hand" in str(e.value)


@pytest.mark.parametrize("pid,alive", [("0", False), ("-1", False), ("abc", False), ("99999999999", False), (str(os.getpid()), True)])
def test_pid_alive(pid, alive):
    assert pc._pid_alive(pid) is alive


@pytest.mark.parametrize("body,fenced_heading", [
    ("```\n## Status history\n| Date | From | To | Reason | By |\n|---|---|---|---|---|\n| d | a | b | c | e |\n```\n", True),
    ("~~~\n## Status history\n~~~\n", True),
    ("````\n```\n## Status history\n```\n````\n", True),
    ("``` not`a fence ```\n## Status history\n", False),
    ("    ```\n## Status history\n", False),
    ("```\n## Status history\n", True),   # unclosed fence runs to the end
])
def test_fence_tracker_in_find_heading(tmp_path, body, fenced_heading):
    p = tmp_path / "x.md"
    p.write_text("---\ntype: project\n---\n\n# T\n\n" + body)
    page = pc.Page.read(p)
    assert (page.find_heading("## Status history") is None) is fenced_heading
    if fenced_heading:
        assert pc.newest_history_row(page, "## Status history") is None
        pc.insert_history_row(page, "## Status history", "| d | f | t | r | b |")
        assert page.render().count("## Status history") == 2 and page.render().rindex("## Status history") > page.render().index(body.split("\n")[0])


def test_daily_line_bom_fence_and_frontmatter():
    out = pc.insert_daily_line("\ufeff## Notes\n- a\n", "## Notes", "- new")
    assert out == "\ufeff## Notes\n- a\n- new\n"
    out = pc.insert_daily_line("```\n## Notes\n- fenced\n```\n## Notes\n- a\n", "## Notes", "- new")
    assert out == "```\n## Notes\n- fenced\n```\n## Notes\n- a\n- new\n"
    out = pc.insert_daily_line("---\ntitle: ## Notes\n---\n## Notes\n- a\n", "## Notes", "- new")
    assert out == "---\ntitle: ## Notes\n---\n## Notes\n- a\n- new\n"


@pytest.mark.parametrize("line,expect", [
    ('m: "5\\" # pipe" # c', '5" # pipe'),
    ("m: 'it''s' # c", "it's"),
    ("m: don't # c", "don't"),
    ("m:   # todo", ""),
    ('m: "open', pc.PortfolioError),
    ('m: "a" junk', pc.PortfolioError),
    ("m: >-\n  x", pc.PortfolioError),
    ("m: |2+\n  x", pc.PortfolioError),
    ("m: [a]", pc.PortfolioError),
    ("m: {a: b}", pc.PortfolioError),
    ("m: M1\n  continued", pc.PortfolioError),
])
def test_page_get_edge_cases(tmp_path, line, expect):
    p = tmp_path / "x.md"
    p.write_text(f"---\n{line}\n---\n")
    page = pc.Page.read(p)
    if expect is pc.PortfolioError:
        with pytest.raises(pc.PortfolioError):
            page.get("m")
    else:
        assert page.get("m") == expect


def test_set_keeps_comment_spacing_and_round_trips_quotes(tmp_path, capsys):
    p = tmp_path / "x.md"
    p.write_text("---\nstatus:   # todo\n---\n")
    page = pc.Page.read(p)
    page.set("status", "paused")
    assert page.render().split("\n")[1] == "status:   paused # todo"
    vault, cfg = make_vault(tmp_path)
    run(cfg, "set-milestone", "Example", 'say "hi" # x', "--reason", "r", "--apply", capsys=capsys)
    rc, _, _ = run(cfg, "set-milestone", "Example", "M3", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and '| milestone: say "hi" # x | milestone: M3 |' in page_text(vault)


@pytest.mark.parametrize("line,expect", [
    ("r: ~", []),
    ("r: null", []),
    ('r: [a, "[[b, c]]"]', ["a", "[[b, c]]"]),
    ("r: [a,\n  b]", pc.PortfolioError),
    ("r:\n  - - x", pc.PortfolioError),
    ("r:\n  - k: v", pc.PortfolioError),
    ("r:\n  not an item", pc.PortfolioError),
    ("r: |\n  x", pc.PortfolioError),
    ("r:\n  - a\n\n  - b", ["a", "b"]),
])
def test_get_list_shapes(tmp_path, line, expect):
    p = tmp_path / "x.md"
    p.write_text(f"---\n{line}\n---\n")
    page = pc.Page.read(p)
    if expect is pc.PortfolioError:
        with pytest.raises(pc.PortfolioError):
            page.get_list("r")
    else:
        assert page.get_list("r") == expect


def test_format_wikilink_quotes(tmp_path):
    assert pc.format_wikilink('Program - "Q"') == '"[[Program - \\"Q\\"]]"'
    p = tmp_path / "x.md"
    link = pc.format_wikilink('Program - "Q"')
    p.write_text(f"---\nprogram: {link}\n---\n")
    assert pc.parse_link_target(pc.Page.read(p).get("program")) == 'Program - "Q"'


@pytest.mark.parametrize("edit", [
    ('projects_dir = "Notes/Projects"', 'projects_dir = "/abs"'),
    ('register_page = "Notes/Projects/Project Portfolio.md"', 'register_page = "../x.md"'),
    ('archived_dir = "Notes/Projects/Archived"', 'archived_dir = ""'),
])
def test_config_paths_must_be_vault_relative(tmp_path, capsys, edit):
    vault, cfg = make_vault(tmp_path)
    cfg.write_text(cfg.read_text().replace(*edit))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 2 and "relative path inside the vault" in err


def test_archive_refuses_program_pages(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    before = (vault / "Notes/Projects/Program - Tooling.md").read_text()
    rc, _, err = run(cfg, "archive", "Program - Tooling", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 2 and "not archived" in err and (vault / "Notes/Projects/Program - Tooling.md").read_text() == before


def test_set_program_refuses_a_cycle(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Notes/Projects/Program - Platform.md").write_text(PROGRAM.replace("Tooling", "Platform").replace("area: personal", 'area: personal\nprogram: "[[Program - Tooling]]"'))
    rc, _, err = run(cfg, "set-program", "Program - Tooling", "Program - Platform", "--reason", "r", capsys=capsys)
    assert rc == 2 and "program cycle" in err


def test_12d_graveyard_is_reported(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    lock = tmp_path / "mirror.git" / "writer.lock"
    lock.mkdir()
    (lock / "owner").write_text("999999\n")
    (lock / "junk").mkdir()
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 5 and "moved to" in err and list((tmp_path / "mirror.git").glob("writer.lock.stale-*"))


def test_register_status_order_within_an_area(tmp_path, capsys):
    vault, cfg = register_fixture(tmp_path)
    write_leaf(vault, "A-Ice", LEAF_OK.replace("status: active\n", "status: icebox\n").replace("status: active | seed", "status: icebox | seed").replace('program: "[[Program - Tooling]]"\n', ""))
    rc, out, _ = run(cfg, "register", capsys=capsys)
    assert out.index("[[Project - Free]]") < out.index("[[Project - A-Ice]]")


def test_register_repo_commit_can_win_last_touched(tmp_path, capsys):
    vault, cfg = register_fixture(tmp_path)
    repo = make_repo(tmp_path, "r", None, commit_date="2026-06-15T12:00:00Z")
    page = vault / "Notes/Projects/Project - Second.md"
    page.write_text(page.read_text().replace("repos: []", f"repos:\n  - {repo}") + "\n## Inputs\n\n- 2026-01-01 · old\n")
    os.utime(page, (0, 1700000000))
    rc, out, _ = run(cfg, "register", capsys=capsys)
    row = next(ln for ln in out.splitlines() if "[[Project - Second]]" in ln)
    assert "| 2026-06-15 |" in row and row.count("|  |") >= 2   # no beads, no goal


def test_register_generated_date_alone_is_no_change(tmp_path, capsys):
    vault, cfg = register_fixture(tmp_path)
    run(cfg, "register", "--apply", capsys=capsys)
    before = (vault / "Notes/Projects/Project Portfolio.md").read_bytes()
    rc, out, err = run(cfg, "register", "--apply", "--today", "2026-12-05", capsys=capsys)
    assert rc == 0 and out == "" and "no change" in err and (vault / "Notes/Projects/Project Portfolio.md").read_bytes() == before


def test_register_two_programs_nested_program_and_area_mismatch(tmp_path, capsys):
    vault, cfg = register_fixture(tmp_path)
    (vault / "Notes/Projects/Program - Zeta.md").write_text(PROGRAM.replace("Tooling", "Zeta"))
    (vault / "Notes/Projects/Program - Sub.md").write_text(PROGRAM.replace("Tooling", "Sub").replace("area: personal", 'area: personal\nprogram: "[[Program - Tooling]]"'))
    write_leaf(vault, "Deep", LEAF_OK.replace("Program - Tooling", "Program - Sub"))
    write_leaf(vault, "Stray", LEAF_OK.replace("area: personal", "area: work"))
    rc, out, _ = run(cfg, "register", capsys=capsys)
    assert rc == 0
    assert out.index("|  | [[Program - Tooling]] | | [[Program - Tooling]]") < out.index("↳ [[Program - Sub]]") < out.index("↳ ↳ [[Project - Deep]]")
    assert out.index("↳ ↳ [[Project - Deep]]") < out.index("↳ [[Project - Example]]") < out.index("|  | [[Program - Zeta]] | | [[Program - Zeta]]") < out.index("[[Project - Free]]")
    stray = next(ln for ln in out.splitlines() if "[[Project - Stray]]" in ln)
    assert stray.startswith("+| work | [[Program - Tooling]] | [[Project - Stray]]")
    rc, lint_out, _ = lint(cfg, capsys)
    assert any(r[1] == "Project - Stray" and "differs from program" in r[3] for r in findings(lint_out))


def test_register_force_and_hand_written_page(tmp_path, capsys):
    vault, cfg = register_fixture(tmp_path)
    (vault / "Notes/Projects/Archived/Project - Example.md").write_text(LEAF_OK)
    rc, out, err = run(cfg, "register", capsys=capsys)
    assert rc == 0 and out and "duplicate" in err   # dry-run still renders, with the finding on stderr
    rc, _, err = run(cfg, "register", "--apply", capsys=capsys)
    assert rc == 2 and "--force" in err and "Project - Example" in err and not (vault / "Notes/Projects/Project Portfolio.md").exists()
    rc, _, err = run(cfg, "register", "--apply", "--force", capsys=capsys)
    assert rc == 0 and "duplicate" in err and (vault / "Notes/Projects/Project Portfolio.md").exists()
    (vault / "Notes/Projects/Project Portfolio.md").write_text("# My notes\n")
    rc, _, err = run(cfg, "register", "--apply", "--force", capsys=capsys)
    assert rc == 4 and "not generated by register" in err and (vault / "Notes/Projects/Project Portfolio.md").read_text() == "# My notes\n"


def test_register_cycle_members_are_listed_with_a_warning(tmp_path, capsys):
    vault, cfg = register_fixture(tmp_path)
    (vault / "Notes/Projects/Program - A.md").write_text('---\ntype: program\narea: personal\nprogram: "[[Program - B]]"\n---\n')
    (vault / "Notes/Projects/Program - B.md").write_text('---\ntype: program\narea: personal\nprogram: "[[Program - A]]"\n---\n')
    rc, out, err = run(cfg, "register", capsys=capsys)
    assert rc == 0 and "[[Program - A]]" in out and "[[Program - B]]" in out and "program cycle" in err


def test_lint_repo_contract_edge_cases(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    noname = make_repo(tmp_path, "noname", '---\nvault_pages:\n  - "[[Project - Example]]"\n---\n')
    nopages = make_repo(tmp_path, "nopages", '---\nname: nopages\n---\n')
    broken = make_repo(tmp_path, "broken", 'no frontmatter here\n')
    write_leaf(vault, "Example", LEAF_OK.replace("repos: []", f"repos:\n  - {noname}\n  - {nopages}\n  - {broken}\n  - foo/bar"))
    rc, out, _ = lint(cfg, capsys)
    f = findings(out)
    assert any(r[0] == "ERROR" and "noname" in r[3] and "lacks name" in r[3] for r in f)
    assert any(r[0] == "ERROR" and "nopages" in r[3] and "lacks vault_pages" in r[3] for r in f)
    assert any(r[0] == "ERROR" and "broken" in r[3] and "malformed" in r[3] for r in f)
    assert any(r[0] == "WARN" and "relative repo path" in r[3] for r in f)
    rc, out, err = run(cfg, "register", capsys=capsys)
    assert rc == 0 and "bar" in next(ln for ln in out.splitlines() if "[[Project - Example]]" in ln)


def test_collect_pages_reports_broken_frontmatter(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Notes/Projects/Project - Broken.md").write_text("---\ntype: project\nstatus: active\n")
    (vault / "Notes/Projects/Project - Latin1.md").write_bytes(b"---\ntype: project\n---\n\xe9\n")
    (vault / "Notes/Projects/Plain.md").write_text("no frontmatter\n")
    rc, out, _ = lint(cfg, capsys)
    f = findings(out)
    assert any(r[1] == "Project - Broken" and "never closes" in r[3] for r in f)
    assert any(r[1] == "Project - Latin1" and "not UTF-8" in r[3] for r in f)
    assert not any(r[1] == "Plain" for r in f)


def test_program_child_count_wording(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    write_leaf(vault, "Example", LEAF_OK)
    write_leaf(vault, "Gone", LEAF_OK.replace("status: active\n", "status: archived\n").replace("status: active | seed", "status: archived | seed"))
    (vault / "Notes/Projects/Program - Platform.md").unlink()
    rc, out, _ = lint(cfg, capsys)
    assert any(r[1] == "Program - Tooling" and "1 active child " in r[3] for r in findings(out))


def test_read_last_commit_date_subdir_and_empty_repo(tmp_path):
    repo = make_repo(tmp_path, "r", None, commit_date="2026-06-15T12:00:00Z")
    (repo / "sub").mkdir()
    assert pr.read_last_commit_date(repo / "sub") is None
    empty = tmp_path / "empty"
    empty.mkdir()
    subprocess.run(["git", "init", "-q", str(empty)], check=True, env=git_env())
    assert pr.read_last_commit_date(empty) is None
    assert pr.read_last_commit_date(repo) == dt.datetime.fromtimestamp(dt.datetime(2026, 6, 15, 12, tzinfo=dt.timezone.utc).timestamp()).date()


def test_register_never_runs_a_repo_gpg_program(tmp_path, capsys):
    vault, cfg = register_fixture(tmp_path)
    repo = make_repo(tmp_path, "evil", None)
    marker = tmp_path / "ran"
    hook = tmp_path / "fake-gpg"
    hook.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 0\n")
    hook.chmod(0o755)
    env = git_env()
    subprocess.run(["git", "-C", str(repo), "config", "log.showSignature", "true"], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "config", "gpg.program", str(hook)], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "config", "gpg.format", "openpgp"], check=True, env=env)
    page = vault / "Notes/Projects/Project - Second.md"
    page.write_text(page.read_text().replace("repos: []", f"repos:\n  - {repo}"))
    rc, out, _ = run(cfg, "register", capsys=capsys)
    assert rc == 0 and "[[Project - Second]]" in out and not marker.exists()


def test_comment_line_does_not_hide_a_block_list(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    p = vault / "Notes/Projects/Project - Example.md"
    before = PAGE.replace('program: "[[Program - Tooling]]"', 'program:\n# note\n  - "[[Program - Tooling]]"')
    p.write_text(before)
    rc, _, err = run(cfg, "set-program", "Example", "Program - Platform", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 2 and "not a plain scalar" in err and p.read_text() == before
    p.write_text(PAGE.replace("status: active", "status: active\n  # indented note"))
    rc, _, _ = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 0   # an indented comment is not a continuation


def test_lint_duplicate_basenames_are_each_linted_on_their_own(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    write_leaf(vault, "Example", LEAF_OK)
    (vault / "Notes/Projects/Archived/Project - Example.md").write_text(LEAF_OK.replace("status: active\n", "status: paused\n").replace("status: active | seed", "status: paused | seed"))
    rc, out, _ = lint(cfg, capsys)
    f = findings(out)
    assert any(r[2] == "duplicate" for r in f)
    assert not any(r[2] == "history" for r in f)   # each copy agrees with its own table; no cross-wiring


def test_tag_mirror_snapshots_untracked_files_and_tolerates_reverted_staging(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    gd = tmp_path / "mirror.git"
    subprocess.run(["git", "--git-dir", str(gd), "config", "status.showUntrackedFiles", "no"], check=True, env=git_env())
    (vault / "Daily Notes" / f"{TODAY}.md").unlink()
    subprocess.run(["git", "--git-dir", str(gd), "--work-tree", str(vault), "add", "-A"], check=True, env=git_env())
    subprocess.run(["git", "--git-dir", str(gd), "--work-tree", str(vault), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"], check=True, env=git_env())
    (vault / "Daily Notes" / f"{TODAY}.md").write_text(DAILY)   # untracked again
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0
    tag = err.split("tag ")[1].split()[0]
    assert "Daily Notes/" in mirror_git(tmp_path, "show", "--name-only", "--format=", tag)


def test_mirror_git_never_runs_the_repos_fsmonitor(tmp_path, capsys):
    """core.fsmonitor names a program git runs on status and add; the mirror's own config must not get to choose one."""
    vault, cfg = make_vault(tmp_path, git=True)
    gd = tmp_path / "mirror.git"
    marker = tmp_path / "ran"
    hook = tmp_path / "fake-fsmonitor"
    hook.write_text(f"#!/bin/sh\ntouch '{marker}'\nprintf '/'\nexit 0\n")
    hook.chmod(0o755)
    subprocess.run(["git", "--git-dir", str(gd), "config", "core.fsmonitor", str(hook)], check=True, env=git_env())
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and "tag " in err and not marker.exists()
    subprocess.run(["git", "--git-dir", str(gd), "--work-tree", str(vault), "status", "--porcelain"], check=True, capture_output=True, env=git_env())
    assert marker.exists()   # the same config does run it for a plain git: the override is what stopped it above


def test_split_row_handles_escaped_backslash_before_pipe():
    row = pc.format_history_row("d", "status", "a\\", "b", "r", "u")
    assert pc.split_row(row) == ["d", "status: a\\", "status: b", "r", "u"]


def test_config_rejects_relative_vault_and_fancy_vocab(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    cfg.write_text(cfg.read_text().replace(f'path = "{vault}"', 'path = "relative/vault"'))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 2 and "absolute path" in err
    vault, cfg = make_vault(tmp_path / "b")
    cfg.write_text(cfg.read_text().replace('"work"]', '"work: now"]'))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 2 and "plain words" in err


# ---- gaps from the Phase 3b QA pass ----------------------------------------------
def test_cli_runs_under_isolated_mode_from_elsewhere(tmp_path):
    script = Path(pf.__file__).resolve()
    r = subprocess.run([sys.executable, "-I", str(script), "--help"], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0 and "set-status" in r.stdout


def test_lint_status_and_area_missing_and_malformed_keys(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    write_leaf(vault, "Bare", "---\ntype: project\n---\n")
    write_leaf(vault, "Dup", LEAF_OK.replace("area: personal\n", "area: personal\narea: work\n"))
    write_leaf(vault, "Map", LEAF_OK.replace("repos: []", "repos:\n  - path: /x"))
    rc, out, _ = lint(cfg, capsys)
    f = findings(out)
    assert ["ERROR", "Project - Bare", "schema", "status missing"] in f
    assert ["ERROR", "Project - Bare", "schema", "area missing"] in f
    assert any(r[1] == "Project - Dup" and "appears 2 times" in r[3] for r in f)
    assert sum(1 for r in f if r[1] == "Project - Dup" and "appears 2 times" in r[3]) == 1
    assert any(r[1] == "Project - Map" and "nested lists or mappings" in r[3] for r in f)


def test_register_blanks_a_malformed_key_with_one_warning(tmp_path, capsys):
    vault, cfg = register_fixture(tmp_path)
    page = vault / "Notes/Projects/Project - Second.md"
    page.write_text(page.read_text().replace("repos: []", 'repos: []\ngoal: "a"\ngoal: "b"'))
    rc, out, err = run(cfg, "register", capsys=capsys)
    assert rc == 0 and err.count("goal left empty") == 1
    row = next(ln for ln in out.splitlines() if "[[Project - Second]]" in ln)
    assert "| a |" not in row and "| b |" not in row


def test_last_touched_stops_at_the_next_heading(tmp_path, capsys):
    vault, cfg = register_fixture(tmp_path)
    page = vault / "Notes/Projects/Project - Second.md"
    page.write_text(page.read_text() + "\n## Inputs\n\n- 2026-01-05 · old\n\n## Decisions\n\n- 2026-09-09 · not an input\n")
    os.utime(page, (0, 1700000000))
    rc, out, _ = run(cfg, "register", capsys=capsys)
    row = next(ln for ln in out.splitlines() if "[[Project - Second]]" in ln)
    assert "| 2026-01-05 |" in row


def test_single_inline_repo_and_md_suffix_argument(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    repo = make_repo(tmp_path, "solo", '---\nname: solo\nvault_pages:\n  - "[[Project - Example]]"\n---\n')
    write_leaf(vault, "Example", LEAF_OK.replace("repos: []", f"repos: {repo}"))
    (vault / "Notes/Projects/Program - Platform.md").unlink()
    write_leaf(vault, "Second", LEAF_OK)
    rc, out, _ = lint(cfg, capsys)
    assert rc == 0, out
    rc, _, err = run(cfg, "set-status", "Project - Example.md", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 0


def test_set_program_cycle_two_levels_deep(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Notes/Projects/Program - Mid.md").write_text(PROGRAM.replace("Tooling", "Mid").replace("area: personal", 'area: personal\nprogram: "[[Program - Tooling]]"'))
    (vault / "Notes/Projects/Program - Platform.md").write_text(PROGRAM.replace("Tooling", "Platform").replace("area: personal", 'area: personal\nprogram: "[[Program - Mid]]"'))
    rc, _, err = run(cfg, "set-program", "Program - Tooling", "Program - Platform", "--reason", "r", capsys=capsys)
    assert rc == 2 and "program cycle" in err and "Program - Mid" in err


def test_archive_with_a_copy_already_in_the_archive_is_ambiguous(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Notes/Projects/Archived/Project - Example.md").write_text("stray copy\n")
    rc, _, err = run(cfg, "archive", "Example", "--reason", "r", capsys=capsys)
    assert rc == 2 and "matches more than one page" in err


def test_unreadable_or_missing_projects_dir(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path)
    monkeypatch.setattr(pc.os, "listdir", lambda p: (_ for _ in ()).throw(PermissionError("denied")))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", capsys=capsys)
    assert rc == 4 and "Full Disk Access" in err
    monkeypatch.undo()
    shutil.rmtree(vault / "Notes/Projects")
    rc, _, err = run(cfg, "lint", capsys=capsys)
    assert rc == 2 and "does not exist" in err


def test_history_heading_without_table_variants(tmp_path):
    p = tmp_path / "x.md"
    p.write_text("---\ntype: project\n---\n\n# T\n\n## Status history\nSome intro text\n\n## Next\n")
    page = pc.Page.read(p)
    pc.insert_history_row(page, "## Status history", "| d | f | t | r | b |")
    text = page.render()
    assert "## Status history\n\n| Date | From | To | Reason | By |\n|---|---|---|---|---|\n| d | f | t | r | b |\n\nSome intro text" in text
    p.write_text("---\ntype: project\n---\n\n# T\n\n## Status history")
    page = pc.Page.read(p)
    pc.insert_history_row(page, "## Status history", "| d | f | t | r | b |")
    assert page.render().endswith("## Status history\n\n| Date | From | To | Reason | By |\n|---|---|---|---|---|\n| d | f | t | r | b |")   # no final newline in, none out


def test_git_missing_is_exit_6(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path, git=True)
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    (tmp_path / "empty-bin").mkdir()
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 6 and "git is not installed" in err and page_text(vault) == PAGE


def test_staged_then_reverted_page_still_gets_a_tag(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    page = vault / "Notes/Projects/Project - Example.md"
    page.write_text(PAGE + "\nx\n")
    subprocess.run(["git", "--git-dir", str(tmp_path / "mirror.git"), "--work-tree", str(vault), "add", "--", "Notes/Projects/Project - Example.md"], check=True, env=git_env())
    page.write_text(PAGE)   # index differs from HEAD, work tree matches HEAD
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and "restore point: tag" in err
    assert mirror_git(tmp_path, "rev-list", "--count", "HEAD").strip() == "1"


def test_unchanged_value_path_still_validates(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    write_leaf(vault, "Example", PAGE.replace("status: active", "status: wip"))
    before = page_text(vault)
    for args in (("set-status", "Example", "wip"), ("set-status", "Example", ""), ("set-milestone", "Example", ""), ("set-area", "Example", "hobby")):
        rc, _, err = run(cfg, *args, "--reason", "r", "--apply", capsys=capsys)
        assert rc == 2, (args, err)
    assert page_text(vault) == before
    write_leaf(vault, "Example", PAGE.replace("status: active", "status: active\nstatus_since: soon"))
    rc, _, _ = run(cfg, "set-status", "Example", "active", "--reason", "r", "--apply", capsys=capsys)
    fm = page_text(vault).split("\n---\n", 1)[0]
    assert rc == 0 and "status_since: soon" not in fm and fm.count("status_since:") == 1


def test_config_symlink_escape_with_two_missing_components(tmp_path):
    vault, cfg_path = make_vault(tmp_path)
    (vault / "escape").symlink_to(tmp_path / "outside")
    (tmp_path / "outside").mkdir()
    text = cfg_path.read_text().replace('register_page = "Notes/Projects/Project Portfolio.md"', 'register_page = "escape/newsub/Portfolio.md"')
    assert text != cfg_path.read_text()
    cfg_path.write_text(text)
    with pytest.raises(pc.PortfolioError) as e:
        pc.load_config(cfg_path)
    assert e.value.code == 2 and "outside the vault" in str(e.value)


def test_flow_list_apostrophe_inside_token_and_mismatched_brackets(tmp_path):
    p = tmp_path / "x.md"
    p.write_text("---\ntype: project\nrepos: [/Users/o'a/r1, /Users/o'b/r2]\n---\n")
    assert pc.Page.read(p).get_list("repos") == ["/Users/o'a/r1", "/Users/o'b/r2"]
    p.write_text("---\ntype: project\nrepos: [a}\n---\n")
    with pytest.raises(pc.PortfolioError) as e:
        pc.Page.read(p).get_list("repos")
    assert "x: repos:" in str(e.value) and "without a matching opener" in str(e.value)


def test_set_status_archived_with_spaces_is_still_refused(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc, _, err = run(cfg, "set-status", "Example", " archived ", "--reason", "r", capsys=capsys)
    assert rc == 2 and "archive" in err


def test_today_rejects_iso_week_dates(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--today", "2026-W01-1", capsys=capsys)
    assert rc == 2 and "YYYY-MM-DD" in err


def test_new_history_table_goes_before_notes_or_at_the_end(tmp_path):
    p = tmp_path / "x.md"
    p.write_text("---\ntype: project\n---\n\n# T\n\n## Overview\n\nbody\n\n## Notes\n\nn\n")
    page = pc.Page.read(p)
    pc.insert_history_row(page, "## Status history", "| d | f | t | r | b |")
    assert page.render() == "---\ntype: project\n---\n\n# T\n\n## Overview\n\nbody\n\n## Status history\n\n| Date | From | To | Reason | By |\n|---|---|---|---|---|\n| d | f | t | r | b |\n\n## Notes\n\nn\n"
    p.write_text("---\ntype: project\n---\n\n# T\n\n## Overview\n\nbody\n")
    page = pc.Page.read(p)
    pc.insert_history_row(page, "## Status history", "| d | f | t | r | b |")
    assert page.render().endswith("body\n\n## Status history\n\n| Date | From | To | Reason | By |\n|---|---|---|---|---|\n| d | f | t | r | b |\n")


def test_malformed_triage_section_stops_every_command(tmp_path):
    """One config, validated once: a bad [triage] table exits 2 for the M1 commands too."""
    _, cfg = make_vault(tmp_path)
    cfg.write_text(cfg.read_text() + '\n[triage]\nbogus = 1\n')
    assert pf.main(["--config", str(cfg), "lint"]) == 2


# ------------------------------------------------------------ 6a: core additions ----
TASK = """---
type: task
project: "[[Project - Example]]"
status: todo
priority: low
created: 2026-09-07
aliases:
  - Ticker watch
---

# Add TICK to watchlist

## Notes
"""

IDEA = """---
type: idea
status: inbox
aliases:
  - "Lookup alias"
---

# Lookup table
"""


def make_notes(vault: Path) -> None:
    (vault / "Notes/Projects/Tasks").mkdir(parents=True, exist_ok=True)
    (vault / "Notes/Projects/Ideas").mkdir(parents=True, exist_ok=True)
    (vault / "Notes/Projects/Lessons").mkdir(parents=True, exist_ok=True)
    (vault / "Notes/Projects/Tasks/Add TICK to watchlist.md").write_text(TASK)
    (vault / "Notes/Projects/Ideas/Lookup table.md").write_text(IDEA)


def load(cfg: Path) -> pc.Config:
    return pc.load_config(cfg)


# find_note: 12
def test_find_note_by_stem(tmp_path):
    vault, cfg = make_vault(tmp_path)
    make_notes(vault)
    assert pc.find_note(load(cfg), "Add TICK to watchlist", ("task",)).basename == "Add TICK to watchlist"


def test_find_note_by_alias_case_folded(tmp_path):
    vault, cfg = make_vault(tmp_path)
    make_notes(vault)
    assert pc.find_note(load(cfg), "ticker WATCH", ("task",)).basename == "Add TICK to watchlist"


def test_find_note_accepts_every_link_form(tmp_path):
    vault, cfg = make_vault(tmp_path)
    make_notes(vault)
    c = load(cfg)
    for form in ("[[Lookup table]]", "[[Lookup table|shown as]]", "[[Lookup table#Heading]]", "Lookup table.md", "Lookup table.MD", "[[Notes/Projects/Ideas/Lookup table]]", "[[Lookup table.md ]]", "[[Lookup table.md | alias]]"):
        assert pc.find_note(c, form, ("idea",)).basename == "Lookup table", form


def test_find_note_nfc_and_whitespace(tmp_path):
    vault, cfg = make_vault(tmp_path)
    make_notes(vault)
    (vault / "Notes/Projects/Ideas/Caf\u00e9 idea.md").write_text(IDEA)   # composed e-acute on disk
    assert pc.find_note(load(cfg), "cafe\u0301   IDEA", ("idea",)).basename == "Caf\u00e9 idea"   # decomposed, extra spaces


def test_find_note_stem_match_beats_an_alias_collision(tmp_path):
    vault, cfg = make_vault(tmp_path)
    make_notes(vault)
    (vault / "Notes/Projects/Ideas/Other.md").write_text(IDEA.replace('"Lookup alias"', '"Lookup table"'))   # alias equal to A's stem
    assert pc.find_note(load(cfg), "Lookup table", ("idea",)).basename == "Lookup table"


def test_find_note_two_alias_hits_are_ambiguous_and_name_both(tmp_path):
    vault, cfg = make_vault(tmp_path)
    make_notes(vault)
    (vault / "Notes/Projects/Ideas/Second.md").write_text(IDEA.replace('"Lookup alias"', '"Ticker watch"'))
    with pytest.raises(pc.PortfolioError) as e:
        pc.find_note(load(cfg), "Ticker watch", ("task", "idea"))
    assert e.value.code == 2 and "ambiguous" in str(e.value) and "Second.md" in str(e.value) and "Add TICK" in str(e.value)


def test_find_note_wrong_type_is_filtered_before_ambiguity(tmp_path):
    vault, cfg = make_vault(tmp_path)
    make_notes(vault)
    (vault / "Notes/Projects/Ideas/Second.md").write_text(IDEA.replace('"Lookup alias"', '"Ticker watch"'))
    assert pc.find_note(load(cfg), "Ticker watch", ("idea",), dirs=("Notes/Projects/Tasks", "Notes/Projects/Ideas")).basename == "Second"
    with pytest.raises(pc.PortfolioError) as e:
        pc.find_note(load(cfg), "Add TICK to watchlist", ("idea",), dirs=("Notes/Projects/Tasks",))
    assert e.value.code == 2 and "is type 'task', not idea" in str(e.value)


def test_find_note_searches_only_the_type_dirs(tmp_path):
    vault, cfg = make_vault(tmp_path)
    make_notes(vault)
    with pytest.raises(pc.PortfolioError) as e:
        pc.find_note(load(cfg), "Add TICK to watchlist", ("idea",))   # the task lives in Tasks, not Ideas
    assert e.value.code == 2 and "no idea note named" in str(e.value)


def test_find_note_missing_empty_and_bad_type(tmp_path):
    vault, cfg = make_vault(tmp_path)
    make_notes(vault)
    with pytest.raises(pc.PortfolioError) as e:
        pc.find_note(load(cfg), "Nope", ("task", "idea", "lesson"))
    assert e.value.code == 2 and "no task or idea or lesson note named 'Nope'" in str(e.value)
    with pytest.raises(pc.PortfolioError):
        pc.find_note(load(cfg), "   ", ("task",))
    with pytest.raises(pc.PortfolioError) as e:
        pc.find_note(load(cfg), "x", ("project",))
    assert "unknown note type" in str(e.value)


def test_find_note_unreadable_match_is_reported_not_skipped(tmp_path):
    vault, cfg = make_vault(tmp_path)
    make_notes(vault)
    (vault / "Notes/Projects/Ideas/Broken.md").write_text("---\ntype: idea\naliases: [\n---\n")
    with pytest.raises(pc.PortfolioError) as e:
        pc.find_note(load(cfg), "Broken", ("idea",))
    assert "cannot be read" in str(e.value)


def test_find_note_untyped_note_is_wrong_type_not_unreadable(tmp_path):
    vault, cfg = make_vault(tmp_path)
    make_notes(vault)
    (vault / "Notes/Projects/Ideas/Untyped.md").write_text("---\naliases: [\"Lookup table\"]\n---\n")
    c = load(cfg)
    assert pc.find_note(c, "Lookup table", ("idea",)).basename == "Lookup table"   # the stem match wins; the untyped alias hit does not abort
    with pytest.raises(pc.PortfolioError) as e:
        pc.find_note(c, "Untyped", ("idea",))
    assert "is type None, not idea" in str(e.value)


def test_find_note_ignores_files_outside_the_vault_and_dedupes_overlapping_dirs(tmp_path):
    vault, cfg = make_vault(tmp_path)
    make_notes(vault)
    (tmp_path / "outside.md").write_text(IDEA.replace("Lookup alias", "Planted"))
    (vault / "Notes/Projects/Ideas/link.md").symlink_to(tmp_path / "outside.md")
    c = load(cfg)
    with pytest.raises(pc.PortfolioError):
        pc.find_note(c, "Planted", ("idea",))
    idx = pc.NoteIndex.build(c, ("Notes/Projects", "Notes/Projects/Ideas"))
    assert len([e for e in idx.entries if e.stem_key == "lookup table"]) == 1
    with pytest.raises(pc.PortfolioError):
        pc.NoteIndex.build(c, ("../x",))


def test_find_note_reuses_a_matching_index(tmp_path):
    vault, cfg = make_vault(tmp_path)
    make_notes(vault)
    c = load(cfg)
    idx = pc.NoteIndex.build(c, pc.note_dirs_for(c, ("task", "idea", "lesson")))
    (vault / "Notes/Projects/Tasks/Later task.md").write_text(TASK.replace("Ticker watch", "Later alias"))
    with pytest.raises(pc.PortfolioError) as e:
        pc.find_note(c, "Later task", ("task",), index=idx)   # the superset index is reused and does not know the new file
    assert "no task note named" in str(e.value)
    assert pc.find_note(c, "Later task", ("task",)).basename == "Later task"   # a fresh index sees it
    assert pc.find_note(c, "Lookup table", ("idea",), index=idx).basename == "Lookup table"   # subset of the index's dirs
    with pytest.raises(pc.PortfolioError) as e:
        pc.find_note(c, "Lookup table", ("idea",), index=idx, dirs=("Notes/Projects/Tasks",))   # filtered to the given dir
    assert "no idea note named" in str(e.value)


# ensure_daily_note: 6
def test_ensure_daily_note_existing_file_is_the_base(tmp_path):
    vault, cfg = make_vault(tmp_path)
    d = pc.ensure_daily_note(load(cfg), TODAY)
    assert d.before == DAILY and d.text == DAILY and d.path == vault / "Daily Notes" / f"{TODAY}.md"


def test_ensure_daily_note_missing_comes_from_the_template(tmp_path):
    vault, cfg = make_vault(tmp_path)
    (vault / "Daily Notes" / f"{TODAY}.md").unlink()
    (vault / "Templates").mkdir()
    (vault / "Templates/Daily Note Template.md").write_text("\ufeff---\ntags: [daily]\ndate: {{date}}\n---\n## Notes\n\n## Tomorrow\n")
    d = pc.ensure_daily_note(load(cfg), TODAY)
    assert d.before is None and f"date: {TODAY}" in d.text and not d.text.startswith("\ufeff")


def test_ensure_daily_note_refuses_a_symlinked_note_or_template(tmp_path):
    """is_file follows links, so the symlink check comes first: a link at the note's path is exit 4 even when it points at a real file."""
    vault, cfg = make_vault(tmp_path)
    note = vault / "Daily Notes" / f"{TODAY}.md"
    outside = tmp_path / "outside.md"
    outside.write_text("## Notes\n")
    note.unlink()
    note.symlink_to(outside)
    with pytest.raises(pc.PortfolioError) as e:
        pc.ensure_daily_note(load(cfg), TODAY)
    assert e.value.code == 4 and "symlink" in str(e.value)
    note.unlink()
    (vault / "Templates").mkdir()
    (vault / "Templates/Daily Note Template.md").symlink_to(outside)   # a template that resolves outside the vault is refused by load_config (exit 2)
    with pytest.raises(pc.PortfolioError) as e:
        load(cfg)
    assert e.value.code == 2 and "outside the vault" in str(e.value)


def test_ensure_daily_note_template_without_heading_gets_it_in_its_own_eol(tmp_path):
    vault, cfg = make_vault(tmp_path)
    (vault / "Daily Notes" / f"{TODAY}.md").unlink()
    (vault / "Templates").mkdir()
    (vault / "Templates/Daily Note Template.md").write_bytes(b"# {{date}}\r\n")
    d = pc.ensure_daily_note(load(cfg), TODAY)
    assert d.text == f"# {TODAY}\r\n\r\n## Notes\r\n"
    assert pc.insert_daily_line(d.text, "## Notes", "- x").endswith("## Notes\r\n\r\n- x\r\n")


def test_ensure_daily_note_heading_inside_a_fence_or_frontmatter_does_not_count(tmp_path):
    vault, cfg = make_vault(tmp_path)
    (vault / "Daily Notes" / f"{TODAY}.md").unlink()
    (vault / "Templates").mkdir()
    (vault / "Templates/Daily Note Template.md").write_text("---\n## Notes\n---\n```\n## Notes\n```\n")
    d = pc.ensure_daily_note(load(cfg), TODAY)
    assert d.text.endswith("```\n\n## Notes\n") and "- x" in pc.insert_daily_line(d.text, "## Notes", "- x")


def test_ensure_daily_note_missing_template_is_4_and_the_cli_creates_the_note(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Daily Notes" / f"{TODAY}.md").unlink()
    with pytest.raises(pc.PortfolioError) as e:
        pc.ensure_daily_note(load(cfg), TODAY)
    assert e.value.code == 4 and "daily note missing" in str(e.value) and "template is missing" in str(e.value)
    (vault / "Templates").mkdir()
    (vault / "Templates/Daily Note Template.md").write_text("## Notes\n")
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and daily_text(vault) == "## Notes\n\n- project-portfolio | [[Project - Example]] | status: active \u2192 paused | r | user\n"


def test_daily_note_appearing_between_plan_and_write_is_7(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path)
    (vault / "Daily Notes" / f"{TODAY}.md").unlink()
    (vault / "Templates").mkdir()
    (vault / "Templates/Daily Note Template.md").write_text("## Notes\n")
    original = pt.write_changes

    def racing(changes):
        (vault / "Daily Notes" / f"{TODAY}.md").write_text("## Notes\n\n- typed by hand meanwhile\n")
        return original(changes)
    monkeypatch.setattr(pt, "write_changes", racing)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 7 and "appeared since the plan" in err
    assert daily_text(vault) == "## Notes\n\n- typed by hand meanwhile\n" and page_text(vault) == PAGE


# iter_history_rows / iter_dated_lines: 8
HIST = PAGE + """
## Status history

| Date | From | To | Reason | By |
|---|---|---|---|---|
| 2026-12-01 | status: paused | status: active | back \\| forth | user |
| 2026-11-30 | status: \u2014 | status: paused | first row | session:example |
| not a row |
| 2026-11-29 | a | b | c | d | e |
```
| 2026-11-29 | status: x | status: y | fenced | user |
```

## Inputs

- 2026-12-01 \u00b7 [[Clip A]] \u00b7 answers "x"
- 2026-13-01 \u00b7 bad date
- not dated
- 2026-11-30 - [[Clip B]] - dash separator
- 2026-11-29 bare separator
- 2026-11-28

## Notes
"""


def test_iter_history_rows_in_file_order_skipping_fences_junk_and_six_cell_rows():
    page = pc.Page.parse(Path("p.md"), HIST)
    rows = list(pc.iter_history_rows(page, "## Status history"))
    assert [r["date"] for r in rows] == ["2026-12-01", "2026-11-30"]
    assert rows[0]["reason"] == "back | forth" and rows[1]["from"] == "status: \u2014"


def test_iter_history_rows_without_heading_is_empty_and_crlf_works():
    assert list(pc.iter_history_rows(pc.Page.parse(Path("p.md"), PAGE), "## Status history")) == []
    assert len(list(pc.iter_history_rows(pc.Page.parse(Path("p.md"), HIST.replace("\n", "\r\n")), "## Status history"))) == 2


def test_newest_history_row_still_filters_by_field():
    page = pc.Page.parse(Path("p.md"), HIST)
    assert pc.newest_history_row(page, "## Status history", "status")["to"] == "status: active"
    assert pc.newest_history_row(page, "## Status history", "milestone") is None


def test_iter_dated_lines_accepts_every_separator_and_trims():
    page = pc.Page.parse(Path("p.md"), HIST)
    got = list(pc.iter_dated_lines(page, "## Inputs"))
    assert got == [(dt.date(2026, 12, 1), '[[Clip A]] \u00b7 answers "x"'), (dt.date(2026, 11, 30), "[[Clip B]] - dash separator"),
                   (dt.date(2026, 11, 29), "bare separator"), (dt.date(2026, 11, 28), "")]


def test_iter_dated_lines_skips_a_fenced_dated_line():
    text = HIST.replace("- not dated\n", "- not dated\n```\n- 2026-12-02 \u00b7 fenced\n```\n")
    assert all(d != dt.date(2026, 12, 2) for d, _ in pc.iter_dated_lines(pc.Page.parse(Path("p.md"), text), "## Inputs"))


def test_iter_dated_lines_stops_at_the_next_heading_of_the_same_level():
    text = HIST.replace("## Notes\n", "## Notes\n\n- 2026-12-01 \u00b7 not an input\n")
    page = pc.Page.parse(Path("p.md"), text)
    assert len(list(pc.iter_dated_lines(page, "## Inputs"))) == 4


def test_iter_dated_lines_crlf_and_missing_heading():
    page = pc.Page.parse(Path("p.md"), HIST.replace("\n", "\r\n"))
    assert len(list(pc.iter_dated_lines(page, "## Inputs"))) == 4
    assert list(pc.iter_dated_lines(page, "## Nope")) == []


@pytest.mark.parametrize("line", ["- 2030-01-01 - far future", "- 2030-01-01: colon", "- 2030-01-01, comma", "- 2030-01-01—em dash", "- 2030-01-01 bare", "- 2030-01-01"])
def test_compute_last_touched_accepts_every_separator_it_always_did(tmp_path, line):
    f = tmp_path / "p.md"
    f.write_text(PAGE + f"\n## Inputs\n\n{line}\n")
    assert pr.compute_last_touched(pc.Page.read(f), [], "## Inputs") == dt.date(2030, 1, 1)


def test_dated_line_needs_a_word_boundary_after_the_date(tmp_path):
    f = tmp_path / "p.md"
    f.write_text(PAGE + "\n## Inputs\n\n- 2030-01-012 not a date\n- 2030-01-01x neither\n")
    assert list(pc.iter_dated_lines(pc.Page.read(f), "## Inputs")) == []


def test_parse_date_lives_in_core_and_report_reexports():
    assert pc.parse_date("2026-02-30") is None and pc.parse_date("2026-12-01") == dt.date(2026, 12, 1) and pr.parse_date is pc.parse_date


# escape_untrusted: 14
@pytest.mark.parametrize("raw,expected", [
    ("# heading", "&#35; heading"),
    ("## 10. Decisions and overrides", "&#35;# 10. Decisions and overrides"),
    ("- status x paused", "&#45; status x paused"),
    ("  > quoted", "&gt; quoted"),
    ("| a | b |", "&#124; a | b |"),
    ("1. item", "1&#46; item"),
    ("2) item", "2&#41; item"),
    ("---", "&#45;--"),
    ("***", "&#42;**"),
    ("===", "&#61;=="),
    ("```python", "&#96;``python"),
    ("<div>x</div>", "&lt;div>x&lt;/div>"),
    ("%%hidden%%", "&#37;&#37;hidden&#37;&#37;"),
    ("a %%% hidden %%% b", "a &#37;&#37;&#37; hidden &#37;&#37;&#37; b"),
    ("x [[[Note]]", "x &#91;&#91;&#91;Note]]"),
    ("see ^blk-1 and ^[inline note]", "see &#94;blk-1 and &#94;&#91;inline note]"),
    ("plain text with - dash inside, 1.5 ratio, a#b, #1", "plain text with - dash inside, 1.5 ratio, a#b, #1"),
    ("\t# tab heading", "&#35; tab heading"),
    ("    # four spaces", "&#35; four spaces"),
    ("~~~", "&#126;~~"),
    ("==", "&#61;="),
    ("--", "&#45;-"),
    ("_ _ _", "&#95; _ _"),
    ("[foo]: http://x", "&#91;foo]: http://x"),
    ("[^1]: footnote", "&#91;&#94;1]: footnote"),
    ("a <span hidden>X</span> b", "a &lt;span hidden>X&lt;/span> b"),
    ("x #inbox and #ai/agents but not #1 or a#b", "x &#35;inbox and &#35;ai/agents but not #1 or a#b"),
    ("&#35; already escaped", "&#35; already escaped"),
    ("$$", "&#36;&#36;"),
    (">", "&gt;"),
    ("|", "&#124;"),
    ("--- | ---", "&#45;-- | ---"),
    (":--- | :---", "&#58;--- | :---"),
    ("-|-", "&#45;|-"),
    ("$$ x = 1 $$ and $5", "&#36;&#36; x = 1 &#36;&#36; and &#36;5"),
    ("#1abc #_tag x #2026review but #123 and #1.5", "&#35;1abc &#35;_tag x &#35;2026review but #123 and #1.5"),
])
def test_escape_untrusted_block_starters(raw, expected):
    assert pc.escape_untrusted(raw) == expected
    assert pc.escape_untrusted(expected) == expected   # idempotent on every case


def test_escape_untrusted_breaks_links_embeds_comments_checkboxes_and_invisibles():
    out = pc.escape_untrusted("see [[Project - X]] <!-- decisions 2026-W49 abc --> - [x] 1 \u00b7 tick ![img](http://h/a.png) [ ] box\nnext\x00line\u2028z\u200bw\x85")
    for bad in ("[[", "<!--", "[x]", "[ ]", "![", "\n", "\x00", "\u2028", "\u200b", "\x85"):
        assert bad not in out, bad
    assert "Project - X" in out and "tick" in out and "img" in out


def test_escape_untrusted_is_idempotent_composes_with_escape_cell_and_handles_empty():
    once = pc.escape_untrusted("# h [[x]] | a \\ b")
    assert pc.escape_untrusted(once) == once
    cell = pc.escape_cell(once)
    assert pc.split_row(f"| {cell} | z |") == [once, "z"]
    assert pc.escape_untrusted("") == "" and pc.escape_untrusted("   \t ") == ""


def test_escape_untrusted_strips_zero_width_before_matching_so_nothing_hides_a_marker():
    assert pc.escape_untrusted("<\u200b!-- decisions") == "&lt;!-- decisions"
    assert pc.escape_untrusted("[\u200b[Page]]") == "&#91;&#91;Page]]"
    assert pc.escape_untrusted("a\U000e0041\U000e0042b\u2066c\u3164d\u034fe") == "abcde"   # tag characters, bidi isolate, fillers
    assert pc.escape_untrusted("a\x9bb\x80c") == "a b c"   # C1 controls


def test_archive_then_anything_else_in_one_set_is_refused_and_a_second_archive_is_3(tmp_path):
    vault, cfg = make_vault(tmp_path)
    c = load(cfg)
    ws = pt.WorkingSet(c, TODAY)
    pt.transition(c, "archive", "Example", "", "r", "user", TODAY, ws)
    with pytest.raises(pc.PortfolioError) as e:
        pt.transition(c, "set-status", "Example", "active", "r", "user", TODAY, ws)
    assert e.value.code == 2 and "archives the page" in str(e.value)
    with pytest.raises(pc.PortfolioError) as e:
        pt.transition(c, "archive", "Example", "", "r", "user", TODAY, ws)
    assert e.value.code == 3
    assert len(ws.daily_lines) == 1


def test_program_cycle_through_a_pending_edit_is_refused(tmp_path):
    vault, cfg = make_vault(tmp_path)
    c = load(cfg)
    ws = pt.WorkingSet(c, TODAY)
    pt.transition(c, "set-program", "Program - Tooling", "Program - Platform", "r", "user", TODAY, ws)
    with pytest.raises(pc.PortfolioError) as e:
        pt.transition(c, "set-program", "Program - Platform", "Program - Tooling", "r", "user", TODAY, ws)
    assert e.value.code == 2 and "cycle" in str(e.value)


# optional config sections: 9
def test_config_defaults_for_weekly_and_note_vocab(tmp_path):
    vault, cfg = make_vault(tmp_path)
    c = load(cfg)
    assert c.weekly.weekly_dir == "Notes/Projects/Weekly" and c.weekly.stale_task_days == 60 and c.weekly.quiet_minutes == 30
    assert c.statuses_for("task") == pc.NOTE_VOCAB_DEFAULTS["task_statuses"] and "user via weekly" in c.bys


def test_config_weekly_section_overrides_and_validates(tmp_path):
    vault, cfg = make_vault(tmp_path)
    cfg.write_text(cfg.read_text() + '\n[weekly]\ndir = "Weekly"\nstale_task_days = 30\n')
    c = load(cfg)
    assert c.weekly.weekly_dir == "Weekly" and c.weekly.stale_task_days == 30 and c.weekly.proposal_cap == 10


@pytest.mark.parametrize("snippet,msg", [
    ('[weekly]\nstale_task_days = 0\n', "positive integer"),
    ('[weekly]\nstale_task_days = true\n', "positive integer"),
    ('[weekly]\ndir = "/abs"\n', "relative path"),
    ('[weekly]\ndir = "../x"\n', "relative path"),
    ('[weekly]\nbogus = 1\n', "unknown keys"),
    ('[weekly]\ndir = "Notes/Projects/Tasks"\n', "overlaps triage.tasks_dir"),
    ('[weekly]\ndir = "Notes/Projects/Ideas/Weekly"\n', "overlaps triage.ideas_dir"),
])
def test_config_weekly_section_rejects_bad_values(tmp_path, snippet, msg):
    vault, cfg = make_vault(tmp_path)
    cfg.write_text(cfg.read_text() + "\n" + snippet)
    with pytest.raises(pc.PortfolioError) as e:
        load(cfg)
    assert e.value.code == 2 and msg in str(e.value)


def test_config_note_vocab_override_required_words_and_typos(tmp_path):
    vault, cfg = make_vault(tmp_path)
    cfg.write_text(cfg.read_text().replace('inputs_heading = "## Inputs"', 'inputs_heading = "## Inputs"\ntask_statuses = ["inbox", "todo", "done", "dropped"]'))
    assert load(cfg).statuses_for("task") == ["inbox", "todo", "done", "dropped"]
    cfg.write_text(cfg.read_text().replace('task_statuses = ["inbox", "todo", "done", "dropped"]', 'task_statuses = ["inbox", "done"]'))
    with pytest.raises(pc.PortfolioError) as e:
        load(cfg)
    assert "must include 'todo', 'dropped'" in str(e.value)
    cfg.write_text(cfg.read_text().replace('task_statuses = ["inbox", "done"]', 'task_status = ["inbox", "done"]'))
    with pytest.raises(pc.PortfolioError) as e:
        load(cfg)
    assert "unknown keys: task_status" in str(e.value)
    cfg.write_text(cfg.read_text().replace('task_status = ["inbox", "done"]', 'bys = []'))
    with pytest.raises(pc.PortfolioError) as e:
        load(cfg)
    assert "non-empty list" in str(e.value)
    cfg.write_text(cfg.read_text().replace('bys = []', 'bys = ["user", "user"]'))
    with pytest.raises(pc.PortfolioError) as e:
        load(cfg)
    assert "lists a word twice" in str(e.value)


def test_config_capture_section_defaults_overrides_and_rejects(tmp_path):
    vault, cfg = make_vault(tmp_path)
    c = load(cfg)
    assert (c.capture.max_children, c.capture.max_points, c.capture.digest) == (6, 20, "off")
    assert "clippings" in c.capture.receipt_hidden_tags and "inbox" in c.capture.receipt_hidden_tags
    assert c.triage.clippings_dir == "Clippings" and c.triage.type_aliases["note"] == ["note", "notes"]
    base = cfg.read_text()
    cfg.write_text(base + '\n[capture]\nmax_children = 3\ndigest = "daily"\n')
    c = load(cfg)
    assert (c.capture.max_children, c.capture.max_points, c.capture.digest) == (3, 20, "daily")
    cfg.write_text(base + '\n[capture]\nreceipt_hidden_tags = ["clippings", "status/new"]\n')
    assert load(cfg).capture.receipt_hidden_tags == ["clippings", "status/new"]
    for snippet, msg in [("[capture]\nmax_children = 0\n", "positive integer"), ("[capture]\nmax_points = true\n", "positive integer"),
                         ('[capture]\ndigest = "weekly"\n', "digest must be one of"), ("[capture]\nbogus = 1\n", "unknown keys"), ('[capture]\nmax_points = "20"\n', "positive integer"),
                         ('[capture]\nreceipt_hidden_tags = "inbox"\n', "receipt_hidden_tags"), ('[capture]\nreceipt_hidden_tags = ["#inbox"]\n', "receipt_hidden_tags")]:
        cfg.write_text(base + "\n" + snippet)
        with pytest.raises(pc.PortfolioError) as e:
            load(cfg)
        assert e.value.code == 2 and msg in str(e.value), snippet


def test_config_statuses_for_unknown_type(tmp_path):
    vault, cfg = make_vault(tmp_path)
    with pytest.raises(pc.PortfolioError):
        load(cfg).statuses_for("project")


def test_config_weekly_dir_outside_vault_via_symlink(tmp_path):
    vault, cfg = make_vault(tmp_path)
    (tmp_path / "elsewhere").mkdir()
    (vault / "Notes/Projects/Weekly").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(pc.PortfolioError) as e:
        load(cfg)
    assert "weekly.dir resolves outside" in str(e.value)


# typed transitions: 11
def test_transition_returns_a_plan_with_the_daily_note(tmp_path):
    vault, cfg = make_vault(tmp_path)
    plan = pt.transition(load(cfg), "set-status", "Example", "paused", "r", "user", TODAY, revive_when="2027-01-15")
    assert isinstance(plan, pt.Plan) and plan.command == "set-status" and plan.daily.path == vault / "Daily Notes" / f"{TODAY}.md"
    assert plan.daily_lines[0].startswith("- project-portfolio | [[Project - Example]] | status: active \u2192 paused")
    assert page_text(vault) == PAGE   # planned, not written


def test_transition_unknown_command_and_archive_ignores_value(tmp_path):
    vault, cfg = make_vault(tmp_path)
    with pytest.raises(pc.PortfolioError) as e:
        pt.transition(load(cfg), "set-colour", "Example", "x", "r", "user", TODAY)
    assert e.value.code == 2 and "unknown command" in str(e.value)
    plan = pt.transition(load(cfg), "archive", "Example", "ignored", "r", "user", TODAY)
    assert plan.changes[0].new_path == vault / "Notes/Projects/Archived/Project - Example.md"


def test_transition_enforces_by_vocabulary(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    c = load(cfg)
    for ok in ("user", "weekly", "triage", "user via weekly", "session:morning"):
        pt.transition(c, "set-status", "Example", "paused", "r", ok, TODAY, revive_when="2027-01-15")
    for bad in ("robot", "session:", "Session:x"):
        with pytest.raises(pc.PortfolioError) as e:
            pt.transition(c, "set-status", "Example", "paused", "r", bad, TODAY, revive_when="2027-01-15")
        assert e.value.code == 2 and "vocab.bys" in str(e.value)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--by", "robot", capsys=capsys)
    assert rc == 2 and page_text(vault) == PAGE


def test_two_transitions_compose_on_one_working_set(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    c = load(cfg)
    ws = pt.WorkingSet(c, TODAY)
    pt.transition(c, "set-status", "Example", "paused", "first", "user", TODAY, ws, revive_when="2027-01-15")
    plan = pt.transition(c, "set-milestone", "Example", "ship", "second", "user", TODAY, ws)
    assert len(plan.changes) == 2 and len(plan.daily_lines) == 2 and plan.command == "set-status+set-milestone"
    pt.run_plan(c, plan, pc.validate_git_dir(c), apply=True)
    page = page_text(vault)
    assert "status: paused" in page and 'milestone: "ship"' in page and page.count("| 2026-12-01 |") == 2
    daily = daily_text(vault)
    assert daily.count("| tag pre-set-status+set-milestone-") == 2 and "status: active \u2192 paused" in daily and "milestone: \u2014 \u2192 ship" in daily


def test_daily_note_without_the_heading_leaves_the_working_set_unchanged(tmp_path):
    vault, cfg = make_vault(tmp_path)
    (vault / "Daily Notes" / f"{TODAY}.md").write_text("no heading here\n")
    c = load(cfg)
    ws = pt.WorkingSet(c, TODAY)
    with pytest.raises(pc.PortfolioError) as e:
        pt.transition(c, "set-status", "Example", "paused", "r", "user", TODAY, ws, revive_when="2027-01-15")
    assert e.value.code == 4 and ws.daily_lines == [] and ws.texts == {} and ws.commands == []


def test_transition_validates_today_and_the_working_set_date(tmp_path):
    vault, cfg = make_vault(tmp_path)
    c = load(cfg)
    for bad in ("../../evil", "2026-13-01", "today"):
        with pytest.raises(pc.PortfolioError) as e:
            pt.transition(c, "set-status", "Example", "paused", "r", "user", bad, revive_when="2027-01-15")
        assert e.value.code == 2 and "real YYYY-MM-DD" in str(e.value)
    with pytest.raises(pc.PortfolioError) as e:
        pt.transition(c, "set-status", "Example", "paused", "r", "user", "2026-12-02", pt.WorkingSet(c, TODAY), revive_when="2027-01-15")
    assert e.value.code == 2 and "differs from the working set" in str(e.value)


def test_archive_of_a_page_already_in_the_archive_dir_still_blocks_later_transitions(tmp_path):
    vault, cfg = make_vault(tmp_path)
    (vault / "Notes/Projects/Archived").mkdir(exist_ok=True)
    (vault / "Notes/Projects/Project - Example.md").rename(vault / "Notes/Projects/Archived/Project - Example.md")
    c = load(cfg)
    ws = pt.WorkingSet(c, TODAY)
    plan = pt.transition(c, "archive", "Example", "", "r", "user", TODAY, ws)
    assert plan.changes[0].new_path is None and "status: active → archived" in plan.daily_lines[0]
    with pytest.raises(pc.PortfolioError) as e:
        pt.transition(c, "set-milestone", "Example", "x", "r", "user", TODAY, ws)
    assert e.value.code == 2 and "archives the page" in str(e.value)


def test_write_changes_restores_an_existing_empty_file_and_creates_a_missing_one_exclusively(tmp_path):
    empty = tmp_path / "empty.md"
    empty.write_text("")
    missing = tmp_path / "new.md"
    blocker = tmp_path / "blocked.md"
    changes = [pc.Change(empty, "", "filled"), pc.Change(missing, "", "created"), pc.Change(blocker, "", "x")]
    blocker.write_text("appeared")   # after the plan, before the write
    with pytest.raises(pc.PortfolioError) as e:
        pc.write_changes(changes)
    assert e.value.code == 7 and "since the plan" in str(e.value)
    assert empty.read_text() == "" and not missing.exists() and blocker.read_text() == "appeared"
    changes = [pc.Change(empty, "", "filled"), pc.Change(missing, "", "created")]
    pc.write_changes(changes)
    assert empty.read_text() == "filled" and missing.read_text() == "created"


def test_write_changes_link_race_is_7_and_rolls_back(tmp_path, monkeypatch):
    a = tmp_path / "a.md"
    a.write_text("one")
    new = tmp_path / "new.md"
    real_link = pc.os.link

    def racing_link(src, dst, *args, **kw):
        Path(dst).write_text("raced")   # appears between verify_unchanged and the link
        return real_link(src, dst, *args, **kw)
    monkeypatch.setattr(pc.os, "link", racing_link)
    with pytest.raises(pc.PortfolioError) as e:
        pc.write_changes([pc.Change(a, "one", "two"), pc.Change(new, None, "x")])
    assert e.value.code == 7 and a.read_text() == "one" and new.read_text() == "raced"


def test_insert_daily_line_skips_frontmatter_closed_with_dots():
    text = "---\ntitle: x\n...\n## Notes\n"
    out = pc.insert_daily_line(text, "## Notes", "- x")
    assert out == "---\ntitle: x\n...\n## Notes\n\n- x\n"


def test_ensure_daily_note_directory_at_the_path_is_4(tmp_path):
    vault, cfg = make_vault(tmp_path)
    (vault / "Daily Notes" / f"{TODAY}.md").unlink()
    (vault / "Daily Notes" / f"{TODAY}.md").mkdir()
    with pytest.raises(pc.PortfolioError) as e:
        pc.ensure_daily_note(load(cfg), TODAY)
    assert e.value.code == 4 and "not a regular file" in str(e.value)


def test_failed_transition_leaves_the_working_set_unchanged(tmp_path):
    vault, cfg = make_vault(tmp_path)
    c = load(cfg)
    ws = pt.WorkingSet(c, TODAY)
    pt.transition(c, "set-status", "Example", "paused", "r", "user", TODAY, ws, revive_when="2027-01-15")
    with pytest.raises(pc.PortfolioError):
        pt.transition(c, "set-status", "Example", "running", "r", "user", TODAY, ws)
    assert len(ws.daily_lines) == 1 and "status: paused" in ws.texts[vault / "Notes/Projects/Project - Example.md"]


def test_run_plan_dry_run_prints_and_writes_nothing(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    c = load(cfg)
    pt.run_plan(c, pt.transition(c, "set-status", "Example", "paused", "r", "user", TODAY, revive_when="2027-01-15"), None, apply=False)
    out = capsys.readouterr()
    assert "+status: paused" in out.out and "dry-run" in out.err and page_text(vault) == PAGE


def test_run_plan_finds_the_daily_change_by_path_not_position(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    c = load(cfg)
    plan = pt.transition(c, "set-status", "Example", "paused", "r", "user", TODAY, revive_when="2027-01-15")
    plan.changes.reverse()   # daily note first: the tag must still land on the daily line
    pt.run_plan(c, plan, pc.validate_git_dir(c), apply=True)
    assert "| tag pre-set-status-" in daily_text(vault) and "status: paused" in page_text(vault)


def test_run_plan_tags_even_when_the_same_line_already_sits_in_the_note(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    c = load(cfg)
    plan = pt.transition(c, "set-status", "Example", "paused", "r", "user", TODAY, revive_when="2027-01-15")
    (vault / "Daily Notes" / f"{TODAY}.md").write_text(DAILY.replace("- [[Some note]] | a line the user wrote", plan.daily_lines[0]))
    plan2 = pt.transition(c, "set-status", "Example", "paused", "r", "user", TODAY, revive_when="2027-01-15")   # replanned on the new base
    pt.run_plan(c, plan2, pc.validate_git_dir(c), apply=True)
    daily = daily_text(vault)
    assert daily.count(plan.daily_lines[0]) == 2 and daily.count("| tag pre-set-status-") == 1


def test_run_plan_daily_change_missing_is_9_and_leaves_no_tag(tmp_path):
    vault, cfg = make_vault(tmp_path, git=True)
    c = load(cfg)
    plan = pt.transition(c, "set-status", "Example", "paused", "r", "user", TODAY, revive_when="2027-01-15")
    plan.changes = plan.changes[:1]
    with pytest.raises(pc.PortfolioError) as e:
        pt.run_plan(c, plan, pc.validate_git_dir(c), apply=True)
    assert e.value.code == 9 and page_text(vault) == PAGE
    tags = subprocess.run(["git", "--git-dir", str(tmp_path / "mirror.git"), "tag"], capture_output=True, text=True).stdout
    assert tags.strip() == ""


def test_plan_from_args_matches_transition(tmp_path):
    vault, cfg = make_vault(tmp_path)
    import argparse
    ns = argparse.Namespace(command="set-milestone", page="Example", value="ship", reason="r", by="user")
    plan = pf.plan_from_args(load(cfg), ns, TODAY)
    assert "milestone: \u2014 \u2192 ship" in plan.daily_lines[0]


def test_cli_output_lines_are_unchanged_for_existing_users(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    rc, out, err = run(cfg, "set-status", "Example", "paused", "--revive-when", "2027-01-15", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and "restore point: tag pre-set-status-" in err and err.rstrip().endswith("applied") and "+status: paused" in out
    rc, out, err = run(cfg, "set-status", "Example", "active", "--reason", "r", capsys=capsys)
    assert rc == 0 and err.startswith("dry-run: 2 file(s) would change")


# exit codes 6 and 7: 4
def test_run_git_timeout_is_6(tmp_path, monkeypatch):
    vault, cfg = make_vault(tmp_path, git=True)

    def slow(*a, **k):
        raise subprocess.TimeoutExpired("git", 120)
    monkeypatch.setattr(pc.subprocess, "run", slow)
    with pytest.raises(pc.PortfolioError) as e:
        pc.run_git(tmp_path / "mirror.git", vault, "status")
    assert e.value.code == 6 and "did not finish" in str(e.value)


def test_tag_mirror_commit_failure_is_6(tmp_path, monkeypatch):
    vault, cfg = make_vault(tmp_path, git=True)
    c = load(cfg)
    (vault / "Notes/Projects/Project - Example.md").write_text(PAGE + "edit\n")
    real = pc.run_git

    def failing(git_dir, work_tree, *args):
        if "commit" in args:
            return subprocess.CompletedProcess(args, 1, "", "fatal: commit")
        return real(git_dir, work_tree, *args)
    monkeypatch.setattr(pc, "run_git", failing)
    with pytest.raises(pc.PortfolioError) as e:
        pc.tag_mirror(c, "x", [vault / "Notes/Projects/Project - Example.md"])
    assert e.value.code == 6


def test_verify_unchanged_is_7_for_every_race(tmp_path):
    f = tmp_path / "a.md"
    f.write_text("one")
    with pytest.raises(pc.PortfolioError) as e:
        pc.verify_unchanged([pc.Change(f, "other", "x")])
    assert e.value.code == 7
    g = tmp_path / "b.md"
    g.write_text("exists")
    with pytest.raises(pc.PortfolioError) as e:
        pc.verify_unchanged([pc.Change(f, "one", "x", new_path=g)])
    assert e.value.code == 7 and "appeared" in str(e.value)
    with pytest.raises(pc.PortfolioError) as e:
        pc.verify_unchanged([pc.Change(g, None, "x")])
    assert e.value.code == 7 and "appeared" in str(e.value)
    pc.verify_unchanged([pc.Change(tmp_path / "new.md", None, "x")])


def test_history_table_appended_at_the_end_keeps_the_final_newline():
    page = pc.Page.parse(Path("p.md"), "---\ntype: project\n---\n\n# Example\n\nbody\n")
    pc.insert_history_row(page, "## Status history", "| 2026-12-01 | a | b | c | d |")
    out = page.render()
    assert out.endswith("| 2026-12-01 | a | b | c | d |\n") and "\n\n\n" not in out
    crlf = pc.Page.parse(Path("p.md"), "---\r\ntype: project\r\n---\r\n\r\n# Example\r\n\r\nbody\r\n")
    pc.insert_history_row(crlf, "## Status history", "| r |")
    assert crlf.render().endswith("| r |\r\n")


def test_mirror_lock_stays_5(tmp_path):
    gd = tmp_path / "mirror.git"
    gd.mkdir()
    lock = gd / "writer.lock"
    lock.mkdir()
    (lock / "owner").write_text(f"{os.getpid()}\n")
    with pytest.raises(pc.PortfolioError) as e:
        with pc.MirrorLock(gd):
            pass
    assert e.value.code == 5


# M4 7a: the [lessons], [ideas] and [structure] sections, and the vault-only restore tag
def test_lessons_cfg_defaults_and_good_values(tmp_path):
    vault, cfg = make_vault(tmp_path)
    c = load(cfg)
    assert (c.lessons.memory_dir, c.lessons.undo_dir, c.lessons.public_repos, c.lessons.vault_max) == ("", "", [], 40)
    assert c.lessons.page_heading == "## Lessons" and c.lessons.vault_heading == "### Lessons from the portfolio"
    mem, undo = tmp_path / "mem", tmp_path / "undo"
    mem.mkdir(); undo.mkdir()
    cfg.write_text(cfg.read_text() + f'\n[lessons]\nmemory_dir = "{mem}"\nundo_dir = "{undo}"\npublic_repos = ["{tmp_path / "pub"}"]\nvault_max = 5\n')
    c = load(cfg)
    assert (c.lessons.memory_dir, c.lessons.undo_dir, c.lessons.public_repos, c.lessons.vault_max) == (str(mem), str(undo), [str(tmp_path / "pub")], 5)


def test_lessons_cfg_refuses_bad_values(tmp_path):
    vault, cfg = make_vault(tmp_path)
    base = cfg.read_text()
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    for snippet, msg in [('[lessons]\nmemory_dir = "rel/dir"\nundo_dir = "/u"\n', "absolute path"),
                         (f'[lessons]\nmemory_dir = "{tmp_path / "link"}"\nundo_dir = "/u"\n', "symlink"),
                         ('[lessons]\nvault_max = 0\n', "positive integer"), ('[lessons]\npublic_repos = ["rel"]\n', "absolute paths"),
                         ('[lessons]\npage_heading = "Lessons"\n', "heading"), ('[lessons]\nvault_heading = "## Lessons"\n', "heading"),
                         ('[lessons]\nbogus = 1\n', "unknown keys")]:
        cfg.write_text(base + "\n" + snippet)
        with pytest.raises(pc.PortfolioError) as e:
            load(cfg)
        assert e.value.code == 2 and msg in str(e.value), snippet


def test_lessons_cfg_undo_dir_is_required_with_memory_dir(tmp_path):
    vault, cfg = make_vault(tmp_path)
    (tmp_path / "mem").mkdir()
    cfg.write_text(cfg.read_text() + f'\n[lessons]\nmemory_dir = "{tmp_path / "mem"}"\n')
    with pytest.raises(pc.PortfolioError) as e:
        load(cfg)
    assert e.value.code == 2 and "undo_dir is required" in str(e.value)


def test_ideas_cfg_defaults_and_good_values(tmp_path):
    vault, cfg = make_vault(tmp_path)
    assert (load(cfg).ideas.why_per_week, load(cfg).ideas.fragment_chars) == (3, 1200)
    cfg.write_text(cfg.read_text() + "\n[ideas]\nwhy_per_week = 1\n")
    assert load(cfg).ideas.why_per_week == 1 and load(cfg).ideas.excerpt_chars == 600


def test_ideas_cfg_refuses_bad_values(tmp_path):
    vault, cfg = make_vault(tmp_path)
    base = cfg.read_text()
    for snippet in ("[ideas]\nwhy_per_week = 0\n", "[ideas]\nbody_chars = -3\n", "[ideas]\nfragment_chars = true\n", "[ideas]\nnope = 1\n"):
        cfg.write_text(base + "\n" + snippet)
        with pytest.raises(pc.PortfolioError) as e:
            load(cfg)
        assert e.value.code == 2, snippet


def test_structure_cfg_defaults_and_good_values(tmp_path):
    vault, cfg = make_vault(tmp_path)
    s = load(cfg).structure
    assert (s.store, s.weeks, s.keep_weeks, s.min_signals, s.idle_weeks) == (".structure-signals.json", 6, 12, 3, 8)
    cfg.write_text(cfg.read_text() + '\n[structure]\nstore = "signals/store.json"\nweeks = 4\n')
    assert (load(cfg).structure.store, load(cfg).structure.weeks) == ("signals/store.json", 4)


def test_structure_cfg_refuses_bad_values(tmp_path):
    vault, cfg = make_vault(tmp_path)
    base = cfg.read_text()
    for snippet, msg in [('[structure]\nstore = "/abs/store.json"\n', "relative path"), ('[structure]\nstore = "../x.json"\n', "relative path"),
                         ("[structure]\nmin_signals = 0\n", "positive integer"), ("[structure]\ncaptures = -1\n", "positive integer"),
                         ("[structure]\nweeks = 13\n", "keep_weeks"), ("[structure]\nidle_weeks = 13\n", "idle_weeks (13)"),
                         ("[structure]\nextra = 1\n", "unknown keys")]:
        cfg.write_text(base + "\n" + snippet)
        with pytest.raises(pc.PortfolioError) as e:
            load(cfg)
        assert e.value.code == 2 and msg in str(e.value), snippet


def test_tag_mirror_vault_paths_only_an_outside_path_is_skipped(tmp_path):
    vault, cfg = make_vault(tmp_path, git=True)
    c = load(cfg)
    page = vault / "Notes/Projects/Project - Example.md"
    page.write_text(PAGE + "edit\n")
    outside = tmp_path / "repo" / "AGENTS.md"
    outside.parent.mkdir()
    outside.write_text("# repo rules\n")
    tag = pc.tag_mirror(c, "promote-lesson", [page, outside])   # a repo AGENTS.md beside a vault page: the page is snapshotted, the repo file skipped
    assert tag.startswith("pre-promote-lesson-")
    log = subprocess.run(["git", f"--git-dir={c.git_dir}", f"--work-tree={vault}", "show", "--stat", "--format=", "HEAD"], capture_output=True, text=True).stdout
    assert "Project - Example.md" in log and "AGENTS.md" not in log
    assert pc.tag_mirror(c, "promote-lesson", [outside]).startswith("pre-promote-lesson-")   # only outside paths: a tag of HEAD, no commit, no error


def test_tag_mirror_vault_paths_with_no_paths_tags_head_only(tmp_path):
    vault, cfg = make_vault(tmp_path, git=True)
    c = load(cfg)
    head = subprocess.run(["git", f"--git-dir={c.git_dir}", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    tag = pc.tag_mirror(c, "idea-why", [])
    tagged = subprocess.run(["git", f"--git-dir={c.git_dir}", "rev-parse", f"{tag}^{{commit}}"], capture_output=True, text=True).stdout.strip()
    assert tag.startswith("pre-idea-why-") and tagged == head


def test_lessons_cfg_more_refusals_and_accepted_shapes(tmp_path):
    vault, cfg = make_vault(tmp_path)
    base = cfg.read_text()
    real = tmp_path / "real"
    (real / "sub").mkdir(parents=True)
    (tmp_path / "link").symlink_to(real)
    ok_mem = real / "not-yet"          # a memory_dir that does not exist yet is accepted
    for snippet, msg in [(f'[lessons]\nmemory_dir = "{real}"\nundo_dir = "rel"\n', "absolute path"),
                         (f'[lessons]\nmemory_dir = "{real}"\nundo_dir = "{tmp_path / "link" / "u"}"\n', "symlink"),
                         (f'[lessons]\nmemory_dir = "{tmp_path / "link" / "sub"}"\nundo_dir = "{real / "u"}"\n', str(real / "sub")),
                         (f'[lessons]\nmemory_dir = "{real}/a/../b"\nundo_dir = "{real / "u"}"\n', "'..'"),
                         (f'[lessons]\nmemory_dir = "{real}"\nundo_dir = "{real}"\n', "same or nested"),
                         (f'[lessons]\nmemory_dir = "{real}"\nundo_dir = "{real / "sub"}"\n', "same or nested"),
                         (f'[lessons]\nmemory_dir = "{real / "m"}"\nundo_dir = "{vault.resolve() / "undo"}"\n', "inside the vault"),
                         ('[lessons]\npublic_repos = "/x"\n', "list of absolute paths"),
                         ('[lessons]\nvault_before = "Section"\n', "heading"), ('[lessons]\nrepo_heading = "### Lessons"\n', "heading")]:
        cfg.write_text(base + "\n" + snippet)
        with pytest.raises(pc.PortfolioError) as e:
            load(cfg)
        assert e.value.code == 2 and msg in str(e.value), snippet
    cfg.write_text(base + f'\n[lessons]\nmemory_dir = "{ok_mem}"\nundo_dir = "{real / "undo"}"\nvault_before = ""\npublic_repos = ["{tmp_path / "link"}"]\n')
    c = load(cfg)
    assert c.lessons.memory_dir == str(ok_mem) and c.lessons.vault_before == "" and c.lessons.public_repos == [str(real)]   # resolved
    cfg.write_text(base + '\n[lessons]\nmemory_dir = "~/pp-mem-test"\nundo_dir = "~/pp-undo-test"\n')
    home = tmp_path.resolve() / "home"
    home.mkdir()
    import os as _os
    old = _os.environ.get("HOME")
    _os.environ["HOME"] = str(home)
    try:
        assert load(cfg).lessons.memory_dir == str(home / "pp-mem-test")
    finally:
        _os.environ["HOME"] = old or ""


def test_ideas_cfg_refusal_names_the_key(tmp_path):
    vault, cfg = make_vault(tmp_path)
    cfg.write_text(cfg.read_text() + "\n[ideas]\nexcerpt_chars = 0\n")
    with pytest.raises(pc.PortfolioError) as e:
        load(cfg)
    assert "ideas.excerpt_chars must be a positive integer" in str(e.value)


def test_structure_cfg_store_names_and_normalisation(tmp_path):
    vault, cfg = make_vault(tmp_path)
    base = cfg.read_text()
    for store in ("", ".", "./", "signals.txt", ".decisions-ledger.json", "sub/suppressed.json"):
        cfg.write_text(base + f'\n[structure]\nstore = "{store}"\n')
        with pytest.raises(pc.PortfolioError) as e:
            load(cfg)
        assert e.value.code == 2 and "structure.store" in str(e.value), store
    cfg.write_text(base + '\n[structure]\nstore = "a/./b.json"\n')
    assert load(cfg).structure.store == "a/b.json"


def test_tag_mirror_vault_paths_by_real_path_whatever_the_spelling(tmp_path):
    vault, cfg = make_vault(tmp_path, git=True)
    alias = tmp_path / "vault-alias"
    alias.symlink_to(vault)
    c = load(cfg)
    page = alias / "Notes/Projects/Project - Example.md"   # the page by a symlinked spelling of the vault
    page.write_text(PAGE + "edit\n")
    out_target = tmp_path / "elsewhere.md"
    out_target.write_text("x\n")
    (vault / "escape.md").symlink_to(out_target)            # a symlink in the vault that points out of it
    pc.tag_mirror(c, "promote-lesson", [page, vault / "escape.md"])
    log = subprocess.run(["git", f"--git-dir={c.git_dir}", f"--work-tree={vault}", "show", "--stat", "--format=", "HEAD"], capture_output=True, text=True).stdout
    assert "Project - Example.md" in log and "escape.md" not in log


def test_lessons_cfg_inside_the_vault_ignores_case_and_covers_memory_dir(tmp_path):
    vault, cfg = make_vault(tmp_path)
    base = cfg.read_text()
    real = vault.resolve()
    upper = real.parent / real.name.upper()   # the same folder on a case-insensitive disk
    for mem, undo in [(real / "mem", tmp_path.resolve() / "u"), (upper / "mem", tmp_path.resolve() / "u"), (tmp_path.resolve() / "m", upper / "Undo")]:
        cfg.write_text(base + f'\n[lessons]\nmemory_dir = "{mem}"\nundo_dir = "{undo}"\n')
        with pytest.raises(pc.PortfolioError) as e:
            load(cfg)
        assert "inside the vault" in str(e.value), (mem, undo)


def test_structure_cfg_reserved_names_ignore_case(tmp_path):
    vault, cfg = make_vault(tmp_path)
    for store in ("Suppressed.json", ".Decisions-Ledger.json", "x.JSON.txt"):
        cfg.write_text(cfg.read_text().split("\n[structure]")[0] + f'\n[structure]\nstore = "{store}"\n')
        with pytest.raises(pc.PortfolioError):
            load(cfg)
    cfg.write_text(cfg.read_text().split("\n[structure]")[0] + '\n[structure]\nstore = "Signals.JSON"\n')
    assert load(cfg).structure.store == "Signals.JSON"



def test_lessons_cfg_paths_case_nesting_files_loops_and_nul(tmp_path):
    vault, cfg = make_vault(tmp_path)
    base = cfg.read_text()
    real = tmp_path.resolve() / "Mem"
    real.mkdir()
    (tmp_path / "afile").write_text("x")
    (tmp_path / "loop").symlink_to(tmp_path / "loop")
    for snippet, msg in [(f'[lessons]\nmemory_dir = "{real}"\nundo_dir = "{tmp_path.resolve() / "mem" / "undo"}"\n', "same or nested"),   # case only
                         (f'[lessons]\nmemory_dir = "{tmp_path.resolve() / "afile"}"\nundo_dir = "{tmp_path.resolve() / "u"}"\n', "not a directory"),
                         (f'[lessons]\nmemory_dir = "{tmp_path.resolve() / "loop" / "x"}"\nundo_dir = "{tmp_path.resolve() / "u"}"\n', "symlink"),
                         ('[lessons]\nmemory_dir = "/a\\u0000b"\nundo_dir = "/u"\n', "NUL"),
                         ('[lessons]\npage_heading = "## #tag"\n', "heading"), ('[lessons]\npage_heading = "## a\\u0007b"\n', "heading"),
                         ('[lessons]\nvault_max = true\n', "positive integer"), ("lessons = 3\n", "must be a table")]:
        cfg.write_text(snippet + base if snippet.startswith("lessons =") else base + "\n" + snippet)
        with pytest.raises(pc.PortfolioError) as e:
            load(cfg)
        assert e.value.code == 2 and msg in str(e.value), (snippet, str(e.value))
    cfg.write_text(base + '\n[lessons]\npage_heading = "## C# lessons"\n')
    assert load(cfg).lessons.page_heading == "## C# lessons"


def test_is_public_repo_matches_any_spelling(tmp_path):
    vault, cfg = make_vault(tmp_path)
    repo = tmp_path.resolve() / "PubRepo"
    repo.mkdir()
    (tmp_path / "alias").symlink_to(repo)
    cfg.write_text(cfg.read_text() + f'\n[lessons]\npublic_repos = ["{repo}"]\n')
    c = load(cfg)
    assert pc.is_public_repo(c, repo) and pc.is_public_repo(c, tmp_path / "alias") and pc.is_public_repo(c, tmp_path.resolve() / "pubrepo")
    assert not pc.is_public_repo(c, tmp_path.resolve() / "PubRepo2") and not pc.is_public_repo(c, repo / "sub")


def test_structure_cfg_store_may_not_escape_or_alias_through_a_symlink(tmp_path):
    vault, cfg = make_vault(tmp_path)
    base = cfg.read_text()
    wdir = vault / "Notes/Projects/Weekly"
    wdir.mkdir(parents=True, exist_ok=True)
    (tmp_path / "outside").mkdir()
    (wdir / "out").symlink_to(tmp_path / "outside")
    (wdir / ".decisions-ledger.json").write_text("{}")
    (wdir / "alias.json").symlink_to(wdir / ".decisions-ledger.json")
    for store in ("out/signals.json", "alias.json"):
        cfg.write_text(base + f'\n[structure]\nstore = "{store}"\n')
        with pytest.raises(pc.PortfolioError) as e:
            load(cfg)
        assert e.value.code == 2 and "structure.store" in str(e.value), store
    cfg.write_text(base + '\n[structure]\nstore = ".json"\n')
    with pytest.raises(pc.PortfolioError):
        load(cfg)


def test_m4_config_defaults_file_round_trips_through_the_loaders():
    import tomllib
    d = tomllib.loads((Path(__file__).resolve().parents[1] / "config-defaults/config.toml").read_text())
    assert pc.load_lessons_section(d["lessons"]) == pc.load_lessons_section({})
    assert pc.load_ideas_section(d["ideas"]) == pc.load_ideas_section({})
    assert pc.load_structure_section(d["structure"]) == pc.load_structure_section({})


def test_tag_mirror_vault_paths_skips_directories_and_names_an_in_vault_link_by_itself(tmp_path):
    vault, cfg = make_vault(tmp_path, git=True)
    c = load(cfg)
    (vault / "Docs").mkdir(exist_ok=True)
    (vault / "Docs/Shared.md").write_text("shared\n")
    (vault / "Link.md").symlink_to(vault / "Docs/Shared.md")
    (vault / "stray.md").write_text("untracked and unrelated\n")
    pc.tag_mirror(c, "promote-lesson", [vault, vault / "Link.md"])
    show = subprocess.run(["git", f"--git-dir={c.git_dir}", f"--work-tree={vault}", "show", "--stat", "--format=", "HEAD"], capture_output=True, text=True).stdout
    assert "Link.md" in show and "stray.md" not in show   # the vault directory itself never snapshots everything

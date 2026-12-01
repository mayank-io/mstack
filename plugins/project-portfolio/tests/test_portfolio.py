"""Tests for portfolio.py: every row of the implementation plan's smoke table plus one test per helper.

Each test builds a throwaway vault under tmp_path; nothing touches a real vault or git dir.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import portfolio as pf  # noqa: E402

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
    rc, out, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", capsys=capsys)
    assert rc == 0
    assert "-status: active" in out and "+status: paused" in out
    assert f"+status_since: {TODAY}" in out
    assert "| status: active | status: paused | r | user |" in out
    assert "dry-run" in err
    assert page_text(vault) == PAGE
    assert daily_text(vault) == DAILY


def test_02_apply_writes_page_daily_line_and_tag(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    rc, out, err = run(cfg, "set-status", "Example", "paused", "--reason", "pausing for M2", "--apply", capsys=capsys)
    assert rc == 0, err
    text = page_text(vault)
    assert "\nstatus: paused\n" in text and f"\nstatus_since: {TODAY}\n" in text
    assert "## Status history" in text
    assert f"| {TODAY} | status: active | status: paused | pausing for M2 | user |" in text
    # body untouched, including the prose "status: active"
    assert text.split("## Overview", 1)[1] == PAGE.split("## Overview", 1)[1]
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
    rc, _, err = run(cfg, "set-status", "Program - Tooling", "paused", "--reason", "r", capsys=capsys)
    assert rc == 2 and "program pages carry no status" in err


def test_05_no_change_is_exit_3(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc, out, err = run(cfg, "set-status", "Example", "active", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 3 and "already" in err and out == ""
    assert page_text(vault) == PAGE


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


def test_10_history_table_created_after_title(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    run(cfg, "set-status", "Example", "icebox", "--reason", "r", "--apply", capsys=capsys)
    text = page_text(vault)
    title = text.index("# Example")
    hist = text.index("## Status history")
    overview = text.index("## Overview")
    assert title < hist < overview
    assert "| Date | From | To | Reason | By |\n|---|---|---|---|---|\n| 2026-12-01 |" in text


def test_10b_second_row_goes_on_top(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    run(cfg, "set-status", "Example", "paused", "--reason", "one", "--apply", capsys=capsys)
    run(cfg, "set-status", "Example", "active", "--reason", "two", "--apply", capsys=capsys)
    text = page_text(vault)
    assert text.index("| two |") < text.index("| one |")
    page = pf.Page.read(vault / "Notes/Projects/Project - Example.md")
    assert pf.newest_history_row(page, "## Status history")["reason"] == "two"


def test_11_daily_note_without_notes_block(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Daily Notes" / f"{TODAY}.md").write_text("# free form\n\n- a line\n")
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", capsys=capsys)
    assert rc == 4 and "no '## Notes' block" in err
    assert page_text(vault) == PAGE


def test_11b_daily_note_missing(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Daily Notes" / f"{TODAY}.md").unlink()
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", capsys=capsys)
    assert rc == 4 and "daily note missing" in err


def test_12_mirror_lock_held_by_live_pid(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    lock = tmp_path / "mirror.git" / "writer.lock"
    lock.mkdir()
    (lock / "owner").write_text(f"{os.getpid()}\n")
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 5 and "mirror locked by pid" in err
    assert page_text(vault) == PAGE and daily_text(vault) == DAILY
    assert lock.is_dir()  # never removes a live holder's lock


def test_12b_stale_lock_with_dead_owner_is_removed_and_run_proceeds(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    lock = tmp_path / "mirror.git" / "writer.lock"
    lock.mkdir()
    (lock / "owner").write_text("999999\n")
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and "status: paused" in page_text(vault)
    assert not lock.exists()  # released after the run


def test_12c_fresh_ownerless_lock_means_being_taken(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    lock = tmp_path / "mirror.git" / "writer.lock"
    lock.mkdir()
    before = page_text(vault).encode()
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 5 and "being taken" in err
    assert (vault / "Notes/Projects/Project - Example.md").read_bytes() == before and lock.is_dir()


def test_12d_stale_lock_that_cannot_be_removed(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    lock = tmp_path / "mirror.git" / "writer.lock"
    lock.mkdir()
    (lock / "owner").write_text("999999\n")
    (lock / "junk").write_text("x")
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 5 and "remove it by hand" in err


def test_13_apply_without_git_dir_warns_and_writes(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and "no mirror tag" in err
    assert "status: paused" in page_text(vault)


def test_14_missing_config_key(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    cfg.write_text(cfg.read_text().replace('history_heading = "## Status history"\n', ""))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", capsys=capsys)
    assert rc == 2 and "vocab.history_heading" in err
    rc, _, err = run(tmp_path / "nope.toml", "set-status", "Example", "paused", "--reason", "r", capsys=capsys)
    assert rc == 2 and "config not found" in err


def test_15_crlf_frontmatter_and_body_status_untouched(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    crlf = PAGE.replace("\n", "\r\n", 12)  # frontmatter and title in CRLF, body in LF
    with open(vault / "Notes/Projects/Project - Example.md", "w", newline="") as fh:
        fh.write(crlf)
    rc, _, _ = run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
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
    with pytest.raises(pf.PortfolioError) as e:
        pf.Page.read(p)
    assert e.value.code == 2
    p.write_text("---\nstatus: a\n")
    with pytest.raises(pf.PortfolioError):
        pf.Page.read(p)


def test_page_get_and_set(tmp_path):
    p = tmp_path / "x.md"
    p.write_text('---\ntype: project\nstatus: active   # comment\nprogram: "[[P]]"\n---\n\n# T\n')
    page = pf.Page.read(p)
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
    assert pf.format_wikilink("Notes/Projects/Program - X.md") == '"[[Program - X]]"'
    assert pf.format_wikilink("Program - X") == '"[[Program - X]]"'
    assert pf.parse_link_target('"[[Program - X]]"') == "Program - X"
    assert pf.parse_link_target("[[Program - X|alias]]") == "Program - X"
    assert pf.parse_link_target("plain") == "plain"
    assert pf.parse_link_target(None) == ""


def test_history_insert_into_existing_table_without_title(tmp_path):
    p = tmp_path / "x.md"
    p.write_text("---\ntype: project\n---\n\nintro\n\n## Status history\n\n| Date | From | To | Reason | By |\n|---|---|---|---|---|\n| 2026-01-01 | a | b | c | d |\n\n## Next\n")
    page = pf.Page.read(p)
    pf.insert_history_row(page, "## Status history", "| 2026-02-02 | x | y | z | w |")
    text = page.render()
    assert text.index("2026-02-02") < text.index("2026-01-01")
    assert text.count("| Date |") == 1


def test_history_insert_heading_without_table(tmp_path):
    p = tmp_path / "x.md"
    p.write_text("---\ntype: project\n---\n\n# T\n\n## Status history\n\n## Next\n")
    page = pf.Page.read(p)
    pf.insert_history_row(page, "## Status history", "| d | f | t | r | b |")
    text = page.render()
    assert "## Status history\n\n| Date | From | To | Reason | By |\n|---|---|---|---|---|\n| d | f | t | r | b |\n\n## Next" in text


def test_history_row_escapes_pipes():
    row = pf.format_history_row("2026-12-01", "status", "a", "b", "why | not", "user")
    assert row == "| 2026-12-01 | status: a | status: b | why \\| not | user |"
    assert pf.format_history_row("d", "milestone", "", "M1", "r", "u").startswith("| d | milestone: — | milestone: M1 |")


def test_daily_line_insert_positions():
    text = "## Notes\n\n- a\n- b\n\n## Tomorrow\n- plan\n"
    out = pf.insert_daily_line(text, "## Notes", "- new")
    assert out == "## Notes\n\n- a\n- b\n- new\n\n## Tomorrow\n- plan\n"
    out = pf.insert_daily_line("## Notes\n\n## Tomorrow\n", "## Notes", "- new")
    assert out == "## Notes\n\n- new\n\n## Tomorrow\n"
    # fresh daily note from the template: embed, blank, rule; the line goes after the embed with a blank before it
    out = pf.insert_daily_line("## Notes\n\n![Daily.base](Daily.base)\n\n---\n## Next\n", "## Notes", "- new")
    assert out == "## Notes\n\n![Daily.base](Daily.base)\n\n- new\n\n---\n## Next\n"
    # continuation lines of the last item stay attached to it
    out = pf.insert_daily_line("## Notes\n- a\n  - sub\n\n## Next\n", "## Notes", "- new")
    assert out == "## Notes\n- a\n  - sub\n- new\n\n## Next\n"
    out = pf.insert_daily_line("## Notes\n- only\n", "## Notes", "- new")
    assert out == "## Notes\n- only\n- new\n"
    with pytest.raises(pf.PortfolioError) as e:
        pf.insert_daily_line("# x\n", "## Notes", "- new")
    assert e.value.code == 4


def test_find_page_ambiguous_and_prefixless(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Notes/Projects/Archived/Project - Example.md").write_text(PAGE)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", capsys=capsys)
    assert rc == 2 and "more than one page" in err
    rc, _, err = run(cfg, "set-status", "Nope", "paused", "--reason", "r", capsys=capsys)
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
    rc = pf.main(["--config", str(cfg), "--today", "yesterday", "set-status", "Example", "paused", "--reason", "r"])
    assert rc == 2


# ---- regression tests for the review findings ----------------------------------
def test_inline_comment_is_not_part_of_the_value(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    p = vault / "Notes/Projects/Project - Example.md"
    p.write_text(PAGE.replace("status: active", "status: active # active | paused | icebox"))
    rc, _, err = run(cfg, "set-status", "Example", "active", "--reason", "r", capsys=capsys)
    assert rc == 3  # already active; the comment is not compared
    rc, _, _ = run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and "status: paused # active | paused | icebox\n" in page_text(vault)
    assert f"| {TODAY} | status: active | status: paused | r | user |" in page_text(vault)


def test_list_or_block_values_are_refused(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    p = vault / "Notes/Projects/Project - Example.md"
    before = PAGE.replace('program: "[[Program - Tooling]]"', 'program:\n  - "[[Program - Tooling]]"')
    p.write_text(before)
    rc, _, err = run(cfg, "set-program", "Example", "Program - Platform", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 2 and "not a scalar" in err and p.read_text() == before
    p.write_text(PAGE.replace("status: active", "status: |\n  active"))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", capsys=capsys)
    assert rc == 2 and "not a scalar" in err


def test_duplicate_key_is_refused(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Notes/Projects/Project - Example.md").write_text(PAGE.replace("status: active\n", "status: active\nstatus: paused\n"))
    rc, _, err = run(cfg, "set-status", "Example", "icebox", "--reason", "r", capsys=capsys)
    assert rc == 2 and "appears 2 times" in err


def test_find_page_refuses_other_note_types(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Notes/Projects/Tasks").mkdir()
    (vault / "Notes/Projects/Tasks/Fix bug.md").write_text("---\ntype: task\nstatus: todo\n---\n")
    rc, _, err = run(cfg, "set-status", "Fix bug", "paused", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 2 and "type 'task'" in err
    assert "status: todo" in (vault / "Notes/Projects/Tasks/Fix bug.md").read_text()


def test_edit_during_run_is_detected_and_nothing_written(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path)
    page = vault / "Notes/Projects/Project - Example.md"
    original = pf.write_changes

    def racing(changes):
        page.write_text(PAGE + "\nnew line typed meanwhile\n")
        return original(changes)
    monkeypatch.setattr(pf, "write_changes", racing)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 4 and "changed since the plan" in err
    assert page.read_text() == PAGE + "\nnew line typed meanwhile\n" and daily_text(vault) == DAILY


def test_write_failure_restores_the_page(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path)
    daily = vault / "Daily Notes" / f"{TODAY}.md"
    real_replace = os.replace

    def flaky(src, dst):
        if Path(dst) == daily:
            raise OSError("disk full")
        return real_replace(src, dst)
    monkeypatch.setattr(pf.os, "replace", flaky)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 4 and "originals were restored" in err
    assert page_text(vault) == PAGE and daily_text(vault) == DAILY
    assert not list(vault.rglob("*.portfolio-tmp"))


def test_tag_holds_the_current_page_and_daily_line_names_it(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    page = vault / "Notes/Projects/Project - Example.md"
    page.write_text(PAGE.replace("- something", "- something\n- an uncommitted edit"))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0
    tag = err.split("tag ")[1].split()[0]
    gd = str(tmp_path / "mirror.git")
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    shown = subprocess.run(["git", "--git-dir", gd, "show", f"{tag}:Notes/Projects/Project - Example.md"], capture_output=True, text=True, env=env, check=True).stdout
    assert "an uncommitted edit" in shown and "status: active" in shown
    assert f"| tag {tag}" in daily_text(vault)


def test_two_applies_in_one_second_get_distinct_tags(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path, git=True)
    run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
    rc, _, err = run(cfg, "set-status", "Example", "icebox", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0
    gd = str(tmp_path / "mirror.git")
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    tags = subprocess.run(["git", "--git-dir", gd, "tag"], capture_output=True, text=True, env=env).stdout.split()
    assert len([t for t in tags if t.startswith("pre-set-status-")]) == 2


def test_history_row_round_trips_escaped_pipes(tmp_path):
    p = tmp_path / "x.md"
    p.write_text("---\ntype: project\n---\n\n# T\n")
    page = pf.Page.read(p)
    pf.insert_history_row(page, "## Status history", pf.format_history_row("d", "milestone", "a|b", "c", "why | not", "u"))
    row = pf.newest_history_row(page, "## Status history")
    assert row == {"date": "d", "from": "milestone: a|b", "to": "milestone: c", "reason": "why | not", "by": "u"}


def test_fully_crlf_page_and_daily_note_stay_crlf(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (vault / "Notes/Projects/Project - Example.md").write_bytes(PAGE.replace("\n", "\r\n").encode())
    (vault / "Daily Notes" / f"{TODAY}.md").write_bytes(DAILY.replace("\n", "\r\n").encode())
    rc, _, _ = run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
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
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", capsys=capsys)
    assert rc == 2 and "not valid TOML" in err
    vault, cfg = make_vault(tmp_path / "b")
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", "--today", "2026-13-45", capsys=capsys)
    assert rc == 2 and "real date" in err


def test_bom_is_kept(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    p = vault / "Notes/Projects/Project - Example.md"
    p.write_bytes(("\ufeff" + PAGE).encode("utf-8"))
    rc, _, _ = run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 0 and p.read_bytes().startswith("\ufeff---".encode("utf-8")) and "status: paused" in p.read_text()


def test_history_block_is_not_inserted_inside_a_code_fence(tmp_path):
    p = tmp_path / "x.md"
    p.write_text("---\ntype: project\n---\n\nintro\n\n```bash\n# not a title\n```\n")
    page = pf.Page.read(p)
    pf.insert_history_row(page, "## Status history", "| d | f | t | r | b |")
    text = page.render()
    assert text.index("## Status history") < text.index("```bash")


def test_interrupt_between_writes_rolls_back(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path)
    daily = vault / "Daily Notes" / f"{TODAY}.md"
    real_replace = os.replace

    def interrupted(src, dst):
        if Path(dst) == daily:
            raise KeyboardInterrupt
        return real_replace(src, dst)
    monkeypatch.setattr(pf.os, "replace", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
    assert page_text(vault) == PAGE and daily_text(vault) == DAILY
    assert not list(vault.rglob("*.portfolio-*"))


def test_restore_failure_is_reported_as_9(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path)
    daily = vault / "Daily Notes" / f"{TODAY}.md"
    real_replace = os.replace
    page = vault / "Notes/Projects/Project - Example.md"

    def flaky(src, dst):
        if Path(dst) == daily:
            raise OSError("disk full")
        if Path(src).name.endswith(".portfolio-restore"):
            raise OSError("read-only")
        return real_replace(src, dst)
    monkeypatch.setattr(pf.os, "replace", flaky)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 9 and "could not be restored" in err and page.name in err


def test_tag_is_printed_before_the_write_and_lock_released_on_failure(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path, git=True)
    daily = vault / "Daily Notes" / f"{TODAY}.md"
    real_replace = os.replace

    def flaky(src, dst):
        if Path(dst) == daily:
            raise OSError("disk full")
        return real_replace(src, dst)
    monkeypatch.setattr(pf.os, "replace", flaky)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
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
    rc, _, _ = run(cfg, "set-status", "Example", "paused", "--reason", "a | b", "--apply", capsys=capsys)
    assert rc == 0
    line = next(ln for ln in daily_text(vault).splitlines() if ln.startswith("- project-portfolio"))
    assert pf.split_row("|" + line[2:] + "|")[3] == "a | b"
    assert len(pf.split_row("|" + line[2:] + "|")) == 5


def test_daily_block_ends_at_same_level_heading(tmp_path):
    out = pf.insert_daily_line("## Day\n### Log\n- a\n### Other\n- b\n", "### Log", "- new")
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
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", capsys=capsys)
    assert rc == code and needle in err


def test_vault_path_not_a_directory_is_4(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    cfg.write_text(cfg.read_text().replace(f'path = "{vault}"', f'path = "{vault}/nope"'))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", capsys=capsys)
    assert rc == 4 and "not a directory" in err


def test_git_dir_not_a_git_dir_is_5(tmp_path, capsys):
    vault, cfg = make_vault(tmp_path)
    (tmp_path / "plain").mkdir()
    cfg.write_text(cfg.read_text().replace('git_dir = ""', f'git_dir = "{tmp_path / "plain"}"'))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", capsys=capsys)
    assert rc == 5 and "not a git dir" in err


def test_git_failure_releases_lock_and_writes_nothing(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path, git=True)
    real = pf.run_git

    def failing(git_dir, *args):
        if args and args[0] == "tag":
            return subprocess.CompletedProcess(args, 128, "", "fatal: boom")
        return real(git_dir, *args)
    monkeypatch.setattr(pf, "run_git", failing)
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", "--apply", capsys=capsys)
    assert rc == 5 and "fatal: boom" in err
    assert not (tmp_path / "mirror.git" / "writer.lock").exists() and page_text(vault) == PAGE


def test_unexpected_exception_is_9_and_oserror_is_4(tmp_path, capsys, monkeypatch):
    vault, cfg = make_vault(tmp_path)
    monkeypatch.setattr(pf, "plan_changes", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", capsys=capsys)
    assert rc == 9 and "exit 9" in err
    monkeypatch.setattr(pf, "plan_changes", lambda *a: (_ for _ in ()).throw(OSError("y")))
    rc, _, err = run(cfg, "set-status", "Example", "paused", "--reason", "r", capsys=capsys)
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

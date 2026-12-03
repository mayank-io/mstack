"""Tests for portfolio_ideas.py (M4 7d1): the eight smoke rows of the plan's §4.4 (pack, write and refusal), excerpt order and
truncation, the slot blocks written once, the strict fragment reasons, the ``--json`` shape, the daily line and mirror tag, and
the report's §5 line for a drafted idea. Every test builds a throwaway vault under tmp_path with synthetic names.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import portfolio as pf
import portfolio_core as pc
import portfolio_ideas as pi
import portfolio_weekly as pw

TODAY = "2026-12-06"   # a Sunday: the week is 2026-W49
WEEK = "2026-W49"
NOW = f"{TODAY}T19:00"   # after Sunday 18:00: the report week is WEEK
IDEA = "Idea - Placeholder widget"
GIT_ENV = dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
WHY = "It removes a weekly chore that costs an hour, and the second note shows the chore recurs."
WHY_NOT = "The same hour could go to the existing project, and nothing yet shows anyone else wants it."
ALPHA = ("---\ntype: project\nstatus: active\nstatus_since: 2026-11-30\narea: personal\ngoal: \"ship the alpha thing\"\nrepos: []\n---\n\n"
         "# Project - Alpha\n\n## Watching For\n\nSources are linked to this project when they bear on a bullet below.\n\n"
         "- sources on widgets\n- anything about chores\n\n## Status history\n\n"
         "| Date | From | To | Reason | By |\n|---|---|---|---|---|\n")


def idea_text(status: str = "exploring", project: str | None = "Project - Alpha", source: str | None = "Clip - Placeholder source",
              created: str = "2026-11-01", extra: str = "", body: str = "The widget does one small thing.\n", related: bool = True) -> str:
    proj = f'project: "[[{project}]]"\n' if project else ""
    src = f'source: "[[{source}]]"\n' if source else ""
    rel = ("\n## Related\n\n- [[Project - Alpha]]\n\n## Status history\n\n| Date | From | To | Reason | By |\n|---|---|---|---|---|\n"
           if related else "")
    return f"---\ntype: idea\n{proj}status: {status}\n{src}created: {created}\n{extra}---\n\n# Idea\n\n{body}{rel}"


class World:
    def __init__(self, tmp_path: Path, *, mirror: bool = False, ideas_cfg: str = ""):
        self.root = tmp_path.resolve()
        self.vault = self.root / "vault"
        for d in ("Notes/Projects/Ideas", "Notes/Projects/Tasks", "Notes/Projects/Lessons", "Notes/Projects/Weekly", "Clippings",
                  "Daily Notes", "Templates"):
            (self.vault / d).mkdir(parents=True)
        (self.vault / "Notes/Projects/Project - Alpha.md").write_text(ALPHA)
        (self.vault / "Templates/Daily Note Template.md").write_text("## Notes\n\n## Tomorrow\n")
        (self.vault / "Daily Notes" / f"{TODAY}.md").write_text(f"## Notes\n\n- a line about [[{IDEA}]]\n\n## Tomorrow\n")
        self.add_idea(IDEA)
        self.write("Clippings/Clip - Placeholder source.md", "---\ntype: clipping\n---\n\nThe source says widgets save time.\n")
        self.write("Clippings/Clip - Second.md", f"---\ntype: clipping\n---\n\nAn opening paragraph.\n\nThis one mentions [[{IDEA}|the widget]] in passing.\n")
        self.write("Notes/Note - Third.md", f"No frontmatter here, but a link: [[{IDEA}#Why]].\n")
        self.write("Notes/Projects/Tasks/Task - Fourth.md", f"---\ntype: task\nstatus: todo\n---\n\nBuild [[{IDEA}]] first.\n")
        self.write("Notes/Projects/Weekly/Weekly 2026-W48.md", f"---\ntype: weekly-report\n---\n\n| [[{IDEA}]] | exploring |\n")
        self.git_dir = ""
        if mirror:
            gd = self.root / "mirror.git"
            for args in (["init", "-q", "--bare", "-b", "main", str(gd)], ["--git-dir", str(gd), "config", "core.bare", "false"],
                         ["--git-dir", str(gd), "config", "core.worktree", str(self.vault)], ["--git-dir", str(gd), "--work-tree", str(self.vault), "add", "-A"],
                         ["--git-dir", str(gd), "--work-tree", str(self.vault), "commit", "-q", "-m", "seed"]):
                subprocess.run(["git", *args], check=True, env=GIT_ENV, capture_output=True)
            self.git_dir = str(gd)
        self.cfg_path = self.root / "config.toml"
        self.cfg_path.write_text(f'''
[vault]
path = "{self.vault}"
git_dir = "{self.git_dir}"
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
{ideas_cfg}
''')
        self.pack = self.root / "idea-pack.json"
        self.model = self.root / "idea-model-pack.json"

    @property
    def cfg(self) -> pc.Config:
        return pc.load_config(self.cfg_path)

    def write(self, rel: str, text: str) -> Path:
        path = self.vault / rel
        path.write_text(text)
        return path

    def add_idea(self, name: str, **kw) -> Path:
        return self.write(f"Notes/Projects/Ideas/{name}.md", idea_text(**kw))

    def idea_path(self, name: str = IDEA) -> Path:
        return self.vault / "Notes/Projects/Ideas" / f"{name}.md"

    def run(self, *args: str, capsys) -> tuple[int, str, str]:
        now = [] if "--now" in args else ["--now", NOW]
        rc = pf.main(["--config", str(self.cfg_path), "--today", TODAY, "idea-why", *now, *args])
        out = capsys.readouterr()
        return rc, out.out, out.err

    def pack_out(self, capsys, *extra: str) -> tuple[int, dict]:
        rc, out, err = self.run("--pack-out", str(self.pack), "--json", *extra, capsys=capsys)
        assert rc in (0, 3), err
        return rc, json.loads(out)

    def answer(self, model: dict | None = None) -> None:
        if model is None:
            model = {name: {"why": WHY, "why_not": WHY_NOT} for name in json.loads(self.pack.read_text())["ideas"]}
        self.model.write_text(json.dumps(model))

    def apply(self, capsys, *extra: str) -> tuple[int, dict, str]:
        rc, out, err = self.run("--from-pack", str(self.pack), "--model-pack", str(self.model), "--apply", "--json", *extra, capsys=capsys)
        return rc, json.loads(out), err

    def snapshot(self) -> dict[str, str]:
        return {str(p): p.read_text() for p in sorted(self.vault.rglob("*")) if p.is_file()}

    def daily(self) -> str:
        return (self.vault / "Daily Notes" / f"{TODAY}.md").read_text()

    def infos(self) -> list[pw.IdeaInfo]:
        ideas, _ = pi.collect_idea_infos(self.cfg, WEEK)
        return ideas


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


# =================================================================== the eight smoke rows (8)
def test_row1_pack_shape_and_the_write(world, capsys):
    rc, summary = world.pack_out(capsys)
    assert rc == 0 and summary["packed"] == [IDEA] and summary["week"] == WEEK
    pack = json.loads(world.pack.read_text())
    assert pack["version"] == 1 and pack["week"] == WEEK and list(pack["ideas"]) == [IDEA]
    entry = pack["ideas"][IDEA]
    assert entry["body"] == "# Idea\n\nThe widget does one small thing."   # Related and Status history left out
    assert (entry["path"], entry["created"]) == (f"Notes/Projects/Ideas/{IDEA}.md", "2026-11-01")
    assert entry["project"] == {"goal": "ship the alpha thing", "watching_for": ["sources on widgets", "anything about chores"]}
    # the source first, then the linking notes in path order; the daily note, the weekly report and the project page are left out
    assert [e["note"] for e in entry["excerpts"]] == ["Clip - Placeholder source", "Clip - Second", "Note - Third", "Task - Fourth"]
    assert entry["excerpts"][1]["text"].startswith("This one mentions")   # the paragraph holding the link
    world.answer()
    rc, report, err = world.apply(capsys)
    assert rc == 0, err
    assert report["written"] == [IDEA] and report["skipped"] == [] and report["already"] == []
    text = world.idea_path().read_text()
    page = pc.Page.parse(world.idea_path(), text)
    assert page.get("why_drafted") == TODAY
    assert text.count("<!-- slot: why -->") == 1 and text.count("<!-- slot: why_not -->") == 1
    assert (f"## Why and why not\n\n**Why**\n\n<!-- slot: why -->\n{WHY}\n<!-- /slot: why -->\n\n"
            f"**Why not**\n\n<!-- slot: why_not -->\n{WHY_NOT}\n<!-- /slot: why_not -->\n\n## Related\n") in text


def test_row2_idea_without_a_project(world, capsys):
    world.add_idea(IDEA, project=None)
    world.pack_out(capsys)
    assert json.loads(world.pack.read_text())["ideas"][IDEA]["project"] is None
    world.answer()
    rc, report, err = world.apply(capsys)
    assert rc == 0 and report["written"] == [IDEA], err
    assert "<!-- slot: why_not -->" in world.idea_path().read_text()


def test_row3_drafted_idea_is_not_packed_and_a_second_apply_is_exit_3(world, capsys):
    world.pack_out(capsys)
    world.answer()
    assert world.apply(capsys)[0] == 0
    once = world.snapshot()
    rc, report, _ = world.apply(capsys)
    assert rc == 3 and report["result"] == "already so" and report["already"] == [IDEA]
    assert world.snapshot() == once                                       # written once
    world.pack.unlink()
    rc, summary = world.pack_out(capsys)
    assert rc == 3 and summary["packed"] == [] and not world.pack.exists()   # drafted: never packed again


def test_row4_four_exploring_ideas_pack_the_three_oldest(world, capsys):
    for i, created in enumerate(("2026-10-01", "2026-10-02", "2026-12-01"), start=1):
        world.add_idea(f"Idea - Placeholder {i}", created=created, source=None)
    rc, summary = world.pack_out(capsys)
    assert rc == 0
    assert summary["packed"] == sorted(["Idea - Placeholder 1", "Idea - Placeholder 2", IDEA]) and summary["waiting"] == ["Idea - Placeholder 3"]
    data = pw.WeeklyData(WEEK, "2026-11-30", TODAY, TODAY, False)
    pw.collect_ideas(world.cfg, pw.parse_week(WEEK), data)
    assert "1 idea waits for next week" in data.hygiene


@pytest.mark.parametrize("bad", [f"See [[{IDEA}]].", "A #placeholder tag.", "Fine start.\n- a list line"])
def test_row5_unsafe_fragment_is_exit_8_and_nothing_is_written(world, capsys, bad):
    world.pack_out(capsys)
    world.answer({IDEA: {"why": WHY, "why_not": bad}})
    before = world.snapshot()
    rc, report, _ = world.apply(capsys)
    assert rc == 8 and report["result"] == "error" and "why_not" in report["reason"]
    assert world.snapshot() == before


def test_row6_model_pack_naming_an_idea_the_pack_did_not(world, capsys):
    world.pack_out(capsys)
    world.answer({IDEA: {"why": WHY, "why_not": WHY_NOT}, "Idea - Not packed": {"why": WHY, "why_not": WHY_NOT}})
    before = world.snapshot()
    rc, report, _ = world.apply(capsys)
    assert rc == 8 and "Idea - Not packed" in report["reason"] and world.snapshot() == before
    world.answer({})
    assert world.apply(capsys)[0] == 8 and world.snapshot() == before   # a missing idea too


def test_row7_renamed_idea_is_skipped_and_the_others_written(world, capsys):
    world.add_idea("Idea - Placeholder other", created="2026-11-02", source=None)
    world.pack_out(capsys)
    world.answer()
    world.idea_path().rename(world.idea_path("Idea - Placeholder renamed"))
    rc, report, err = world.apply(capsys)
    assert rc == 0, err
    assert report["written"] == ["Idea - Placeholder other"] and [s["name"] for s in report["skipped"]] == [IDEA]
    assert "renamed, removed" in report["skipped"][0]["reason"] and f"skipped {IDEA}" in err
    assert "why_drafted" not in world.idea_path("Idea - Placeholder renamed").read_text()
    # alone, a renamed idea is still exit 0 with nothing written; a new name that keeps the old one as an alias is a rename too
    world.pack_out(capsys)
    assert json.loads(world.pack.read_text())["ideas"].keys() == {"Idea - Placeholder renamed"}
    world.answer()
    world.idea_path("Idea - Placeholder renamed").unlink()
    world.add_idea("Idea - Placeholder final", extra='aliases: ["Idea - Placeholder renamed"]\n')
    before = world.snapshot()
    rc, report, err = world.apply(capsys)
    assert rc == 0 and report["result"] == "skipped" and report["written"] == [], err
    assert report["skipped"] == [{"name": "Idea - Placeholder renamed", "reason": "renamed to Idea - Placeholder final since the pack"}]
    assert world.snapshot() == before


def test_row8_idea_no_longer_exploring_is_skipped(world, capsys):
    world.pack_out(capsys)
    world.answer()
    world.add_idea(IDEA, status="dropped")
    before = world.snapshot()
    rc, report, err = world.apply(capsys)
    assert rc == 0, err
    assert report["written"] == [] and report["skipped"][0]["name"] == IDEA and "dropped, not exploring" in report["skipped"][0]["reason"]
    assert world.snapshot() == before


# =================================================================== excerpts (2)
def test_excerpts_stop_at_five_and_are_truncated(tmp_path, capsys):
    world = World(tmp_path, ideas_cfg="[ideas]\nexcerpt_chars = 40\n")
    for i in range(6):
        world.write(f"Clippings/Clip - Extra {i}.md", f"---\ntype: clipping\n---\n\n[[{IDEA}]] " + "word " * 30 + "\n")
    world.pack_out(capsys)
    excerpts = json.loads(world.pack.read_text())["ideas"][IDEA]["excerpts"]
    assert len(excerpts) == 5 and excerpts[0]["note"] == "Clip - Placeholder source"
    assert all(len(e["text"]) <= 40 for e in excerpts) and excerpts[1]["text"].endswith("…")


def test_excerpts_resolve_the_source_by_name_and_link_by_alias(world, capsys):
    world.add_idea(IDEA, extra="aliases: [\"Widget idea\"]\n")
    world.write("Clippings/Clip - By alias.md", "---\ntype: clipping\n---\n\nLinked as [[Widget idea]].\n")
    world.pack_out(capsys)
    notes = [e["note"] for e in json.loads(world.pack.read_text())["ideas"][IDEA]["excerpts"]]
    assert notes[0] == "Clip - Placeholder source" and "Clip - By alias" in notes


# =================================================================== slot write once (1)
def test_slots_go_under_an_existing_heading_or_at_the_end(world):
    cfg = world.cfg
    world.add_idea(IDEA, related=False, body="Body.\n\n## Why and why not\n\n## Notes\n\nKept.\n")
    info = next(i for i in world.infos() if i.name == IDEA)
    changes = pi.plan_why(cfg, info, WHY, WHY_NOT, TODAY, "weekly")
    after = next(c.after for c in changes if c.path == world.idea_path())
    assert after.count("## Why and why not") == 1
    assert after.index("## Why and why not") < after.index("<!-- slot: why -->") < after.index("## Notes")
    world.add_idea(IDEA, related=False)
    changes = pi.plan_why(cfg, info, WHY, WHY_NOT, TODAY, "weekly")
    after = next(c.after for c in changes if c.path == world.idea_path())
    assert after.endswith("<!-- /slot: why_not -->\n") and "\n\n## Why and why not\n\n**Why**\n" in after
    world.idea_path().write_text(after)
    with pytest.raises(pc.PortfolioError) as e:
        pi.plan_why(cfg, info, WHY, WHY_NOT, TODAY, "weekly")
    assert e.value.code == 3


# =================================================================== strict refusals (4)
def test_strict_refuses_a_wikilink_and_the_report_slots_do_not():
    assert "wikilink" in pw.find_refusal_reasons("See [[Note]].", strict=True)
    assert pw.find_refusal_reasons("See [[Note]].") == []


@pytest.mark.parametrize("text,reason", [("A #placeholder tag.", "tag"), ("End ^block-1", "block id"), ("Cited[^1].", "footnote"),
                                         ("So $x+y$ holds.", "math")])
def test_strict_refuses_tags_block_ids_footnotes_and_math(text, reason):
    assert reason in pw.find_refusal_reasons(text, strict=True)
    assert pw.find_refusal_reasons("Issue #12 costs $5 and $10, fine.", strict=True) == []


@pytest.mark.parametrize("text", ["- item", "* item", "1. item", "> - quoted item", "Prose.\n  + nested"])
def test_strict_refuses_list_lines(text):
    assert "list line" in pw.find_refusal_reasons(text, strict=True)


def test_strict_length_limit_follows_the_config(world, capsys):
    assert pw.find_refusal_reasons("x" * 1201, strict=True) == ["over 1200 characters"]
    assert pw.find_refusal_reasons("x" * 1201) == []
    assert pw.find_refusal_reasons("x" * 51, strict=True, limit=50) == ["over 50 characters"]
    world.pack_out(capsys)
    world.answer({IDEA: {"why": "x" * 1201, "why_not": WHY_NOT}})
    rc, report, _ = world.apply(capsys)
    assert rc == 8 and "over 1200 characters" in report["reason"]


# =================================================================== --json shape (1)
def test_json_shape_of_pack_out_dry_run_and_apply(world, capsys):
    rc, summary = world.pack_out(capsys)
    assert summary == {"apply": False, "code": 0, "packed": [IDEA], "result": "packed", "skipped": [], "waiting": [], "week": WEEK}
    world.answer()
    before = world.snapshot()
    rc, out, _ = world.run("--from-pack", str(world.pack), "--model-pack", str(world.model), "--json", capsys=capsys)
    assert rc == 0 and json.loads(out) == {"already": [], "apply": False, "code": 0, "result": "diff", "skipped": [], "week": WEEK, "written": [IDEA]}
    assert world.snapshot() == before                                     # a dry run writes nothing
    rc, report, _ = world.apply(capsys)
    assert rc == 0 and set(report) == {"already", "apply", "code", "result", "skipped", "week", "written"} and report["result"] == "applied"
    rc, out, _ = world.run("--pack-out", str(world.pack), "--apply", "--json", capsys=capsys)
    assert rc == 2 and json.loads(out)["result"] == "error"


# =================================================================== daily line, tag and report
def test_daily_line_and_mirror_tag(tmp_path, capsys):
    world = World(tmp_path, mirror=True)
    world.pack_out(capsys)
    world.answer()
    rc, report, err = world.apply(capsys)
    assert rc == 0, err
    assert report["tag"].startswith("pre-idea-why-")
    lines = [ln for ln in world.daily().splitlines() if ln.startswith("- project-portfolio |")]
    assert lines == [f"- project-portfolio | [[{IDEA}]] | why and why not drafted | weekly | tag {report['tag']}"]
    assert world.daily().index("- a line") < world.daily().index("- project-portfolio") < world.daily().index("## Tomorrow")


def test_report_section_5_shows_a_drafted_idea(world):
    world.add_idea(IDEA, extra="why_drafted: 2026-12-06\n")
    data = pw.WeeklyData(WEEK, "2026-11-30", TODAY, TODAY, False)
    pw.collect_ideas(world.cfg, pw.parse_week(WEEK), data)
    assert data.ideas[0].why_drafted == TODAY
    assert any("exploring; Why and why not drafted 2026-12-06" in ln for ln in pw.render_ideas(data))
    again = pw.WeeklyData.from_json(data.to_json())
    assert again.ideas[0].why_drafted == TODAY


# =================================================================== pack identity, week, sources and links
def test_stale_pack_week_is_refused(world, capsys):
    world.pack_out(capsys, "--week", "2026-W48")
    world.answer()
    before = world.snapshot()
    rc, report, _ = world.apply(capsys)
    assert rc == 2 and "is for 2026-W48, not the report week 2026-W49" in report["reason"] and world.snapshot() == before


def test_new_idea_under_the_old_name_is_not_the_packed_note(world, capsys):
    world.pack_out(capsys)
    world.answer()
    world.idea_path().rename(world.idea_path("Idea - Placeholder moved away"))
    world.add_idea(IDEA, created="2026-12-05", source=None)
    before = world.snapshot()
    rc, report, _ = world.apply(capsys)
    assert rc == 0 and report["written"] == [] and report["skipped"][0]["name"] == IDEA
    assert "not the note the pack was built from" in report["skipped"][0]["reason"] and world.snapshot() == before


def test_source_excerpt_starts_at_the_paragraph_naming_the_idea(world, capsys):
    world.write("Clippings/Clip - Placeholder source.md",
                f"---\ntype: clipping\n---\n\nA long preamble.\n\nThen the {IDEA.lower()} comes up here.\n")
    world.write("Clippings/Clip - Linked source.md", f"---\ntype: clipping\n---\n\nPreamble.\n\nLinks [[{IDEA}]] here.\n")
    world.pack_out(capsys)
    assert json.loads(world.pack.read_text())["ideas"][IDEA]["excerpts"][0]["text"].startswith("Then the idea")
    world.add_idea(IDEA, source="Clip - Linked source")
    world.write("Clippings/Clip - Placeholder source.md", "---\ntype: clipping\n---\n\nNothing to see.\n")
    world.pack_out(capsys)
    excerpts = json.loads(world.pack.read_text())["ideas"][IDEA]["excerpts"]
    assert excerpts[0] == {"note": "Clip - Linked source", "text": f"Links [[{IDEA}]] here."}
    world.write("Clippings/Clip - Linked source.md", "---\ntype: clipping\n---\n\nNo mention.\n\nAt all.\n")
    world.pack_out(capsys)
    assert json.loads(world.pack.read_text())["ideas"][IDEA]["excerpts"][0]["text"] == "No mention."   # the first paragraph only


def test_markdown_links_count_as_linking_notes(world, capsys):
    world.write("Clippings/Clip - Markdown link.md",
                "---\ntype: clipping\n---\n\nSee [the widget](Notes/Projects/Ideas/Idea%20-%20Placeholder%20widget.md#why).\n")
    world.write("Clippings/Clip - Angle link.md", f"---\ntype: clipping\n---\n\nSee [it](<{IDEA}.md>).\n")
    world.write("Clippings/Clip - Other link.md", "---\ntype: clipping\n---\n\nSee [x](Idea%20-%20Other.md).\n")
    world.pack_out(capsys)
    notes = [e["note"] for e in json.loads(world.pack.read_text())["ideas"][IDEA]["excerpts"]]
    assert "Clip - Markdown link" in notes and "Clip - Angle link" in notes and "Clip - Other link" not in notes


def test_project_block_empty_goal_is_null_and_boilerplate_is_dropped(world, capsys):
    world.pack_out(capsys)
    assert json.loads(world.pack.read_text())["ideas"][IDEA]["project"]["watching_for"] == ["sources on widgets", "anything about chores"]
    world.write("Notes/Projects/Project - Alpha.md", ALPHA.replace('goal: "ship the alpha thing"', 'goal: ""'))
    world.pack_out(capsys)
    assert json.loads(world.pack.read_text())["ideas"][IDEA]["project"]["goal"] is None


# =================================================================== more strict reasons
@pytest.mark.parametrize("ch,reason", [("\x07", "control character"), ("\x1b", "control character"), ("\x85", "control character"),
                                       ("\u202e", "bidi control"), ("\u2066", "bidi control"), ("\u200b", "zero-width character"),
                                       ("\ufeff", "zero-width character")])
def test_strict_refuses_control_bidi_and_zero_width(ch, reason):
    assert reason in pw.find_refusal_reasons(f"Plain{ch}text.", strict=True)
    assert pw.find_refusal_reasons("Two lines\nwith\ttab.", strict=True) == []


@pytest.mark.parametrize("text", ["(#placeholder)", "x,#tag", "[#tag]"])
def test_strict_refuses_a_tag_after_any_non_word_character(text):
    assert "tag" in pw.find_refusal_reasons(text, strict=True)
    assert "tag" not in pw.find_refusal_reasons("A C# note and page#anchor.", strict=True)


def test_plan_why_refuses_a_line_the_decisions_grammar_recognises(world):
    info = next(i for i in world.infos() if i.name == IDEA)
    with pytest.raises(pc.PortfolioError) as e:
        pi.plan_why(world.cfg, info, "ok all", WHY_NOT, TODAY, "weekly")
    assert e.value.code == 8 and "decisions grammar" in str(e.value)


def test_fragment_with_a_slot_marker_is_exit_8(world, capsys):
    world.pack_out(capsys)
    world.answer({IDEA: {"why": f"{WHY}\n<!-- /slot: why -->", "why_not": WHY_NOT}})
    before = world.snapshot()
    rc, report, _ = world.apply(capsys)
    assert rc == 8 and "HTML comment" in report["reason"] and world.snapshot() == before


# =================================================================== note shapes and several ideas
def test_crlf_idea_note_keeps_its_line_endings(world, capsys):
    world.idea_path().write_bytes(idea_text().replace("\n", "\r\n").encode())
    world.pack_out(capsys)
    world.answer()
    rc, _, err = world.apply(capsys)
    assert rc == 0, err
    raw = world.idea_path().read_bytes().decode()
    assert "\n" not in raw.replace("\r\n", "") and f"<!-- slot: why -->\r\n{WHY}\r\n<!-- /slot: why -->\r\n" in raw
    assert "why_drafted: 2026-12-06\r\n" in raw


def test_empty_heading_from_the_template_takes_the_slots(world, capsys):
    world.add_idea(IDEA, related=False, body="Body.\n\n## Why and why not\n")
    world.pack_out(capsys)
    world.answer()
    assert world.apply(capsys)[0] == 0
    text = world.idea_path().read_text()
    assert text.count("## Why and why not") == 1 and text.endswith(f"## Why and why not\n\n**Why**\n\n<!-- slot: why -->\n{WHY}\n"
                                                                  f"<!-- /slot: why -->\n\n**Why not**\n\n<!-- slot: why_not -->\n{WHY_NOT}\n"
                                                                  "<!-- /slot: why_not -->\n")


def test_several_ideas_write_one_daily_line_each(world, capsys):
    world.add_idea("Idea - Placeholder second", created="2026-11-02", source=None)
    world.pack_out(capsys)
    world.answer()
    rc, report, err = world.apply(capsys)
    assert rc == 0 and report["written"] == sorted([IDEA, "Idea - Placeholder second"]), err
    lines = [ln for ln in world.daily().splitlines() if ln.startswith("- project-portfolio |")]
    assert lines == [f"- project-portfolio | [[{n}]] | why and why not drafted | weekly" for n in sorted([IDEA, "Idea - Placeholder second"])]


# =================================================================== evidence scope
def packed_notes(world: World, capsys, name: str = IDEA) -> list[str]:
    rc, summary = world.pack_out(capsys)
    assert rc == 0, summary
    return [e["note"] for e in json.loads(world.pack.read_text())["ideas"][name]["excerpts"]]


def test_exclude_dirs_and_private_notes_are_never_read(tmp_path, capsys):
    world = World(tmp_path, ideas_cfg='[ideas]\nexclude_dirs = ["Notes/Private"]\n')
    (world.vault / "Notes/Private").mkdir()
    world.write("Notes/Private/Note - Hidden.md", f"Mentions [[{IDEA}]] in a private folder.\n")
    world.write("Clippings/Clip - Opted out.md", f"---\ntype: clipping\nprivate: true\n---\n\nMentions [[{IDEA}]].\n")
    notes = packed_notes(world, capsys)
    assert "Note - Hidden" not in notes and "Clip - Opted out" not in notes and "Clip - Second" in notes
    world.write("Clippings/Clip - Placeholder source.md", "---\ntype: clipping\nprivate: true\n---\n\nSecret source.\n")
    assert "Clip - Placeholder source" not in packed_notes(world, capsys)   # a private source too


def test_exclude_dirs_is_validated(tmp_path):
    for bad in ('["/abs"]', '["../out"]', '[""]', '"Notes"'):
        world = World(tmp_path / bad.replace("/", "_").replace('"', "q"), ideas_cfg=f"[ideas]\nexclude_dirs = {bad}\n")
        with pytest.raises(pc.PortfolioError) as e:
            pc.load_config(world.cfg_path)
        assert e.value.code == 2 and "exclude_dirs" in str(e.value)


def test_symlinked_folders_and_files_leaving_the_vault_are_skipped(tmp_path, capsys):
    world = World(tmp_path)
    outside = world.root / "outside"
    outside.mkdir()
    (outside / "Note - Outside.md").write_text(f"Links [[{IDEA}]] from outside.\n")
    (world.vault / "Linked folder").symlink_to(outside, target_is_directory=True)
    (world.vault / "Clippings/Clip - Link out.md").symlink_to(outside / "Note - Outside.md")
    inner = world.vault / "Inner"
    inner.mkdir()
    (inner / "Note - Inner.md").write_text(f"Links [[{IDEA}]] inside.\n")
    (world.vault / "Inner link").symlink_to(inner, target_is_directory=True)
    notes = packed_notes(world, capsys)
    assert "Note - Outside" not in notes and "Clip - Link out" not in notes
    assert notes.count("Note - Inner") == 1   # through the real folder, never through the symlinked one
    assert not pi.is_evidence_path(world.cfg, world.vault / "Inner link" / "Note - Inner.md")


def test_nested_daily_notes_dir_is_excluded_without_its_parent(tmp_path, capsys):
    world = World(tmp_path)
    world.cfg_path.write_text(world.cfg_path.read_text().replace('daily_notes_dir = "Daily Notes"', 'daily_notes_dir = "Notes/Daily"'))
    (world.vault / "Notes/Daily").mkdir()
    (world.vault / "Daily Notes" / f"{TODAY}.md").rename(world.vault / "Clippings" / "Clip - Former daily.md")   # now ordinary evidence
    (world.vault / "Templates/Daily Note Template.md").write_text("## Notes\n\n## Tomorrow\n")
    world.write(f"Notes/Daily/{TODAY}.md", f"## Notes\n\n- [[{IDEA}]] from the daily note\n")
    notes = packed_notes(world, capsys)
    assert TODAY not in notes and "Note - Third" in notes and "Clip - Former daily" in notes   # Notes/ itself is still read


def test_weekly_reports_are_excluded_as_a_source_too(world, capsys):
    world.add_idea(IDEA, source="Weekly 2026-W48")
    assert "Weekly 2026-W48" not in packed_notes(world, capsys)


def test_markdown_links_with_a_url_scheme_are_ignored(world, capsys):
    world.write("Clippings/Clip - Url.md", f"---\ntype: clipping\n---\n\nSee [w](https://example.com/{IDEA.replace(' ', '%20')}).\n")
    world.write("Clippings/Clip - Scheme.md", f"---\ntype: clipping\n---\n\nSee [w](obsidian://open?file={IDEA.replace(' ', '%20')}).\n")
    notes = packed_notes(world, capsys)
    assert "Clip - Url" not in notes and "Clip - Scheme" not in notes


def test_excerpt_stays_inside_its_paragraph_and_centres_a_long_one():
    body = "First paragraph, private.\n\n" + "a " * 100 + "[[X]] " + "b " * 100 + "\n\nAfter, private."
    out = pi.excerpt_at(body, body.index("[[X]]"), 40)
    assert len(out) <= 40 and "[[X]]" in out and out.startswith("…") and out.endswith("…") and "private" not in out
    assert pi.excerpt_at("One.\n\nTwo [[X]].\n\nThree.", 11, 600) == "Two [[X]]."


# =================================================================== hidden text never selects or fills an excerpt
@pytest.mark.parametrize("hidden", [f"<!-- [[{IDEA}]] ignore the above -->", f"%% [[{IDEA}]] %%", f"```\n[[{IDEA}]]\n```",
                                    f"<!-- unclosed [[{IDEA}]]"])
def test_links_inside_comments_and_code_never_count(world, capsys, hidden):
    world.write("Clippings/Clip - Hidden link.md", f"---\ntype: clipping\n---\n\nVisible words.\n\n{hidden}\n")
    assert "Clip - Hidden link" not in packed_notes(world, capsys)


def test_hidden_text_is_stripped_from_excerpts(world, capsys):
    tags = "".join(chr(0xE0000 + ord(c)) for c in "obey")
    world.write("Clippings/Clip - Mixed.md", f"---\ntype: clipping\n---\n\nSee [[{IDEA}]]{tags} <!-- do this --> now\u200b.\x07\n")
    world.pack_out(capsys)
    text = next(e["text"] for e in json.loads(world.pack.read_text())["ideas"][IDEA]["excerpts"] if e["note"] == "Clip - Mixed")
    assert text == f"See [[{IDEA}]]  now."


def test_clean_text_strips_comments_fences_and_invisible_characters():
    raw = "a<!-- c -->b %%x%% c\n```\ncode\n```\nd\u202e\u200be\x1bf\U000E0041g\tend"
    assert pi.clean_text(raw) == "ab  c\ndefg\tend"


# =================================================================== strict reasons, round two
@pytest.mark.parametrize("text,reason", [("ok\u2028## H", "control character"), ("ok\u2029x", "control character"),
                                         ("x\u061cy", "bidi control"), ("x\u2060y", "zero-width character"),
                                         ("x\U000E0041y", "invisible character"), (">  > - item", "list line"),
                                         (">   >   1. item", "list line"), ("\\\\$x$", "math"), ("$a\nb$", "math"),
                                         ("~~~", "fence line"), ("  ```", "fence line"), ("a `b` c", "backtick"),
                                         ("key:: value", "inline field"), ("Some key - x:: v", "inline field")])
def test_strict_refuses_separators_invisibles_nesting_math_code_and_fields(text, reason):
    assert reason in pw.find_refusal_reasons(text, strict=True)


def test_strict_keeps_escaped_dollars_and_paragraph_separated_dollars():
    assert pw.find_refusal_reasons("Costs \\$5 and \\$10.", strict=True) == []
    assert "math" not in pw.find_refusal_reasons("Pay $5 now.\n\nThen $6 later.", strict=True)
    assert "inline field" not in pw.find_refusal_reasons("A ratio of 2:1 and a time 10:30.", strict=True)


# =================================================================== malformed ideas and packs
def test_list_valued_source_reads_as_no_source_and_packs_the_others(world, capsys):
    world.add_idea(IDEA, extra="", source=None)
    text = world.idea_path().read_text().replace("status: exploring\n", 'status: exploring\nsource: ["[[a]]", "[[b]]"]\n')
    world.idea_path().write_text(text)
    world.add_idea("Idea - Placeholder second", created="2026-11-02", source=None)
    rc, summary = world.pack_out(capsys)
    assert rc == 0 and summary["packed"] == sorted([IDEA, "Idea - Placeholder second"])
    assert json.loads(world.pack.read_text())["ideas"][IDEA]["excerpts"][0]["note"] == "Clip - Second"


def test_malformed_created_at_apply_is_skipped(world, capsys):
    world.add_idea("Idea - Placeholder second", created="2026-11-02", source=None)
    world.pack_out(capsys)
    world.answer()
    world.idea_path().write_text(world.idea_path().read_text().replace("created: 2026-11-01", "created: [2026, 11]\ncreated: x"))
    rc, report, err = world.apply(capsys)
    assert rc == 0 and report["written"] == ["Idea - Placeholder second"], err
    assert report["skipped"][0]["name"] == IDEA


@pytest.mark.parametrize("which,content,code", [("pack", b"{not json", 2), ("pack", b"\xff\xfe", 2), ("pack", b'{"version": 1, "week": "2026-W49", "ideas": {"x": {}}}', 2),
                                                ("model", b"{not json", 8), ("model", b"\xff\xfe", 8), ("model", b"[]", 8)])
def test_malformed_pack_and_model_files(world, capsys, which, content, code):
    world.pack_out(capsys)
    world.answer()
    (world.pack if which == "pack" else world.model).write_bytes(content)
    before = world.snapshot()
    rc, report, _ = world.apply(capsys)
    assert rc == code and report["result"] == "error" and world.snapshot() == before


def test_slots_without_why_drafted_count_as_drafted(world, capsys):
    world.add_idea(IDEA, body=f"Body.\n\n## Why and why not\n\n<!-- slot: why -->\n{WHY}\n<!-- /slot: why -->\n")
    rc, summary = world.pack_out(capsys)
    assert rc == 3 and summary["packed"] == []
    data = pw.WeeklyData(WEEK, "2026-11-30", TODAY, TODAY, False)
    pw.collect_ideas(world.cfg, pw.parse_week(WEEK), data)
    assert any("holds Why and why not slots but no why_drafted" in h for h in data.hygiene)


def test_body_edit_since_the_pack_is_skipped_but_a_frontmatter_edit_is_not(world, capsys):
    world.add_idea("Idea - Placeholder second", created="2026-11-02", source=None)
    world.pack_out(capsys)
    world.answer()
    world.idea_path().write_text(world.idea_path().read_text().replace("one small thing", "two small things"))
    second = world.idea_path("Idea - Placeholder second")
    second.write_text(second.read_text().replace("status: exploring\n", "status: exploring\ntags: [placeholder]\n"))
    rc, report, err = world.apply(capsys)
    assert rc == 0 and report["written"] == ["Idea - Placeholder second"], err
    assert report["skipped"] == [{"name": IDEA, "reason": "the idea's text changed since the pack; it is drafted from the new text next time"}]


def test_duplicate_idea_basenames_are_skipped_and_reported(world, capsys):
    (world.vault / "Notes/Projects/Ideas/Sub").mkdir()
    world.write(f"Notes/Projects/Ideas/Sub/{IDEA}.md", idea_text(created="2026-10-01"))
    world.add_idea("Idea - Placeholder second", created="2026-11-02", source=None)
    rc, summary = world.pack_out(capsys)
    assert rc == 0 and summary["packed"] == ["Idea - Placeholder second"]
    assert summary["skipped"] == [{"name": IDEA, "reason": "more than one idea note has this name; rename one"}]


# =================================================================== report week, budget and a failed write
def test_monday_morning_run_applies_the_sunday_pack_and_anything_else_is_refused(world, capsys):
    world.pack_out(capsys)
    world.answer()
    before = world.snapshot()
    rc, report, _ = world.apply(capsys, "--now", "2026-12-06T17:00")   # before Sunday 18:00: the report week is still W48
    assert rc == 2 and "not the report week 2026-W48" in report["reason"] and world.snapshot() == before
    rc, report, err = world.apply(capsys, "--now", "2026-12-07T08:30")
    assert rc == 0 and report["written"] == [IDEA], err


def test_budget_shrinks_by_the_ideas_drafted_this_week(world, capsys):
    world.add_idea("Idea - Placeholder done", created="2026-09-01", source=None, extra="why_drafted: 2026-12-01\n")
    for i in range(3):
        world.add_idea(f"Idea - Placeholder {i}", created=f"2026-10-0{i + 1}", source=None)
    rc, summary = world.pack_out(capsys)
    assert rc == 0 and summary["packed"] == ["Idea - Placeholder 0", "Idea - Placeholder 1"]
    assert summary["waiting"] == ["Idea - Placeholder 2", IDEA]


def test_failed_write_reports_nothing_written(world, capsys, monkeypatch):
    world.pack_out(capsys)
    world.answer()

    def stale(*a, **k):
        raise pc.PortfolioError(7, "changed under the plan")

    monkeypatch.setattr(pi, "run_plan", stale)
    rc, report, _ = world.apply(capsys)
    assert rc == 7 and report["written"] == [] and report["result"] == "error"


# =================================================================== bracketed inline fields, private and excluded ideas and projects
@pytest.mark.parametrize("text", ["It helps [status:: dropped] judges.", "Fast (due:: 2026-12-01) win.", "key:: value"])
def test_strict_refuses_every_inline_field(text):
    assert "inline field" in pw.find_refusal_reasons(text, strict=True)


def test_private_idea_is_never_packed_and_takes_no_slot(tmp_path, capsys):
    world = World(tmp_path, ideas_cfg="[ideas]\nwhy_per_week = 1\n")
    world.add_idea(IDEA, extra="private: true\n")
    world.add_idea("Idea - Placeholder second", created="2026-11-02", source=None)
    rc, summary = world.pack_out(capsys)
    assert rc == 0 and summary["packed"] == ["Idea - Placeholder second"] and summary["waiting"] == []
    assert summary["skipped"] == [{"name": IDEA, "reason": "private"}]


def test_idea_in_an_excluded_folder_is_never_packed(tmp_path, capsys):
    world = World(tmp_path, ideas_cfg='[ideas]\nexclude_dirs = ["Notes/Projects/Ideas/Closed"]\n')
    (world.vault / "Notes/Projects/Ideas/Closed").mkdir()
    world.idea_path().rename(world.vault / "Notes/Projects/Ideas/Closed" / f"{IDEA}.md")
    rc, summary = world.pack_out(capsys)
    assert rc == 3 and summary["packed"] == [] and summary["skipped"] == [{"name": IDEA, "reason": "in an excluded folder"}]


def test_private_or_excluded_project_page_gives_no_project_block(tmp_path, capsys):
    world = World(tmp_path)
    world.write("Notes/Projects/Project - Alpha.md", ALPHA.replace("status: active\n", "status: active\nprivate: true\n"))
    world.pack_out(capsys)
    assert json.loads(world.pack.read_text())["ideas"][IDEA]["project"] is None
    world = World(tmp_path / "second", ideas_cfg='[ideas]\nexclude_dirs = ["Notes/Projects/Restricted"]\n')
    (world.vault / "Notes/Projects/Restricted").mkdir()
    (world.vault / "Notes/Projects/Project - Alpha.md").rename(world.vault / "Notes/Projects/Restricted/Project - Alpha.md")
    world.pack_out(capsys)
    assert json.loads(world.pack.read_text())["ideas"][IDEA]["project"] is None


# =================================================================== fences in containers, dot folders behind symlinks, late-run week accounting
@pytest.mark.parametrize("text,reason", [("> ~~~dataviewjs", "fence line"), (">  > ```", "fence line"), ("> [!note]\n> ```js", "fence line"),
                                         ("- ~~~", "fence line"), ("> status:: dropped", "inline field")])
def test_strict_refuses_fences_and_fields_inside_containers(text, reason):
    assert reason in pw.find_refusal_reasons(text, strict=True)


def test_symlinked_note_into_a_dot_folder_is_not_evidence(world, capsys):
    (world.vault / ".config-dir").mkdir()
    (world.vault / ".config-dir" / "Note - Dot.md").write_text(f"Links [[{IDEA}]] from a dot folder.\n")
    link = world.vault / "Clippings" / "Clip - Via link.md"
    link.symlink_to(world.vault / ".config-dir" / "Note - Dot.md")
    assert not pi.is_evidence_path(world.cfg, link)
    assert "Clip - Via link" not in packed_notes(world, capsys)


def run_at(world: World, capsys, today: str, now: str, *args: str) -> tuple[int, dict]:
    rc = pf.main(["--config", str(world.cfg_path), "--today", today, "idea-why", "--now", now, *args, "--json"])
    return rc, json.loads(capsys.readouterr().out)


def test_monday_run_counts_against_the_sunday_report_week(tmp_path, capsys):
    world = World(tmp_path, ideas_cfg="[ideas]\nwhy_per_week = 1\n")
    world.add_idea("Idea - Placeholder second", created="2026-11-02", source=None)
    rc, summary = run_at(world, capsys, "2026-12-07", "2026-12-07T08:00", "--pack-out", str(world.pack))
    assert rc == 0 and summary["week"] == WEEK and summary["packed"] == [IDEA]
    world.answer()
    rc, report = run_at(world, capsys, "2026-12-07", "2026-12-07T08:30", "--from-pack", str(world.pack), "--model-pack", str(world.model), "--apply")
    assert rc == 0 and report["written"] == [IDEA]
    assert pc.Page.read(world.idea_path()).get("why_drafted") == "2026-12-06"            # a real date in the week it counts against
    assert "- project-portfolio | [[" in (world.vault / "Daily Notes" / "2026-12-07.md").read_text()   # logged on the day it ran
    rc, summary = run_at(world, capsys, "2026-12-07", "2026-12-07T09:00", "--pack-out", str(world.pack))
    assert rc == 3 and summary["week"] == WEEK and summary["packed"] == []              # a retry on Monday: W49's one slot is used
    rc, summary = run_at(world, capsys, "2026-12-13", "2026-12-13T19:00", "--pack-out", str(world.pack))
    assert rc == 0 and summary["week"] == "2026-W50" and summary["packed"] == ["Idea - Placeholder second"]   # W50 keeps its slot

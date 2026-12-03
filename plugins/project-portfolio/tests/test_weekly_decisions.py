"""Phase 6c, plan §4.3 and §7 row I: the decisions grammar (d1–d30), the scan of weekly files and replies, the ledger-keyed
application, the crash re-run, the quiet-file rule and ``decisions --mark``."""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import portfolio as pf  # noqa: E402
import portfolio_core as pc  # noqa: E402
import portfolio_decisions as pd  # noqa: E402
import portfolio_lessons as pl  # noqa: E402
import portfolio_weekly as pw  # noqa: E402
from test_weekly import NOW, TODAY, W49, git, make_vault, note, project  # noqa: E402


def collect(cfg: Path, today: str = TODAY) -> pw.WeeklyData:
    c = pc.load_config(cfg)
    return pw.collect(c, W49, None, today, None)

LATER = "2026-12-06T19:00"   # an hour after the report: every file written at render time is quiet


def run(cfg: Path, *args: str, capsys, today: str = TODAY) -> tuple[int, str, str]:
    rc = pf.main(["--config", str(cfg), "--today", today, *args])
    out = capsys.readouterr()
    return rc, out.out, out.err


def render(vault: Path, cfg: Path, capsys) -> Path:
    rc, _, err = run(cfg, "weekly", "--now", NOW, "--apply", capsys=capsys)
    assert rc == 0, err
    return vault / "Notes/Projects/Weekly/Weekly 2026-W49.md"


def add_lines(report: Path, *lines: str, tick: tuple[int, ...] = ()) -> None:
    text = report.read_text()
    text = text.replace("\n- \n", "\n" + "".join(f"- {ln}\n" for ln in lines) + "- \n")
    for n in tick:
        text = text.replace(f"- [ ] {n} ·", f"- [x] {n} ·")
    report.write_text(text)


def context(cfg: Path, week: str | None = "2026-W49", proposals: dict | None = None) -> pd.Context:
    c = pc.load_config(cfg)
    index = pc.NoteIndex.build(c, pc.note_dirs_for(c, pc.NOTE_TYPES))
    return pd.Context(c, week, proposals or {}, index, pd.Source("file", "Weekly 2026-W49", week, None, 0))


def parse(cfg: Path, line: str, **kw):
    return pd.parse_decision(line, context(cfg, **kw), "k", 1)


def daily(vault: Path) -> str:
    return (vault / "Daily Notes" / f"{TODAY}.md").read_text()


def ledger(vault: Path) -> dict:
    return json.loads((vault / "Notes/Projects/Weekly/.decisions-ledger.json").read_text())


# ------------------------------------------------------------------ grammar: d1–d30 (52)
@pytest.mark.parametrize("line,kind,page,args", [
    ("status Example paused until 2027-01-15: waiting on a partner", "status", "Project - Example", {"status": "paused", "until": "2027-01-15", "reason": "waiting on a partner"}),   # d1
    ("status [[Project - Example]] icebox until the review is done: later", "status", "Project - Example", {"status": "icebox", "until": "the review is done", "reason": "later"}),  # d2
    ("status [[Project - Example]] active: back on", "status", "Project - Example", {"status": "active", "until": "", "reason": "back on"}),   # d3
    ("milestone [[Project - Example]]: ship M2", "milestone", "Project - Example", {"text": "ship M2"}),   # d4
    ("archive [[Project - Done]]: done", "archive", "Project - Done", {"reason": "done"}),   # d5
    ("idea [[Old idea]] keep", "note", "Old idea", {"status": "exploring", "reason": "kept in weekly"}),   # d6
    ("idea [[New idea]] park until 2027-03-01: quiet", "note", "New idea", {"status": "parked", "revive_when": "2027-03-01", "reason": "quiet"}),   # d7
    ("idea [[New idea]] park until the quarter ends", "note", "New idea", {"status": "parked", "revive_when": "the quarter ends", "reason": "weekly decision"}),
    ("idea [[New idea]] drop: dup", "note", "New idea", {"status": "dropped", "reason": "dup"}),   # d8
    ("idea [[New idea]] promote: [[Project - Example]] milestone first cut", "note", "New idea",
     {"status": "promoted", "project": "Project - Example", "promoted_to": "[[Project - Example]]", "milestone": "first cut", "reason": "promoted in weekly"}),   # d9
    ("task [[Stale task]] drop: old", "note", "Stale task", {"status": "dropped", "reason": "old"}),   # d10
    ("task [[Fresh task]] done", "note", "Fresh task", {"status": "done", "reason": "weekly decision"}),
    ("task [[Fresh task]] todo", "note", "Fresh task", {"status": "todo", "reason": "weekly decision"}),
    ("task [[Fresh task]] keep", "note", "Fresh task", {"keep": True, "reason": "kept in weekly"}),
    ("lesson [[Measure from entry]] promote to repo-agents", "note", "Measure from entry", {"status": "approved", "promote_to": "repo-agents", "reason": "approved in weekly"}),  # d11
    ("lesson [[Measure from entry]] drop: no", "note", "Measure from entry", {"status": "dropped", "reason": "no"}),
    ("plan [[Project - Example]]: finish the parser first", "plan", "Project - Example", {"text": "finish the parser first"}),   # d12
    ("move [[Fresh task]] to [[Project - Shared]]", "move", "Fresh task", {"project": "Project - Shared"}),   # d13
    ("route 17 to alpha", "route", "", {"item": 17, "scope": "alpha"}),   # d14
    ("candidate [[Program - Tooling]] no", "suppress", "Program - Tooling", {"target": "page"}),   # d15
    ("tasks [[Project - Cold]] keep", "batch", "Project - Cold", {"status": "keep", "reason": "weekly decision"}),   # d16
    ("tasks [[Project - Cold]] drop: iceboxed", "batch", "Project - Cold", {"status": "drop", "reason": "iceboxed"}),
    ("task Add the widget to the list drop: dup", "note", "Add the widget to the list", {"status": "dropped", "reason": "dup"}),   # d19a
    ("idea Add custom thinking to the example skills keep", "note", "Add custom thinking to the example skills", {"status": "exploring", "reason": "kept in weekly"}),
    ("STATUS example Paused until 2027-01-15", "status", "Project - Example", {"status": "paused", "until": "2027-01-15", "reason": "weekly decision"}),   # case
    ("- idea [[Old idea]] keep", "note", "Old idea", {"status": "exploring", "reason": "kept in weekly"}),   # bullet
    ("• idea  [[Old idea]]   keep", "note", "Old idea", {"status": "exploring", "reason": "kept in weekly"}),   # bullet and spaces
    ("status “Example” paused until 2027-01-15: smart quotes", "status", "Project - Example", {"status": "paused", "until": "2027-01-15", "reason": "smart quotes"}),
    ("plan [[Project - Example]]: use an em—dash", "plan", "Project - Example", {"text": "use an em-dash"}),
])
def test_grammar_recognised_lines(tmp_path, line, kind, page, args):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Tasks/Add the widget to the list.md").write_text(note("task", "Add the widget to the list", "todo", "Project - Example", "2026-01-01"))
    (vault / "Notes/Projects/Ideas/Add custom thinking to the example skills.md").write_text(
        note("idea", "Add custom thinking to the example skills", "inbox", "Project - Example", "2026-01-01"))
    r = parse(cfg, line)
    assert isinstance(r, pd.Decision), r
    assert (r.kind, r.page, r.args) == (kind, page, args)


@pytest.mark.parametrize("line,message", [
    ("status Example paused: no until", "needs until"),   # d1 missing until
    ("status Example icebox", "needs until"),
    ("idea [[Nope]] keep", "page not found"),   # d21
    ("status [[Project - Example]] running: x", "not a status"),   # d22
    ("status [[Project - Example]] archived: x", "not a status"),
    ("keep [[X]]", "line shape not recognised"),   # d23
    ("idea [[New idea]] drop", "needs a reason"),
    ("task [[Fresh task]] drop", "needs a reason"),
    ("lesson [[Measure from entry]] drop", "needs a reason"),
    ("archive [[Project - Done]]", "needs a reason"),
    ("lesson [[Measure from entry]] promote to blog", "promote needs"),
    ("idea [[New idea]] promote: nowhere", "promote needs"),
    ("route 17 to drop", "not a scope: drop"),   # d14 refusals
    ("route 17 to drop it", "not a scope: drop it"),
    ("route 17 to idea", "not a scope: idea"),
    ("route 17 to todo", "not a scope: todo"),
    ("route seventeen to alpha", "route needs"),
    ("move [[Fresh task]] nowhere", "move needs"),
    ("move [[Fresh task]] to [[Nope]]", "page not found"),
    ("candidate [[Program - Tooling]] yes", "a split is done by hand with set-program; say no to suppress"),
    ("candidate [[Program - Tooling]] maybe", "candidate takes only"),
    ("tasks [[Project - Cold]] drop", "tasks needs"),
    ("milestone [[Project - Example]] ship M2", "milestone needs"),
    ("plan [[Project - Example]] no colon", "plan needs"),
    ("ok 99", "no proposal 99 in 2026-W49"),   # d17
    ("7 drop: x", "no proposal 7 in 2026-W49"),
    ("idea Nick keep", "ambiguous"),
])
def test_grammar_unknown_lines(tmp_path, line, message):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Ideas/Alias one.md").write_text(note("idea", "Alias one", "inbox", "Project - Example", "2026-01-01").replace("created:", "aliases:\n  - Nick\ncreated:"))
    (vault / "Notes/Projects/Ideas/Alias two.md").write_text(note("idea", "Alias two", "inbox", "Project - Example", "2026-01-01").replace("created:", "aliases:\n  - Nick\ncreated:"))
    r = parse(cfg, line)
    rs = r if isinstance(r, list) else [r]
    assert all(isinstance(x, pd.UnparsedLine) for x in rs), rs
    assert message in rs[0].message, rs[0].message


def test_grammar_ambiguity_names_both_pages(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Ideas/Alias one.md").write_text(note("idea", "Alias one", "inbox", "Project - Example", "2026-01-01").replace("created:", "aliases:\n  - Nick\ncreated:"))
    (vault / "Notes/Projects/Ideas/Alias two.md").write_text(note("idea", "Alias two", "inbox", "Project - Example", "2026-01-01").replace("created:", "aliases:\n  - Nick\ncreated:"))
    r = parse(cfg, "idea Nick keep")
    assert isinstance(r, pd.UnparsedLine) and "Alias one" in r.message and "Alias two" in r.message


def test_grammar_skips(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    assert parse(cfg, "- ").reason == "empty"   # d20
    assert parse(cfg, "").reason == "empty"
    assert parse(cfg, "idea [[Old idea]] keep · applied 2026-12-01").reason == "marked"   # d24
    assert parse(cfg, "status Example active · already so").reason == "marked"


def test_ok_expands_to_the_weeks_proposals_and_retargets(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    props = {1: pw.Proposal(1, "idea", "idea [[Old idea]] park until 2027-03-06: in inbox since September 2026", "h1"),
             2: pw.Proposal(2, "idea", "idea [[New idea]] keep", "h2"), 3: pw.Proposal(3, "task", "task [[Stale task]] drop: untouched since 2026-02-18", "h3")}
    r = parse(cfg, "ok 1,3", proposals=props)
    assert [x.page for x in r] == ["Old idea", "Stale task"] and all(isinstance(x, pd.Decision) for x in r)
    assert len({x.key for x in r}) == 2   # one key per expanded proposal
    r = parse(cfg, "ok all", proposals=props)
    assert [x.page for x in r] == ["Old idea", "New idea", "Stale task"]
    r = parse(cfg, "ok 1 3", proposals=props)
    assert len(r) == 2
    r = parse(cfg, "2 drop: duplicate", proposals=props)   # d17 retarget
    assert isinstance(r, pd.Decision) and r.page == "New idea" and r.args["status"] == "dropped" and r.args["reason"] == "duplicate"
    r = parse(cfg, "3 keep", proposals=props)
    assert isinstance(r, pd.Decision) and r.args.get("keep") is True
    r = parse(cfg, "ok x", proposals=props)
    assert isinstance(r[0], pd.UnparsedLine) and "numbers or all" in r[0].message


def test_ok_without_a_required_reason_is_unknown(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    props = {1: pw.Proposal(1, "idea", "idea [[Old idea]] drop", "h")}
    r = parse(cfg, "ok 1", proposals=props)
    assert isinstance(r[0], pd.UnparsedLine) and "needs a reason" in r[0].message


def test_numbered_lines_in_a_reply_to_an_unknown_mail_are_unknown(tmp_path):   # d30
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    r = parse(cfg, "ok 1", week=None)
    assert isinstance(r[0], pd.UnparsedLine) and "unknown mail" in r[0].message
    r = parse(cfg, "2 drop: x", week=None)
    assert isinstance(r, pd.UnparsedLine) and "unknown mail" in r.message
    assert isinstance(parse(cfg, "idea [[Old idea]] keep", week=None), pd.Decision)   # other lines still apply


def test_looks_like_decision_is_the_model_pack_recogniser():
    assert pd.looks_like_decision("status [[X]] paused until 2027-01-01") and pd.looks_like_decision("- ok 1,3") and pd.looks_like_decision("2 drop: x")
    assert pd.looks_like_decision("- [x] 1 · idea [[X]] keep")
    assert not pd.looks_like_decision("The status of the project is good") and not pd.looks_like_decision("2026 was a year")
    with pytest.raises(pc.PortfolioError) as e:
        pw.load_model_pack(json.dumps({"headline": "ok 1,3"}), None)
    assert "grammar recognises" in str(e.value)


# -------------------------------------------------------------- scanning a weekly file
def test_scan_reads_only_after_the_marker_and_outside_fences(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    text = report.read_text()
    text = text.replace("## 2. Active projects", "## 2. Active projects\n\n- idea [[Old idea]] keep\n")   # before the marker: ignored (d29)
    text = text.replace("\n- \n", "\n- idea [[Old idea]] keep\n\n```\n- idea [[New idea]] keep\n```\n\n- task [[Fresh task]] done\n- \n")
    report.write_text(text)
    c = pc.load_config(cfg)
    sc = pd.scan_weekly_text(c, report, text, pd.load_ledger(c)[0], pc.NoteIndex.build(c, pc.note_dirs_for(c, pc.NOTE_TYPES)))
    assert [r.page for r in sc.results] == ["Old idea", "Fresh task"] and [r.ordinal for r in sc.results] == [1, 1]   # ordinal = nth occurrence of that text


def test_scan_duplicate_line_in_one_block_is_skipped(tmp_path, capsys):   # d26
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[Old idea]] keep", "Idea [[Old idea]]  keep")
    c = pc.load_config(cfg)
    sc = pd.scan_weekly_text(c, report, report.read_text(), pd.load_ledger(c)[0], pc.NoteIndex.build(c, pc.note_dirs_for(c, pc.NOTE_TYPES)))
    assert isinstance(sc.results[0], pd.Decision) and isinstance(sc.results[1], pd.SkippedLine) and sc.results[1].reason == "duplicate"


def test_scan_unmarked_or_mismatched_marker_reads_nothing(tmp_path, capsys):   # d29
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[Old idea]] keep")
    text = report.read_text()
    c = pc.load_config(cfg)
    index = pc.NoteIndex.build(c, pc.note_dirs_for(c, pc.NOTE_TYPES))
    bad = text.replace("<!-- decisions 2026-W49", "<!-- decisions 2026-W48")
    sc = pd.scan_weekly_text(c, report, bad, pd.load_ledger(c)[0], index)
    assert sc.results == [] and any("unmarked block" in h for h in sc.hygiene)
    sc = pd.scan_weekly_text(c, report, text, pd.load_ledger(c)[0], index)
    assert len(sc.results) == 1


def test_ticked_proposal_counts_as_ok_n_and_edited_or_misplaced_ticks_are_hygiene(tmp_path, capsys):   # d18, d19
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    led = ledger(vault)
    first = led["proposals"]["2026-W49"]["1"]["line"]
    add_lines(report, tick=(1,))
    text = report.read_text()
    text = text.replace("- [ ] 2 ·", "- [x] 2 · edited").replace("\n- \n", "\n- [x] 9 · idea [[Old idea]] keep\n- \n")
    report.write_text(text)
    c = pc.load_config(cfg)
    sc = pd.scan_weekly_text(c, report, text, led, pc.NoteIndex.build(c, pc.note_dirs_for(c, pc.NOTE_TYPES)))
    decisions = [r for r in sc.results if isinstance(r, pd.Decision)]
    assert len(decisions) == 1 and decisions[0].line == first and decisions[0].ordinal == 1
    assert any("ticked proposal 2 does not match" in h for h in sc.hygiene) and any("outside the Proposed block" in h for h in sc.hygiene)
    unticked = [r for r in sc.results if isinstance(r, pd.SkippedLine) and r.reason == "unticked"]
    assert not unticked   # unticked boxes are not results at all


# ----------------------------------------------------------------- application (6)
def test_apply_writes_pages_daily_lines_markers_and_the_ledger_last(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path)
    report = render(vault, cfg, capsys)
    add_lines(report, "status Example paused until 2027-01-15: waiting", "idea [[New idea]] park until 2027-03-01: quiet", "plan [[Project - Example]]: finish the runner",
              "route 17 to alpha", "status [[Project - Example]] running: x")
    order: list[list[str]] = []
    real = pc.write_changes

    def spy(changes):
        order.append([c.path.name for c in changes])
        real(changes)
    monkeypatch.setattr(pd, "write_changes", spy)
    rc, out, err = run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)
    assert rc == 0, err
    summary = json.loads(out)
    assert summary["applied"] == 3 and summary["not_understood"] == 1 and summary["routes"] == [
        {"item": 17, "scope": "alpha", "key": summary["routes"][0]["key"], "source": "file:Weekly 2026-W49", "week": "2026-W49", "line": "route 17 to alpha"}]
    assert all(names[-1] == ".decisions-ledger.json" for names in order if len(names) > 1)   # the ledger closes every set
    text = report.read_text()
    assert "status Example paused until 2027-01-15: waiting · applied 2026-12-06" in text
    assert "status [[Project - Example]] running: x · not understood: not a status: running" in text
    assert "- route 17 to alpha\n" in text   # no marker until --mark
    page = (vault / "Notes/Projects/Project - Example.md").read_text()
    assert "status: paused" in page and 'revive_when: "2027-01-15"' in page and "- [ ] 2026-12-06 (weekly): finish the runner" in page
    d = daily(vault)
    assert "| [[Project - Example]] | status: active → paused | waiting | user via weekly" in d
    assert "- weekly | decisions | 3 applied, 1 not understood | [[Weekly 2026-W49]]" in d
    led = ledger(vault)
    assert len(led["keys"]) == 4 and {v["result"] for v in led["keys"].values()} == {"applied", "not understood"}
    assert summary["tag"].startswith("pre-weekly-decisions-2026-W49-")


def test_rerun_applies_nothing_and_a_force_rerender_keeps_the_markers(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] park until 2027-03-01: quiet")
    assert json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])["applied"] == 1
    again = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert again["applied"] == 0 and again["not_understood"] == 0 and again["skipped"] == []
    rc, _, err = run(cfg, "weekly", "--now", NOW, "--apply", "--force", capsys=capsys)
    assert rc == 0 and "· applied 2026-12-06" in report.read_text() and daily(vault).count("[[New idea]]") == 1   # --force never applies


def test_already_so_and_duplicate_markers(tmp_path, capsys):   # d26, d27
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "status Example active", "task [[Fresh task]] keep", "task [[Fresh task]] keep")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    text = report.read_text()
    assert "- status Example active · already so" in text and text.count("· duplicate") == 1 and text.count("task [[Fresh task]] keep · applied") == 1
    assert summary["applied"] == 1 and [s["result"] for s in summary["skipped"]] == ["already so", "duplicate"]
    page = (vault / "Notes/Projects/Project - Example.md").read_text()
    assert "| status: active | status: active | weekly decision |" not in page   # no new row for a status already so


def test_batch_uses_the_frozen_paths_and_one_daily_line(tmp_path, capsys):   # d16
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    frozen = ledger(vault)["batches"]["2026-W49"]["Project - Cold"]
    (vault / "Notes/Projects/Tasks/Cold later.md").write_text(note("task", "Cold later", "todo", "Project - Cold", "2026-12-06"))   # open today, not frozen
    add_lines(report, "tasks [[Project - Cold]] drop: iceboxed")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 1
    for rel in frozen:
        assert "\nstatus: dropped\n" in (vault / rel).read_text() and "| status: inbox | status: dropped | iceboxed | user via weekly |" in (vault / rel).read_text()
    assert "\nstatus: todo\n" in (vault / "Notes/Projects/Tasks/Cold later.md").read_text()
    d = daily(vault)
    assert d.count("- project-portfolio | tasks | [[Project - Cold]] | dropped 1 | iceboxed | user via weekly") == 1 and d.count("[[Cold task]]") == 0


def test_batch_keep_writes_kept_rows_and_is_idempotent_for_the_day(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "tasks [[Project - Cold]] keep")
    assert json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])["applied"] == 1
    assert "| kept: inbox | kept: inbox | weekly decision | user via weekly |" in (vault / "Notes/Projects/Tasks/Cold task.md").read_text()
    report2 = report.read_text().replace("tasks [[Project - Cold]] keep · applied 2026-12-06", "tasks [[Project - Cold]] keep")
    report.write_text(report2)
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 1 and summary["skipped"] == []   # d28: the key is in the ledger; the marker is rewritten from it, and reported with the line
    assert "tasks [[Project - Cold]] keep · applied 2026-12-06" in report.read_text() and "| kept: inbox |" in (vault / "Notes/Projects/Tasks/Cold task.md").read_text()


def test_suppress_writes_suppressed_json_and_the_weekly_drops_the_candidate(tmp_path, capsys):   # d15
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    assert any(c.name == "Project - Cold" for c in collect(cfg).revive_candidates)
    add_lines(report, "candidate [[Project - Cold]] no")
    assert json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])["applied"] == 1
    assert json.loads((vault / "Notes/Projects/Weekly/suppressed.json").read_text()) == {"revive:Project - Cold": "2027-03-06"}   # icebox: its revive line
    assert not any(c.name == "Project - Cold" for c in collect(cfg).revive_candidates)   # until 2027-03-06
    assert any(c.name == "Project - Cold" for c in collect(cfg, today="2027-03-07").revive_candidates)
    assert "candidate [[Project - Cold]] no · applied" in report.read_text()


# ------------------------------------------------------------ candidate: namespaced suppression keys (6)
def test_candidate_no_key_follows_the_pages_state(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    sup = vault / "Notes/Projects/Weekly/suppressed.json"
    report = render(vault, cfg, capsys)
    sup.write_text(json.dumps({"Project - Frozen": "2027-02-01", "structure:Project - Shared": "2026-12-05"}))   # a legacy key; an expired one
    add_lines(report, "candidate [[Project - Example]] no", "candidate [[Program - Work]] no", "candidate [[Project - Cold]] no", "candidate [[Project - Done]] no",
              "candidate [[Parked passed]] no", "candidate [[New idea]] no")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 4
    assert json.loads(sup.read_text()) == {"structure:Project - Example": "2027-03-06", "structure:Program - Work": "2027-03-06",
                                           "revive:Project - Cold": "2027-03-06", "revive:Parked passed": "2027-03-06",
                                           "revive:Project - Frozen": "2027-02-01"}   # the legacy key rewritten as revive:, the expired one dropped
    text = report.read_text()
    assert "candidate [[Project - Example]] no · applied 2026-12-06 · structure suppressed until 2027-03-06\n" in text
    assert "candidate [[Project - Cold]] no · applied 2026-12-06 · revive suppressed until 2027-03-06 (page is icebox now)\n" in text
    assert "candidate [[Parked passed]] no · applied 2026-12-06 · revive suppressed until 2027-03-06 (page is parked idea now)\n" in text
    assert "candidate [[Project - Done]] no · not understood: Project - Done is completed: no candidate list proposes it" in text
    assert "candidate [[New idea]] no · not understood: New idea is a inbox idea: only a parked idea has a revive line" in text
    d = daily(vault)
    assert "[[Project - Example]] | candidate: structure suppressed until 2027-03-06 |" in d
    assert "[[Project - Cold]] | candidate: revive suppressed until 2027-03-06 (page is icebox now) |" in d
    assert not any(c.name == "Parked passed" for c in collect(cfg).revive_candidates)
    again = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])   # the markers with a detail read as marked
    assert again["applied"] == 0 and again["unknown"] == []


def test_name_only_program_shows_one_line_and_every_count_agrees(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    c = pc.load_config(cfg)
    warn = "WARN | Program - Work | program | program with 1 active child (leaves or nested programs)"
    assert warn in [f.format() for f in pw.lint_vault(c, None)]
    rc, out, err = run(cfg, "weekly", "--now", NOW, "--apply", "--json", capsys=capsys)
    assert rc == 0, err
    total = json.loads(out)["lint_total"]
    report = (vault / "Notes/Projects/Weekly/Weekly 2026-W49.md").read_text()
    hygiene = report.split("## 9. ", 1)[1].split("\n## ", 1)[0]
    assert "- [[Program - Work]] has one child, [[Project - Also Shared]]." in hygiene and "program with 1 active child" not in report
    assert f"Lint: {total} finding(s)" in hygiene and f"· hygiene {total}" in report and f"| hygiene {total}" in daily(vault)
    assert total == len(pw.lint_vault(c, None)) - sum(1 for f in pw.lint_vault(c, None) if pw.is_program_children_warning(f))


def test_lint_cap_never_hides_errors_behind_covered_warnings(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    c = pc.load_config(cfg)
    data = collect(cfg)
    programs = [f"Program - Solo {i}" for i in range(10)]
    data.projects = [p for p in data.projects if p.type != "program"] + [
        pw.ProjectInfo(name, "program", None, "work", None, "", "", "", None, [], [], "", "", f"Notes/Projects/{name}.md") for name in programs]
    found = [pw.Finding("WARN", name, "program", "program with 0 active children (leaves or nested programs)") for name in programs]
    found += [pw.Finding("ERROR", "Project - Old", "history", "no history row for status"), pw.Finding("ERROR", "Project - Done", "history", "no history row for status")]
    assert c.weekly.hygiene_cap == 10
    pw.settle_lint(c, found, data)
    assert data.lint_total == 2 and data.lint == ["ERROR | Project - Old | history | no history row for status", "ERROR | Project - Done | history | no history row for status"]
    assert "Lint: 2 finding(s):" in pw.render_hygiene(c, data) and pw.deterministic_headline(data).endswith("hygiene 2")
    data.projects = [p for p in data.projects if p.name != "Program - Solo 0"]   # neither listed nor held: its warning stays
    data.structure_suppressed = {"structure:Program - Solo 1": "2027-03-06"}
    pw.settle_lint(c, found, data)
    assert data.lint_total == 3 and data.lint[0].startswith("WARN | Program - Solo 0 |")


def test_candidate_exact_basename_wins_and_a_tie_is_ambiguous(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    P, I = vault / "Notes/Projects", vault / "Notes/Projects/Ideas"
    (P / "Project - Billing.md").write_text(project("Billing", program="Program - Work", area="work"))
    (I / "Billing.md").write_text(note("idea", "Billing", "parked", "Project - Example", "2026-06-01", revive_when="2027-06-01"))
    (P / "Project - Gizmo.md").write_text(project("Gizmo", program="Program - Work", area="work"))
    (I / "Gizmo note.md").write_text(note("idea", "Gizmo note", "parked", "Project - Example", "2026-06-01", aliases="Gizmo"))
    assert parse(cfg, "candidate [[Billing]] no").args == {"target": "idea"} and parse(cfg, "candidate [[Billing]] no").page == "Billing"
    got = parse(cfg, "candidate Project - Billing no")
    assert (got.page, got.args) == ("Project - Billing", {"target": "page"})
    tie = parse(cfg, "candidate [[Gizmo]] no")
    assert isinstance(tie, pd.UnparsedLine) and tie.message == "ambiguous: Project - Gizmo (page), Gizmo note (idea)"
    report = render(vault, cfg, capsys)
    add_lines(report, "candidate [[Billing]] no", "candidate [[Project - Waiting]] no")
    assert json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])["applied"] == 2
    sup = json.loads((vault / "Notes/Projects/Weekly/suppressed.json").read_text())
    assert sup == {"revive:Billing": "2027-03-06", "revive:Project - Waiting": "2027-03-06"}
    assert "candidate [[Project - Waiting]] no · applied 2026-12-06 · revive suppressed until 2027-03-06 (page is paused now)" in report.read_text()


def test_suppress_key_raises_the_targets_own_error(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    c = pc.load_config(cfg)
    with pytest.raises(pc.PortfolioError) as e:
        pd.suppress_key(c, "Project - Nowhere", target="page")
    assert "no page named" in str(e.value) and "idea" not in str(e.value)
    page = vault / "Notes/Projects/Project - Example.md"
    page.write_text("---\ntype: [unclosed\n---\n")
    with pytest.raises(pc.PortfolioError) as e:
        pd.suppress_key(c, "Project - Example", target="page")
    assert "idea" not in str(e.value)


@pytest.mark.parametrize("bad", ["bytes", "mode"])
def test_unreadable_suppressed_json_aborts_with_4_not_a_line_outcome(tmp_path, capsys, bad):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    sup = vault / "Notes/Projects/Weekly/suppressed.json"
    if bad == "bytes":
        sup.write_bytes(b'{"revive:Project - Cold": "2027-01-01\xff"}')
    else:
        sup.write_text("{}")
        sup.chmod(0)
    add_lines(report, "candidate [[Project - Example]] no")
    try:
        rc, _, err = run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
        assert rc == 4 and "suppressed.json cannot be read" in err
        assert "not understood" not in report.read_text().split("candidate [[Project - Example]] no", 1)[1].split("\n", 1)[0]
        with pytest.raises(pc.PortfolioError) as e:
            pw.read_suppressed(pc.load_config(cfg))
        assert e.value.code == 4
    finally:
        sup.chmod(0o644)


def test_proposal_reference_matches_an_escaped_proposal_line(tmp_path, monkeypatch):
    # cleaning a link target removes every character escape_cell would change; with the cleaning off, a pipe reaches
    # escape_cell and the reference must still find the stored (escaped) line
    monkeypatch.setattr(pw, "clean_proposal_text", lambda text, link=True: text)
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    c = pc.load_config(cfg)
    data = collect(cfg)
    data.projects = [p for p in data.projects if p.type != "program"] + [
        pw.ProjectInfo("Program - Pipe|Name", "program", None, "work", None, "", "", "", None, [], [], "", "", "Notes/Projects/Program - Pipe|Name.md")]
    data.proposals = pw.build_proposals(c, W49, data)
    p = next(p for p in data.proposals if "Pipe" in p.line)
    assert p.line == "candidate [[Program - Pipe\\|Name]] no"   # escape_cell changed it
    line = next(ln for ln in pw.render_structure(c, data) if "Pipe" in ln)
    assert f"Proposal {p.n} in §10" in line




def test_ticked_candidate_proposal_silences_its_program_and_nothing_else(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    before = collect(cfg)
    cands = {p.line: p.n for p in before.proposals if p.kind == "candidate"}
    assert "candidate [[Program - Work]] no" in cands
    report = render(vault, cfg, capsys)
    add_lines(report, tick=(cands["candidate [[Program - Work]] no"],))
    assert json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])["applied"] == 1
    after = collect(cfg)
    assert sorted(p.line for p in after.proposals if p.kind == "candidate") == sorted(x for x in cands if "Program - Work" not in x)
    assert [c.name for c in after.revive_candidates] == [c.name for c in before.revive_candidates]   # the revive list is untouched
    assert "candidate [[Program - Work]] no" in [p.line for p in collect(cfg, today="2027-03-07").proposals]


def test_legacy_suppression_still_holds_a_revive_candidate(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    sup = vault / "Notes/Projects/Weekly/suppressed.json"
    sup.parent.mkdir(parents=True, exist_ok=True)
    sup.write_text(json.dumps({"Project - Cold": "2027-03-06"}))
    assert not any(c.name == "Project - Cold" for c in collect(cfg).revive_candidates)
    sup.write_text(json.dumps({"structure:Project - Cold": "2027-03-06"}))   # a structure key never silences a revive line
    assert any(c.name == "Project - Cold" for c in collect(cfg).revive_candidates)


def test_idea_promote_sets_the_milestone_too(tmp_path, capsys):   # d9
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] promote: [[Project - Shared]] milestone first cut")
    assert json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])["applied"] == 1
    idea = (vault / "Notes/Projects/Ideas/New idea.md").read_text()
    assert "\nstatus: promoted\n" in idea and 'promoted_to: "[[Project - Shared]]"' in idea and 'project: "[[Project - Shared]]"' in idea
    assert 'milestone: "first cut"' in (vault / "Notes/Projects/Project - Shared.md").read_text()


def test_s12_applied_since_last_and_not_understood_reach_the_next_render(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] park until 2027-03-01: quiet", "keep [[X]]")
    run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    rc, out, _ = run(cfg, "weekly", "--week", "2026-W50", "--now", "2026-12-13T18:00", capsys=capsys, today="2026-12-13")
    assert rc == 0 and "> Applied since last report: idea [[New idea]] park until 2027-03-01: quiet (2026-12-06)" in out
    assert "not understood 1" in out.split("<!-- /slot: headline -->")[0]


# ------------------------------------------------------------ crash re-run (7)
class Killed(BaseException):
    """Stands in for SIGKILL: no handler in the code under test catches it."""


KILL_WRITES = 12   # the writes one full run of the kill fixture makes: nine weekly-file sets, two reply sets, the final ledger write


def test_kill_fixture_write_count_is_pinned(tmp_path, capsys, monkeypatch):
    """The kill test parametrises every boundary of this count; when the write sequence changes, this fails first."""
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "status Example paused until 2027-01-15: waiting", "idea [[New idea]] park until 2027-03-01: quiet", "plan [[Project - Example]]: finish the runner",
              "task [[Fresh task]] keep", "tasks [[Project - Cold]] drop: iceboxed", "candidate [[Program - Tooling]] no", "keep [[X]]", "task [[Fresh task]] keep",
              "route 17 to alpha", tick=(1,))
    replies = tmp_path / "replies.json"
    replies.write_text(json.dumps([{"id": "r1", "body": "milestone [[Project - Example]]: ship M3\nlesson [[Measure from entry]] promote to memory", "outbox_id": 5, "week": "2026-W49"}]))
    real = pc.write_changes
    count = {"n": 0}

    def counting(changes):
        count["n"] += 1
        real(changes)
    monkeypatch.setattr(pd, "write_changes", counting)
    assert run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), capsys=capsys)[0] == 0
    assert count["n"] == KILL_WRITES
    count["n"] = 0
    assert run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), capsys=capsys)[0] == 0 and count["n"] == 0   # settled: nothing written; the pending route still reports (exit 0)


@pytest.mark.parametrize("kill_after", list(range(0, KILL_WRITES)))
def test_kill_between_any_two_writes_then_rerun_applies_each_decision_once(tmp_path, capsys, monkeypatch, kill_after):
    """Tick, typed lines, a batch, a suppress, a route, a duplicate, an unknown line and a two-line reply: killed before any
    write, a re-run applies each decision once and the ledger, markers, pages and daily lines end up identical."""
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "status Example paused until 2027-01-15: waiting", "idea [[New idea]] park until 2027-03-01: quiet", "plan [[Project - Example]]: finish the runner",
              "task [[Fresh task]] keep", "tasks [[Project - Cold]] drop: iceboxed", "candidate [[Program - Tooling]] no", "keep [[X]]", "task [[Fresh task]] keep",
              "route 17 to alpha", tick=(1,))
    replies = tmp_path / "replies.json"
    replies.write_text(json.dumps([{"id": "r1", "body": "milestone [[Project - Example]]: ship M3\nlesson [[Measure from entry]] promote to memory", "outbox_id": 5, "week": "2026-W49"}]))
    real = pc.write_changes
    count = {"n": 0}

    def killer(changes):
        if count["n"] == kill_after:
            raise Killed()
        count["n"] += 1
        real(changes)
    monkeypatch.setattr(pd, "write_changes", killer)
    with pytest.raises(Killed):
        pf.main(["--config", str(cfg), "--today", TODAY, "decisions", "--now", LATER, "--apply", "--replies", str(replies)])
    capsys.readouterr()
    monkeypatch.setattr(pd, "write_changes", real)
    rc, out, err = run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)
    assert rc == 0, err
    routes = json.loads(out)["routes"]
    rc, out2, _ = run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)
    again = json.loads(out2)
    assert again["applied"] == 0 and again["skipped"] == [] and again["routes"] == routes and len(routes) == 1
    page = (vault / "Notes/Projects/Project - Example.md").read_text()
    assert page.count("| status: active | status: paused | waiting |") == 1 and page.count("(weekly): finish the runner") == 1 and page.count("milestone: ship M3") == 1
    idea = (vault / "Notes/Projects/Ideas/New idea.md").read_text()
    assert idea.count("| status: inbox | status: exploring |") == 1 and idea.count("| status: exploring | status: parked |") == 1
    assert (vault / "Notes/Projects/Tasks/Fresh task.md").read_text().count("| kept: todo |") == 1
    assert (vault / "Notes/Projects/Tasks/Cold task.md").read_text().count("| status: inbox | status: dropped |") == 1
    assert (vault / "Notes/Projects/Lessons/Measure from entry.md").read_text().count("promote_to: memory") == 1
    assert json.loads((vault / "Notes/Projects/Weekly/suppressed.json").read_text()) == {"structure:Program - Tooling": "2027-03-06"}   # a program: its structure lines
    text = report.read_text()
    assert text.count("· applied 2026-12-06") == 7 and text.count("· not understood: line shape not recognised") == 1 and text.count("· duplicate") == 1
    assert "- route 17 to alpha\n" in text
    d = daily(vault)
    assert d.count("[[Project - Example]] | status: active → paused") == 1 and d.count("- weekly | decisions | 7 applied, 1 not understood | [[Weekly 2026-W49]]") == 1
    led = ledger(vault)
    assert len(led["keys"]) == 11 and led["replies"]["r1"] == {"processed_on": TODAY, "applied": 2, "not_understood": 0}


# ------------------------------------------------------------ quiet files and the eight-file scan (5)
def test_quiet_rule_skips_a_file_edited_in_the_last_thirty_minutes(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] park until 2027-03-01: quiet")
    mtime = report.stat().st_mtime
    soon = (dt.datetime.fromtimestamp(mtime) + dt.timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M")
    summary = json.loads(run(cfg, "decisions", "--now", soon, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 0 and any("edited less than 30 minutes ago" in h for h in summary["hygiene"])
    later = (dt.datetime.fromtimestamp(mtime) + dt.timedelta(minutes=31)).strftime("%Y-%m-%dT%H:%M")
    assert json.loads(run(cfg, "decisions", "--now", later, "--apply", "--json", capsys=capsys)[1])["applied"] == 1


def test_only_the_newest_eight_files_are_read(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    text = report.read_text()
    weekly = vault / "Notes/Projects/Weekly"
    for n in range(40, 49):   # nine older weeks, each with a decision after its own marker
        old = text.replace("2026-W49", f"2026-W{n}").replace("\n- \n", "\n- idea [[Old idea]] keep\n- \n")
        (weekly / f"Weekly 2026-W{n}.md").write_text(old)
    files = pd.list_weekly_files(pc.load_config(cfg))
    assert len(files) == 8 and files[0].name == "Weekly 2026-W49.md" and "Weekly 2026-W40.md" not in {f.name for f in files}
    c = pc.load_config(cfg)
    assert pd.list_quiet_files(c, pw.parse_now(LATER))[0] == files


def test_missing_weekly_dir_and_missing_ledger_are_fine(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, out, _ = run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)
    assert rc == 3 and json.loads(out)["applied"] == 0   # exit 3: nothing to do


def test_bad_ledger_stops_the_run_with_exit_4(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] park until 2027-03-01: quiet")
    (vault / "Notes/Projects/Weekly/.decisions-ledger.json").write_text("{not json")
    rc, _, err = run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    assert rc == 4 and "fix it by hand" in err and "· applied" not in report.read_text()


def test_dry_run_prints_results_and_diffs_and_writes_nothing(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] park until 2027-03-01: quiet", "keep [[X]]")
    before = report.read_text()
    rc, out, _ = run(cfg, "decisions", "--now", LATER, capsys=capsys)
    assert rc == 0 and "applied        Weekly 2026-W49:" in out and "not understood Weekly 2026-W49:" in out and "+status: parked" in out
    assert report.read_text() == before and "· applied" not in before and not (vault / "Notes/Projects/Weekly/.decisions-ledger.json").read_text().count('"keys": {"')


# ------------------------------------------------------------ replies (5)
GMAIL = "ok 1\nidea [[New idea]] park until 2027-03-01: quiet\n\nOn Sun, Dec 6, 2026 at 6:00 PM Portfolio wrote:\n> Weekly 2026-W49\n> - [ ] 1 · …\n"
OUTLOOK = "task [[Fresh task]] done\n\n________________________________\nFrom: Portfolio\nSent: Sunday\n> quoted"
APPLE = "status Example paused until 2027-01-15: waiting\n\n> On 6 Dec 2026, at 18:00, Portfolio wrote:\n> \n> Weekly"


def test_replies_apply_with_quoting_stripped_and_resolve_numbers_against_their_week(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    render(vault, cfg, capsys)
    first = ledger(vault)["proposals"]["2026-W49"]["1"]["line"]
    replies = tmp_path / "replies.json"
    replies.write_text(json.dumps([{"id": "r1", "body": GMAIL, "outbox_id": 5, "week": "2026-W49"}, {"id": "r2", "body": OUTLOOK, "outbox_id": 5, "week": "2026-W49"},
                                   {"id": "r3", "body": APPLE, "outbox_id": 6, "week": None}]))
    rc, out, err = run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)
    assert rc == 0, err
    summary = json.loads(out)
    assert summary["applied"] == 4 and summary["not_understood"] == 0 and summary["reply_ids"] == ["r1", "r2", "r3"]
    assert any(e["line"] == first and e["source"] == "reply:r1" for e in summary["done"])
    assert "\nstatus: done\n" in (vault / "Notes/Projects/Tasks/Fresh task.md").read_text()
    assert "status: paused" in (vault / "Notes/Projects/Project - Example.md").read_text()
    led = ledger(vault)
    assert led["replies"]["r1"] == {"processed_on": TODAY, "applied": 2, "not_understood": 0} and "r3" in led["replies"]


def test_reply_to_an_unknown_mail_resolves_no_numbers(tmp_path, capsys):   # d30
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    render(vault, cfg, capsys)
    replies = tmp_path / "replies.json"
    replies.write_text(json.dumps([{"id": "r9", "body": "ok 1\nidea [[New idea]] keep", "outbox_id": None, "week": None}]))
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)[1])
    assert summary["applied"] == 1 and summary["not_understood"] == 1 and "unknown mail" in summary["unknown"][0]["detail"]


def test_reply_already_in_the_journal_is_skipped(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    render(vault, cfg, capsys)
    replies = tmp_path / "replies.json"
    replies.write_text(json.dumps([{"id": "r1", "body": "idea [[New idea]] keep", "outbox_id": 5, "week": "2026-W49"}]))
    assert json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)[1])["applied"] == 1
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)[1])
    assert summary["applied"] == 0 and summary["reply_ids"] == [] and any("already processed" in h for h in summary["hygiene"])


def test_replies_file_shape_is_checked(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    replies = tmp_path / "replies.json"
    replies.write_text(json.dumps({"id": 1}))
    rc, _, err = run(cfg, "decisions", "--now", LATER, "--replies", str(replies), capsys=capsys)
    assert rc == 2 and "JSON list" in err
    replies.write_text(json.dumps([{"body": "x"}]))
    rc, _, err = run(cfg, "decisions", "--now", LATER, "--replies", str(replies), capsys=capsys)
    assert rc == 2 and "needs id and body" in err


def test_reply_without_a_week_entry_in_the_ledger_treats_numbers_as_unknown(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    render(vault, cfg, capsys)
    replies = tmp_path / "replies.json"
    replies.write_text(json.dumps([{"id": "r5", "body": "ok 1", "outbox_id": 5, "week": "2026-W40"}]))
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)[1])
    assert summary["not_understood"] == 1 and "no proposal 1 in 2026-W40" in summary["unknown"][0]["detail"]


# ------------------------------------------------------------ routes and --mark (3)
def test_mark_writes_markers_and_ledger_for_routes(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "route 17 to alpha", "route 18 to alpha")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    keys = [r["key"] for r in summary["routes"]]
    assert len(keys) == 2 and "· " not in report.read_text().split("route 17 to alpha")[1].split("\n")[0]
    keyfile = tmp_path / "keys.json"
    keyfile.write_text(json.dumps([{"key": keys[0], "result": "201"}, {"key": keys[1], "result": "409"}]))
    rc, out, err = run(cfg, "decisions", "--now", LATER, "--mark", "--keys", str(keyfile), "--apply", "--json", capsys=capsys)
    assert rc == 0, err
    marked = json.loads(out)
    assert marked["applied"] == 1 and marked["not_understood"] == 0 and marked["not_applied_count"] == 1   # a refused route is understood
    text = report.read_text()
    assert "route 17 to alpha · applied 2026-12-06" in text and "route 18 to alpha · not applied: 409" in text
    led = ledger(vault)
    assert led["keys"][keys[0]]["result"] == "applied" and led["keys"][keys[1]]["result"] == "not applied"
    again = json.loads(run(cfg, "decisions", "--now", LATER, "--mark", "--keys", str(keyfile), "--apply", "--json", capsys=capsys)[1])
    assert again["applied"] == 0 and len(again["skipped"]) == 2
    assert json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])["routes"] == []   # marked lines are not routes again


def test_mark_needs_keys_and_checks_their_shape(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, err = run(cfg, "decisions", "--mark", capsys=capsys)
    assert rc == 2 and "--keys" in err
    keyfile = tmp_path / "keys.json"
    keyfile.write_text(json.dumps([{"key": "x"}]))
    rc, _, err = run(cfg, "decisions", "--now", LATER, "--mark", "--keys", str(keyfile), capsys=capsys)
    assert rc == 2 and "needs key and result" in err


def test_route_is_not_marked_by_apply_and_survives_a_rerun(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "route 17 to alpha")
    first = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    second = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert first["routes"] == second["routes"] and "route 17 to alpha\n" in report.read_text() and ledger(vault)["keys"] == {}


# ------------------------------------------------------------ decision edge cases
def test_keys_survive_marking_and_inserted_lines(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "status Example active", "route 17 to alpha")
    first = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    text = report.read_text()
    assert "status Example active · already so" in text
    report.write_text(text.replace("- route 17 to alpha", "- idea [[New idea]] keep\n- route 17 to alpha"))   # a line inserted above the route
    second = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert [r["key"] for r in second["routes"]] == [r["key"] for r in first["routes"]]   # the route's key did not move


def test_mark_finds_the_route_after_other_lines_were_marked(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "status [[Project - Example]] active: back", "route 17 to alpha")
    routes = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])["routes"]
    keyfile = tmp_path / "keys.json"
    keyfile.write_text(json.dumps([{"key": routes[0]["key"], "result": "201"}]))
    rc, out, _ = run(cfg, "decisions", "--now", LATER, "--mark", "--keys", str(keyfile), "--apply", "--json", capsys=capsys)
    assert rc == 0 and "route 17 to alpha · applied 2026-12-06" in report.read_text() and json.loads(out)["hygiene"] == []


def test_mark_skips_a_file_that_is_not_quiet(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "route 17 to alpha")
    routes = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])["routes"]
    keyfile = tmp_path / "keys.json"
    keyfile.write_text(json.dumps([{"key": routes[0]["key"], "result": "201"}]))
    soon = (dt.datetime.fromtimestamp(report.stat().st_mtime) + dt.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M")
    out = json.loads(run(cfg, "decisions", "--now", soon, "--mark", "--keys", str(keyfile), "--apply", "--json", capsys=capsys)[1])
    assert "· applied" not in report.read_text() and any("marker pending" in h for h in out["hygiene"]) and routes[0]["key"] in ledger(vault)["keys"]


def test_bare_name_with_a_colon_resolves(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    for line, kind, args in (("milestone Example: ship M2", "milestone", {"text": "ship M2"}), ("plan Example: do x", "plan", {"text": "do x"}),
                             ("archive Done: finished", "archive", {"reason": "finished"}), ('milestone "Example": ship M2', "milestone", {"text": "ship M2"})):
        r = parse(cfg, line)
        assert isinstance(r, pd.Decision) and (r.kind, r.args) == (kind, args), r


def test_move_with_to_inside_the_note_name(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Tasks/Path to Production.md").write_text(note("task", "Path to Production", "todo", "Project - Example", "2026-01-01"))
    r = parse(cfg, "move [[Path to Production]] to [[Project - Shared]]")
    assert isinstance(r, pd.Decision) and (r.page, r.args) == ("Path to Production", {"project": "Project - Shared"})
    r = parse(cfg, "move Path to Production to [[Project - Shared]]")
    assert isinstance(r, pd.Decision) and r.page == "Path to Production"
    assert isinstance(parse(cfg, "move [[Path to Production]]"), pd.UnparsedLine)


def test_ok_dedupes_and_marks_the_line_once(tmp_path, capsys):   # ok 1,1 / ok 1,2
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    led = ledger(vault)
    n = len(led["proposals"]["2026-W49"])
    add_lines(report, "ok 1,1", "ok 2,3")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    text = report.read_text()
    assert text.count("ok 1,1 · applied 2026-12-06") == 1 and text.count("· applied 2026-12-06 · applied") == 0
    assert text.count("ok 2,3 · applied 2026-12-06") == 1 and summary["applied"] == 3 and n >= 3
    assert isinstance(parse(cfg, "ok 0", proposals={1: pw.Proposal(1, "idea", "idea [[Old idea]] keep", "h")})[0], pd.UnparsedLine)
    assert isinstance(parse(cfg, "ok -1", proposals={1: pw.Proposal(1, "idea", "idea [[Old idea]] keep", "h")})[0], pd.UnparsedLine)


def test_tick_and_ok_n_share_one_key(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "ok 1", tick=(1,))
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 1 and len(ledger(vault)["keys"]) == 1 and report.read_text().count("ok 1 · applied") == 1


def test_ok_mixed_outcomes_mark_not_understood_with_each_message(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "ok 1,99")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 1 and summary["not_understood"] == 1
    assert "ok 1,99 · not understood: 1 applied; no proposal 99 in 2026-W49" in report.read_text()


def test_crash_inside_ok_resumes_the_remaining_proposals(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "ok 1,2,3")
    real = pc.write_changes
    count = {"n": 0}

    def killer(changes):
        count["n"] += 1
        if count["n"] == 2:
            raise Killed()
        real(changes)
    monkeypatch.setattr(pd, "write_changes", killer)
    with pytest.raises(Killed):
        pf.main(["--config", str(cfg), "--today", TODAY, "decisions", "--now", LATER, "--apply"])
    capsys.readouterr()
    assert "· applied" not in report.read_text() and len(ledger(vault)["keys"]) == 1   # one proposal landed, the line is still open
    monkeypatch.setattr(pd, "write_changes", real)
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 3 and summary["skipped"] == []   # the killed run printed nothing: the whole line is reported now, once
    assert report.read_text().count("ok 1,2,3 · applied 2026-12-06") == 1 and len(ledger(vault)["keys"]) == 3


def test_crash_inside_a_reply_resumes_its_remaining_lines(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    render(vault, cfg, capsys)
    replies = tmp_path / "replies.json"
    replies.write_text(json.dumps([{"id": "r1", "body": "idea [[New idea]] keep\nmilestone [[Project - Example]]: ship M3", "outbox_id": 5, "week": "2026-W49"}]))
    real = pc.write_changes
    count = {"n": 0}

    def killer(changes):
        count["n"] += 1
        if count["n"] == 2:
            raise Killed()
        real(changes)
    monkeypatch.setattr(pd, "write_changes", killer)
    with pytest.raises(Killed):
        pf.main(["--config", str(cfg), "--today", TODAY, "decisions", "--now", LATER, "--apply", "--replies", str(replies)])
    capsys.readouterr()
    assert "replies" not in ledger(vault) or "r1" not in ledger(vault)["replies"]   # the journal waits for the last line
    monkeypatch.setattr(pd, "write_changes", real)
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)[1])
    assert summary["applied"] == 1 and 'milestone: "ship M3"' in (vault / "Notes/Projects/Project - Example.md").read_text()
    assert ledger(vault)["replies"]["r1"] == {"processed_on": TODAY, "applied": 2, "not_understood": 0}


def test_vault_faults_are_raised_not_recorded(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] park until 2027-03-01: quiet")
    daily_path = vault / "Daily Notes" / f"{TODAY}.md"
    daily_path.write_text("# no notes heading\n")
    rc, _, err = run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    assert rc == 4 and "quiet · not understood" not in report.read_text() and ledger(vault)["keys"] == {}


def test_promote_when_the_milestone_already_reads_so_still_promotes(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    run(cfg, "set-milestone", "Shared", "first cut", "--reason", "r", "--apply", capsys=capsys)
    add_lines(report, "idea [[New idea]] promote: [[Project - Shared|Shared]] milestone first cut")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 1 and "\nstatus: promoted\n" in (vault / "Notes/Projects/Ideas/New idea.md").read_text()


def test_promote_resumes_the_milestone_after_a_partial_set(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] promote: [[Project - Shared]] milestone first cut")
    real = pc.write_changes

    def first_only(changes):   # a SIGKILL between two os.replace calls: the note is written, the project page is not
        idea = [c for c in changes if c.path.name == "New idea.md"]
        real(idea)
        raise Killed()
    monkeypatch.setattr(pd, "write_changes", first_only)
    with pytest.raises(Killed):
        pf.main(["--config", str(cfg), "--today", TODAY, "decisions", "--now", LATER, "--apply"])
    capsys.readouterr()
    monkeypatch.setattr(pd, "write_changes", real)
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 1 and 'milestone: "first cut"' in (vault / "Notes/Projects/Project - Shared.md").read_text()
    assert "· applied 2026-12-06" in report.read_text()


def test_paused_again_with_a_new_date_applies(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "status Example paused until 2027-01-15: waiting", "status Example paused until 2027-02-01: slipped", "status Example active until 2027-03-01")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 2 and summary["not_understood"] == 1 and "until goes with paused or icebox" in summary["unknown"][0]["detail"]
    assert 'revive_when: "2027-02-01"' in (vault / "Notes/Projects/Project - Example.md").read_text()


def test_flag_only_rerun_is_already_so(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] park until 2027-03-01: quiet", "lesson [[Measure from entry]] promote to repo-agents")
    run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)

    def unmark() -> None:   # the marker and any ready line after it
        report.write_text(re.sub(r" · applied 2026-12-06[^\n]*", "", report.read_text()))
    unmark()
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert [d["result"] for d in summary["done"]] == ["applied", "applied"] and summary["skipped"] == []   # from the ledger, reported with the re-marked lines
    (vault / "Notes/Projects/Weekly/.decisions-ledger.json").write_text(json.dumps({**ledger(vault), "keys": {}}))
    unmark()
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert [s["result"] for s in summary["skipped"]] == ["already so", "already so"] and daily(vault).count("[[New idea]]") == 1


def test_batch_reads_frozen_paths_and_leaves_moved_tasks(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    frozen = ledger(vault)["batches"]["2026-W49"]["Project - Cold"]
    p = vault / frozen[0]
    p.write_text(p.read_text().replace('project: "[[Project - Cold]]"', 'project: "[[Project - Example]]"'))   # moved since the freeze
    add_lines(report, "tasks [[Project - Cold]] drop: iceboxed")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["skipped"][0]["result"] == "already so" and "1 moved" in summary["skipped"][0]["detail"] and "\nstatus: inbox\n" in p.read_text()


def test_batch_drop_twice_says_dropped(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "tasks [[Project - Cold]] drop: iceboxed")
    run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    (vault / "Notes/Projects/Weekly/.decisions-ledger.json").write_text(json.dumps({**ledger(vault), "keys": {}}))
    report.write_text(report.read_text().replace(" · applied 2026-12-06", ""))
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert "already dropped" in summary["skipped"][0]["detail"]


def test_summary_line_is_written_when_the_last_line_is_a_route_and_counts_the_whole_day(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] keep", "task [[Fresh task]] done", "route 17 to alpha")
    real = pc.write_changes
    count = {"n": 0}

    def killer(changes):
        count["n"] += 1
        if count["n"] == 2:
            raise Killed()
        real(changes)
    monkeypatch.setattr(pd, "write_changes", killer)
    with pytest.raises(Killed):
        pf.main(["--config", str(cfg), "--today", TODAY, "decisions", "--now", LATER, "--apply"])
    capsys.readouterr()
    monkeypatch.setattr(pd, "write_changes", real)
    run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    assert daily(vault).count("- weekly | decisions | 2 applied, 0 not understood | [[Weekly 2026-W49]]") == 1


def test_dry_run_json_is_the_only_stdout(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] park until 2027-03-01: quiet")
    rc, out, err = run(cfg, "decisions", "--now", LATER, "--json", capsys=capsys)
    assert rc == 0 and json.loads(out)["applied"] == 1 and "+status: parked" in err


def test_restore_tag_covers_the_promote_target_page(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] promote: [[Project - Shared]] milestone first cut")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert str(vault / "Notes/Projects/Project - Shared.md") in summary["touched"] and str(vault / "Notes/Projects/Ideas/New idea.md") in summary["touched"]


def test_ambiguous_longer_prefix_is_reported_not_shortened(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Project - Example Two.md").write_text(project("Example Two"))
    (vault / "Notes/Projects/Project - Example Three.md").write_text(project("Example Three", aliases=("Example Two",)))
    r = parse(cfg, "status Example Two active")
    assert isinstance(r, pd.UnparsedLine) and r.message.startswith("ambiguous")


def test_indented_lines_under_a_decision_are_notes(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] keep")
    report.write_text(report.read_text().replace("- idea [[New idea]] keep\n", "- idea [[New idea]] keep\n  - because it is still relevant\n    keep [[X]]\n"))
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 1 and summary["not_understood"] == 0


def test_superscript_digits_and_zero_width_characters(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    assert isinstance(parse(cfg, "² drop: x"), pd.UnparsedLine)
    assert not pd.looks_like_decision("² drop: x")
    r = parse(cfg, "idea [[Old idea]] ​keep")
    assert isinstance(r, pd.Decision) and r.args["status"] == "exploring"
    nfd = "idea [[Old idea]] keep".replace("e", "é", 1)
    assert pd.normalise_line(nfd) == pd.normalise_line(nfd.replace("é", "é"))


def test_model_pack_recogniser_tolerates_prose_starting_with_a_verb():
    assert not pd.looks_like_decision("Plan review is done")
    assert not pd.looks_like_decision("Status: all good")
    assert pd.looks_like_decision("status alpha paused until 2027-01-01: waiting")
    assert pd.looks_like_decision("plan [[X]]: ship")
    assert pd.looks_like_decision("archive X: done")


def test_marker_inside_a_fence_and_duplicate_markers(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] keep")
    text = report.read_text()
    marker = next(ln for ln in text.split("\n") if ln.startswith("<!-- decisions 2026-W49"))
    report.write_text(text.replace("\n- \n", f"\n- \n\n```\n{marker}\n```\n\n- task [[Fresh task]] done\n"))
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 2 and summary["hygiene"] == []
    report.write_text(report.read_text() + f"\n{marker}\n- idea [[Old idea]] keep\n")
    rc, out, _ = run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)
    assert rc == 3 and any("2 markers" in h for h in json.loads(out)["hygiene"])


def test_outcome_words_mid_line_are_text(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "plan [[Project - Example]]: write it · applied to prod")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 1 and "(weekly): write it · applied to prod" in (vault / "Notes/Projects/Project - Example.md").read_text()


def test_long_lines_are_clipped_in_the_marker_and_the_ledger(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "keep " + "x" * 5000)
    run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    entry = next(iter(ledger(vault)["keys"].values()))
    assert len(entry["line"]) <= 200 and len(entry["detail"]) <= 200


def test_reply_noise_lines_are_hygiene_not_decisions(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    render(vault, cfg, capsys)
    replies = tmp_path / "replies.json"
    replies.write_text(json.dumps([{"id": "r1", "body": "Thanks!\nidea [[New idea]] keep\nstauts [[Project - Example]] active\nstauts X active", "outbox_id": 5, "week": "2026-W49"},
                                   {"id": "r2", "body": "> only quoted", "outbox_id": 5, "week": "2026-W49"}]))
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)[1])
    assert summary["applied"] == 1 and summary["not_understood"] == 1   # a typo with a wikilink reaches the user; prose and the greeting do not
    assert any("Thanks" in h for h in summary["hygiene"]) and any("r2: no unquoted lines" in h for h in summary["hygiene"])


def test_keys_without_mark_is_refused(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, err = run(cfg, "decisions", "--keys", "x.json", capsys=capsys)
    assert rc == 2 and "--keys goes with --mark" in err


def test_concurrent_edit_of_the_report_rolls_the_set_back_records_nothing_and_exits_7(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] park until 2027-03-01: quiet")
    real = pd.verify_unchanged

    def edit_then_verify(changes):
        report.write_text(report.read_text() + "\n- another line typed meanwhile\n")
        real(changes)
    monkeypatch.setattr(pd, "verify_unchanged", edit_then_verify)
    rc, out, err = run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)
    assert rc == 7, err
    assert "· applied" not in report.read_text() and ledger(vault)["keys"] == {} and "\nstatus: inbox\n" in (vault / "Notes/Projects/Ideas/New idea.md").read_text()
    summary = json.loads(out)
    assert any("read again on the next run" in h for h in summary["hygiene"]) and summary["rolled_back"][0]["line"] == "idea [[New idea]] park until 2027-03-01: quiet"
    monkeypatch.setattr(pd, "verify_unchanged", real)
    assert run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)[0] == 0
    assert report.read_text().count("park until 2027-03-01: quiet · applied 2026-12-06") == 1 and "\nstatus: parked\n" in (vault / "Notes/Projects/Ideas/New idea.md").read_text()


def test_weekly_apply_lands_pending_decisions_before_collecting(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "status Example paused until 2027-01-15: waiting")
    rc, _, err = run(cfg, "weekly", "--week", "2026-W50", "--now", "2026-12-13T18:00", "--apply", capsys=capsys, today="2026-12-13")
    assert rc == 0, err
    assert "status: paused" in (vault / "Notes/Projects/Project - Example.md").read_text() and "· applied 2026-12-13" in report.read_text()
    w50 = (vault / "Notes/Projects/Weekly/Weekly 2026-W50.md").read_text()
    assert "Applied since last report: status Example paused until 2027-01-15: waiting (2026-12-13)" in w50
    assert "Project - Example" not in w50.split("## 2. Active projects")[1].split("## 3.")[0] or "paused" in w50


def test_weekly_from_pack_skips_the_decisions_step(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "status Example paused until 2027-01-15: waiting")
    rc, out, _ = run(cfg, "weekly", "--week", "2026-W50", "--now", "2026-12-13T18:00", "--pack-out", str(tmp_path / "pack.json"), "--json", capsys=capsys, today="2026-12-13")
    assert rc == 0
    rc, _, err = run(cfg, "weekly", "--week", "2026-W50", "--now", "2026-12-13T18:00", "--apply", "--from-pack", str(tmp_path / "pack.json"), capsys=capsys, today="2026-12-13")
    assert rc == 0, err
    assert "· applied" not in report.read_text() and "status: active" in (vault / "Notes/Projects/Project - Example.md").read_text()


def test_quiet_boundary_is_exactly_quiet_minutes(tmp_path, capsys):
    import os
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] keep")
    base = dt.datetime(2026, 12, 6, 18, 0)
    os.utime(report, (base.timestamp(), base.timestamp()))
    c = pc.load_config(cfg)
    assert pd.list_quiet_files(c, base + dt.timedelta(minutes=c.weekly.quiet_minutes))[0] == [report]
    assert pd.list_quiet_files(c, base + dt.timedelta(minutes=c.weekly.quiet_minutes - 1))[0] == []


def test_suppression_holds_on_its_last_day(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "candidate [[Project - Cold]] no")
    run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    assert not any(c.name == "Project - Cold" for c in collect(cfg, today="2027-03-06").revive_candidates)
    assert any(c.name == "Project - Cold" for c in collect(cfg, today="2027-03-07").revive_candidates)


def test_ticked_proposal_marker_is_rewritten_from_the_ledger(tmp_path, capsys):   # d28 for a tick
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, tick=(1,))
    run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    text = report.read_text()
    assert "- [x] 1 ·" in text and text.count("· applied 2026-12-06") == 1
    report.write_text(text.replace(" · applied 2026-12-06", ""))
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 1 and summary["skipped"] == [] and report.read_text().count("· applied 2026-12-06") == 1


def test_crlf_report_keeps_its_line_endings(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] keep", "task [[Fresh task]] done")
    report.write_bytes(report.read_text().replace("\n", "\r\n").encode())
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    raw = report.read_bytes().decode()
    assert summary["applied"] == 2 and "\n" not in raw.replace("\r\n", "") and raw.count("· applied 2026-12-06\r\n") == 2


# ------------------------------------------------------------ more decision edge cases
def test_text_after_a_marker_does_not_reapply_the_line(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "plan [[Project - Example]]: finish the runner", "status Example paused until 2027-01-15: waiting")
    run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    text = report.read_text()
    text = text.replace("finish the runner · applied 2026-12-06", "finish the runner · applied 2026-12-06 ").replace("waiting · applied 2026-12-06", "waiting · applied 2026-12-06 thanks")
    report.write_text(text)
    rc, out, _ = run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)
    assert rc == 3 and json.loads(out)["applied"] == 0
    page = (vault / "Notes/Projects/Project - Example.md").read_text()
    assert page.count("(weekly): finish the runner") == 1 and 'revive_when: "2027-01-15"' in page and report.read_text().count("· applied") == 2


def test_summary_line_is_one_per_file_per_day(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] keep")
    run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    add_lines(report, "task [[Fresh task]] done")
    run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    d = daily(vault)
    assert d.count("- weekly | decisions |") == 1 and "- weekly | decisions | 2 applied, 0 not understood | [[Weekly 2026-W49]]" in d
    assert "[[Weekly 2026-W49]]\n\n## " in d or "[[Weekly 2026-W49]]\n- " in d   # the replacement keeps the line break after the summary


def test_settled_keys_are_not_planned_again(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "ok 1", "ok 1,2", tick=(1,))
    real = pd.plan_decision
    seen: list[str] = []

    def spy(cfg_, dcn, *a, **k):
        seen.append(dcn.key)
        return real(cfg_, dcn, *a, **k)
    monkeypatch.setattr(pd, "plan_decision", spy)
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 2 and sorted(seen.count(k) for k in set(seen)) == [2, 2]   # two proposals, each planned in the pre-pass and once for real


def test_not_understood_proposal_is_retried_when_ticked_again(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    led = ledger(vault)
    n = next(int(k) for k, p in led["proposals"]["2026-W49"].items() if p["line"].startswith("idea [[New idea]]"))
    (vault / "Notes/Projects/Ideas/New idea.md").rename(vault / "Notes/Projects/Ideas/New idea moved.md")
    add_lines(report, f"ok {n}")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["not_understood"] == 1
    (vault / "Notes/Projects/Ideas/New idea moved.md").rename(vault / "Notes/Projects/Ideas/New idea.md")
    add_lines(report, tick=(n,))
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 1 and ledger(vault)["keys"][pd.proposal_key("2026-W49", n, led["proposals"]["2026-W49"][str(n)]["hash"])]["result"] == "applied"


def test_move_target_with_to_in_its_name(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    (vault / "Notes/Projects/Project - Go to Market.md").write_text(project("Go to Market"))
    for line in ("move Fresh task to [[Project - Go to Market]]", "move Fresh task to Go to Market", "move [[Fresh task]] to Go to Market"):
        r = parse(cfg, line)
        assert isinstance(r, pd.Decision) and (r.page, r.args) == ("Fresh task", {"project": "Project - Go to Market"}), (line, r)


def test_batch_drop_leaves_finished_tasks_and_survives_a_malformed_one(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    frozen = ledger(vault)["batches"]["2026-W49"]["Project - Cold"]
    (vault / "Notes/Projects/Tasks/Cold done.md").write_text(note("task", "Cold done", "done", "Project - Cold", "2026-01-01"))
    (vault / "Notes/Projects/Tasks/Cold odd.md").write_text("---\ntype: task\nproject: \"[[Project - Cold]]\"\nstatus: todo\nstatus: todo\n---\n")
    led = ledger(vault)
    led["batches"]["2026-W49"]["Project - Cold"] = frozen + ["Notes/Projects/Tasks/Cold done.md", "Notes/Projects/Tasks/Cold odd.md"]
    (vault / "Notes/Projects/Weekly/.decisions-ledger.json").write_text(json.dumps(led))
    add_lines(report, "tasks [[Project - Cold]] drop: iceboxed")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 1 and "\nstatus: done\n" in (vault / "Notes/Projects/Tasks/Cold done.md").read_text()
    assert "| dropped 1, 1 settled, 1 refused | iceboxed |" in daily(vault)


def test_mixed_ok_marker_names_what_applied(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "ok 1,99")
    run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    assert "ok 1,99 · not understood: 1 applied; no proposal 99 in 2026-W49" in report.read_text()


def test_reply_route_keeps_the_reply_open_until_marked(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    render(vault, cfg, capsys)
    replies = tmp_path / "replies.json"
    replies.write_text(json.dumps([{"id": "r1", "body": "route 17 to alpha\nidea [[New idea]] keep", "outbox_id": 5, "week": "2026-W49"}]))
    first = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)[1])
    assert len(first["routes"]) == 1 and "r1" not in ledger(vault).get("replies", {})
    second = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)[1])
    assert second["routes"] == first["routes"] and second["applied"] == 0
    keyfile = tmp_path / "keys.json"
    keyfile.write_text(json.dumps([{"key": first["routes"][0]["key"], "result": "201"}]))
    assert run(cfg, "decisions", "--now", LATER, "--mark", "--keys", str(keyfile), "--apply", capsys=capsys)[0] == 0
    third = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)[1])
    assert third["routes"] == [] and ledger(vault)["replies"]["r1"]["applied"] == 2   # the idea and the routed correction


def test_restore_tag_covers_a_page_an_earlier_set_unblocks(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path)
    report = render(vault, cfg, capsys)
    run(cfg, "set-status", "Shared", "completed", "--reason", "r", "--apply", capsys=capsys)
    add_lines(report, "status [[Project - Shared]] active: back", "move [[Fresh task]] to [[Project - Shared]]")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 2 and str(vault / "Notes/Projects/Tasks/Fresh task.md") in summary["touched"]


# ------------------------------------------------------------ external review pass (6c)
def test_not_applied_route_is_final_and_a_pending_marker_lands_later(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "route 17 to alpha")
    routes = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])["routes"]
    keyfile = tmp_path / "keys.json"
    keyfile.write_text(json.dumps([{"key": routes[0]["key"], "result": "409"}]))
    soon = (dt.datetime.fromtimestamp(report.stat().st_mtime) + dt.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M")
    run(cfg, "decisions", "--now", soon, "--mark", "--keys", str(keyfile), "--apply", capsys=capsys)   # file not quiet: ledger only
    again = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert again["routes"] == [] and "· not applied: 409" in report.read_text()   # the next quiet scan writes the marker from the ledger, no re-emit


def test_retyped_line_with_a_note_after_an_outcome_word_is_marked(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "plan [[Project - Example]]: write it")
    run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    add_lines(report, "plan [[Project - Example]]: write it · applied to prod")
    run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    text = report.read_text()
    assert "write it · applied to prod · applied 2026-12-06" in text   # a different step (the words after the dot are text), marked once
    assert (vault / "Notes/Projects/Project - Example.md").read_text().count("(weekly): write it") == 2
    add_lines(report, "ok 1")
    run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    report.write_text(report.read_text().replace("ok 1 · applied 2026-12-06", "ok 1 · applied 2026-12-06 thanks"))
    rc, out, _ = run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)
    assert rc == 3 and report.read_text().count("ok 1 · applied 2026-12-06 thanks") == 1


def test_proposed_paragraph_counts_only_inside_section_ten(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    text = report.read_text()
    first = next(ln for ln in text.split("\n") if ln.startswith("- [ ] 1 ·"))
    injected = text.replace("## 2. Active projects", "## 2. Active projects\n\nProposed (tick a box, or reply `ok 1,3`):\n\n" + first.replace("[ ]", "[x]") + "\n")
    report.write_text(injected)
    rc, out, _ = run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)
    assert rc == 3 and json.loads(out)["applied"] == 0 and "\nstatus: inbox\n" in (vault / "Notes/Projects/Ideas/New idea.md").read_text()


def test_summary_line_replacement_on_a_crlf_daily_note(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    p = vault / "Daily Notes" / f"{TODAY}.md"
    p.write_bytes(p.read_text().replace("\n", "\r\n").encode())
    add_lines(report, "idea [[New idea]] keep")
    run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    add_lines(report, "task [[Fresh task]] done")
    run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    raw = p.read_bytes().decode()
    assert raw.count("- weekly | decisions |") == 1 and "2 applied, 0 not understood | [[Weekly 2026-W49]]\r\n" in raw and "\n" not in raw.replace("\r\n", "")


def test_pending_file_routes_alone_make_no_tag(tmp_path, capsys):
    vault, cfg, git_dir = make_vault(tmp_path)
    report = render(vault, cfg, capsys)
    add_lines(report, "route 17 to alpha")
    first = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    second = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert first["routes"] and second["tag"] is None


def test_decision_text_is_neutralised_before_it_lands_on_a_page(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "plan [[Project - Example]]: see <!-- hidden --> ![[attachments/x.png]] and [[Project - Shared]] #tag", "milestone [[Project - Shared]]: ship %% soon %%")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 2
    page = (vault / "Notes/Projects/Project - Example.md").read_text()
    step = next(ln for ln in page.split("\n") if "(weekly): see" in ln)
    assert "<!--" not in step and "![[" not in step and "[[Project - Shared]]" in step and "#tag" not in step
    assert "%%" not in (vault / "Notes/Projects/Project - Shared.md").read_text().split("milestone:")[1].split("\n")[0]


def test_batch_paths_outside_the_tasks_folder_are_refused_or_skipped(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    led = ledger(vault)
    led["batches"]["2026-W49"]["Project - Cold"] = ["../outside.md"]
    (vault / "Notes/Projects/Weekly/.decisions-ledger.json").write_text(json.dumps(led))
    add_lines(report, "tasks [[Project - Cold]] drop: iceboxed")
    rc, _, err = run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    assert rc == 4 and "not a relative vault path" in err
    led["batches"]["2026-W49"]["Project - Cold"] = ["Notes/Projects/Project - Example.md"]   # a real file, not under the tasks folder
    (vault / "Notes/Projects/Weekly/.decisions-ledger.json").write_text(json.dumps(led))
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["skipped"][0]["result"] == "already so" and "1 moved" in summary["skipped"][0]["detail"]
    assert "status: active" in (vault / "Notes/Projects/Project - Example.md").read_text()


def test_grammar_edges_from_the_external_review(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    assert isinstance(parse(cfg, "idea [[New idea]] drop until 2027-01-01: waiting"), pd.UnparsedLine)
    assert isinstance(parse(cfg, "route 0 to alpha"), pd.UnparsedLine)
    assert isinstance(parse(cfg, "MOVE [[Fresh task]] TO [[Project - Shared]]"), pd.Decision)
    assert pd.looks_like_decision("status Example active: back on") and pd.looks_like_decision("2 paused until 2027-03-01: x")
    r = parse(cfg, "status Example paused until 2027-01-15: see \x1b[31mred")
    assert isinstance(r, pd.Decision) and "\x1b" not in r.line and "\x1b" not in r.args["reason"]


def test_idea_revive_when_rules(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rc, _, err = run(cfg, "set-note-status", "Fresh task", "done", "--revive-when", "2027-01-01", "--reason", "r", capsys=capsys)
    assert rc == 2 and "idea field" in err
    run(cfg, "set-note-status", "New idea", "parked", "--revive-when", "2027-01-01", "--reason", "r", "--apply", capsys=capsys)
    run(cfg, "set-note-status", "New idea", "exploring", "--reason", "back", "--apply", capsys=capsys)
    assert 'revive_when: ""' in (vault / "Notes/Projects/Ideas/New idea.md").read_text()


def test_duplicate_reply_ids_and_bad_weeks_are_hygiene(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    render(vault, cfg, capsys)
    replies = tmp_path / "replies.json"
    replies.write_text(json.dumps([{"id": "r1", "body": "idea [[New idea]] keep", "week": "2026-W49"}, {"id": "r1", "body": "task [[Fresh task]] done", "week": "2026-W49"},
                                   {"id": "r2", "body": "ok 1", "week": "nonsense"}]))
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)[1])
    assert summary["applied"] == 1 and any("listed twice" in h for h in summary["hygiene"]) and any("not a week" in h for h in summary["hygiene"])
    assert "\nstatus: todo\n" in (vault / "Notes/Projects/Tasks/Fresh task.md").read_text()


def test_bad_replies_journal_in_the_ledger_is_exit_4(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    led = ledger(vault)
    led["replies"] = {"r1": "done"}
    (vault / "Notes/Projects/Weekly/.decisions-ledger.json").write_text(json.dumps(led))
    add_lines(report, "idea [[New idea]] keep")
    rc, _, err = run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    assert rc == 4 and "replies must be an object of objects" in err


def test_not_applied_code_10_lands_on_the_line_and_the_run_goes_on(tmp_path, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path)
    c = pc.load_config(cfg)

    def refuse(*a, **k):
        raise pc.PortfolioError(10, "project has no repos")
    monkeypatch.setattr(pd, "plan_decision", refuse)
    d = pd.Decision("note", "Some lesson", {}, "lesson [[Some lesson]] apply 71015efb", "k1", pd.Source("file", "Weekly", None, None, 0), 0)
    changes, result, detail, extra = pd.materialise(c, d, TODAY, "user", {"keys": {}}, pc.NoteIndex.build(c, pc.note_dirs_for(c, pc.NOTE_TYPES)))
    assert (changes, result, detail, extra) == ([], pd.RESULT_NOT_APPLIED, "project has no repos", {})
    monkeypatch.setattr(pd, "plan_decision", lambda *a, **k: (_ for _ in ()).throw(pc.PortfolioError(4, "vault")))
    with pytest.raises(pc.PortfolioError):   # the vault's fault is still raised, never recorded against the line
        pd.materialise(c, d, TODAY, "user", {"keys": {}}, pc.NoteIndex.build(c, pc.note_dirs_for(c, pc.NOTE_TYPES)))


def test_not_applied_marks_the_line_records_it_and_the_next_line_still_applies(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "plan [[Project - Example]]: refused step", "idea [[New idea]] park until 2027-03-01: quiet")
    real = pd.plan_decision

    def refuse_plan(c, d, *a, **k):
        if d.kind == "plan":
            raise pc.PortfolioError(10, "the target refused it")
        return real(c, d, *a, **k)
    monkeypatch.setattr(pd, "plan_decision", refuse_plan)
    rc, out, err = run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)
    assert rc == 0, err
    summary = json.loads(out)
    assert summary["applied"] == 1 and summary["not_applied_count"] == 1 and summary["not_applied"][0]["result"] == "not applied"
    assert "- weekly | decisions | 1 applied, 0 not understood, 1 not applied | [[Weekly 2026-W49]]" in daily(vault)
    text = report.read_text()
    assert "plan [[Project - Example]]: refused step · not applied: the target refused it" in text
    assert "idea [[New idea]] park until 2027-03-01: quiet · applied 2026-12-06" in text
    assert sorted(v["result"] for v in ledger(vault)["keys"].values()) == ["applied", "not applied"]
    assert "refused step" not in (vault / "Notes/Projects/Project - Example.md").read_text()
    again = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert again["applied"] == 0 and again["not_understood"] == 0   # the refused line is final for this week, never retried
    assert report.read_text().count("not applied: the target refused it") == 1


def test_a_run_whose_only_line_is_not_applied_exits_0(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "plan [[Project - Example]]: refused step")

    def refuse(*a, **k):
        raise pc.PortfolioError(10, "the target refused it")
    monkeypatch.setattr(pd, "plan_decision", refuse)
    rc, out, err = run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    assert rc == 0 and "0 applied, 0 not understood, 1 not applied" in err, (rc, err)
    assert "- weekly | decisions | 0 applied, 0 not understood, 1 not applied | [[Weekly 2026-W49]]" in daily(vault)



def test_not_applied_dry_run_writes_nothing_and_the_daily_line_grows_in_place(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] park until 2027-03-01: quiet")
    assert run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)[0] == 0
    assert "- weekly | decisions | 1 applied, 0 not understood | [[Weekly 2026-W49]]" in daily(vault)
    add_lines(report, "plan [[Project - Example]]: refused step")
    real = pd.plan_decision

    def refuse_plan(c, d, *a, **k):
        if d.kind == "plan":
            raise pc.PortfolioError(10, "refused")
        return real(c, d, *a, **k)
    monkeypatch.setattr(pd, "plan_decision", refuse_plan)
    before = report.read_text()
    dry = json.loads(run(cfg, "decisions", "--now", "2026-12-06T21:00", "--json", capsys=capsys)[1])
    assert dry["not_applied_count"] == 1 and report.read_text() == before   # without --apply nothing is written
    assert run(cfg, "decisions", "--now", "2026-12-06T21:00", "--apply", capsys=capsys)[0] == 0
    d = daily(vault)
    assert "- weekly | decisions | 1 applied, 0 not understood, 1 not applied | [[Weekly 2026-W49]]" in d
    assert d.count("- weekly | decisions |") == 1   # the old shape was replaced, not added to


# ------------------------------------------------------------ lesson apply (7c2): the §4.3 rows, the ack, the apply
RULE = "Measure from entry"


def add_lesson(vault: Path, name: str = "Approved lesson", rule: str = RULE, status: str = "approved", promote_to: str = "project",
               project: str = "Project - Example") -> Path:
    path = vault / "Notes/Projects/Lessons" / f"{name}.md"
    path.write_text(note("lesson", name, status, project, "2026-11-30", rule=rule, promote_to=promote_to))
    return path


@pytest.mark.parametrize("line,expected", [
    ("lesson [[Approved lesson]] apply {h}", ("promote", "Approved lesson", {"rule8": "{h}"})),
    ("lesson Approved lesson apply {h}", ("promote", "Approved lesson", {"rule8": "{h}"})),   # the decoy note "Approved lesson apply" cannot win
    ("lesson [[Approved lesson]] apply {H}", ("promote", "Approved lesson", {"rule8": "{h}"})),
    ("lesson [[Approved lesson]] drop: superseded", ("note", "Approved lesson", {"status": "dropped", "reason": "superseded"})),
    ("candidate [[Program - Tooling]] no", ("suppress", "Program - Tooling", {"target": "page"})),
    ("lesson [[Approved lesson]] apply", "apply needs the 8-character code shown in the report"),
    ("lesson [[Approved lesson]] apply 7101", "apply needs the 8-character code shown in the report"),
    ("lesson [[Approved lesson]] apply {h}: now", "apply needs the 8-character code shown in the report"),
    ("lesson [[Approved lesson]] apply to repo-agents", "the target was chosen with promote to"),
    ("candidate [[Project - Example]] yes", "a split is done by hand with set-program; say no to suppress"),
    ("idea [[Exploring idea]] why", "Why and why not are drafted by the weekly for exploring ideas"),
])
def test_grammar_rows_of_the_lesson_apply_table(tmp_path, line, expected):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    add_lesson(vault)
    add_lesson(vault, "Approved lesson apply", rule="a decoy")
    h = pd.rule8(RULE)
    r = parse(cfg, line.format(h=h, H=h.upper()))
    if isinstance(expected, str):
        assert isinstance(r, pd.UnparsedLine) and r.message == expected, r
    else:
        kind, page, args = expected
        assert isinstance(r, pd.Decision), r
        assert (r.kind, r.page, r.args) == (kind, page, {k: v.format(h=h) for k, v in args.items()})


def test_apply_lands_the_lesson_marks_the_line_and_a_second_apply_is_already_so(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    add_lesson(vault)
    report = render(vault, cfg, capsys)
    h = pd.rule8(RULE)
    n = next(int(k) for k, p in ledger(vault)["proposals"]["2026-W49"].items() if p["line"] == f"lesson [[Approved lesson]] apply {h}")
    add_lines(report, tick=(n,))
    rc, _, err = run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)
    assert rc == 0, err
    page_text = (vault / "Notes/Projects/Project - Example.md").read_text()
    key = pl.promotion_key("Approved lesson", vault / "Notes/Projects/Project - Example.md", vault)
    assert f"## Lessons\n\n- {RULE} <!-- lesson: {key} -->\n\n## Status history" in page_text
    lesson = pc.Page.read(vault / "Notes/Projects/Lessons/Approved lesson.md")
    assert lesson.get("status") == "promoted" and lesson.get("promoted_to") == "[[Project - Example]]"
    assert f"- [x] {n} · lesson [[Approved lesson]] apply {h} · applied 2026-12-06" in report.read_text()
    assert "lesson promoted → project" in daily(vault)
    add_lines(report, f"lesson Approved lesson apply {h}")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert [s["result"] for s in summary["skipped"]] == ["already so"] and (vault / "Notes/Projects/Project - Example.md").read_text() == page_text


def test_an_edited_rule_is_refused_final_for_the_week_and_proposed_again(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    path = add_lesson(vault)
    report = render(vault, cfg, capsys)
    h = pd.rule8(RULE)
    path.write_text(path.read_text().replace(f'rule: "{RULE}"', 'rule: "Measure from entry into the state"'))
    add_lines(report, f"lesson [[Approved lesson]] apply {h}")
    rc, out, err = run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)
    assert rc == 0, err
    assert f"apply {h} · not applied: rule changed since the diff" in report.read_text()
    assert pc.Page.read(path).get("status") == "approved" and "## Lessons" not in (vault / "Notes/Projects/Project - Example.md").read_text()
    assert json.loads(out)["not_applied"][0]["detail"] == "rule changed since the diff"
    again = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert again["applied"] == 0 and again["not_applied_count"] == 0   # final for the week
    lines = {p.line for p in collect(cfg).proposals}
    assert f"lesson [[Approved lesson]] apply {pd.rule8('Measure from entry into the state')}" in lines and f"lesson [[Approved lesson]] apply {h}" not in lines


def test_two_apply_lines_and_a_plan_on_one_page_all_land_in_one_run(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    add_lesson(vault)
    add_lesson(vault, "Second lesson", rule="Name the file before the write")
    report = render(vault, cfg, capsys)
    add_lines(report, f"lesson [[Approved lesson]] apply {pd.rule8(RULE)}", "plan [[Project - Example]]: land the lessons",
              f"lesson [[Second lesson]] apply {pd.rule8('Name the file before the write')}")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 3 and summary["not_applied_count"] == 0, summary
    text = (vault / "Notes/Projects/Project - Example.md").read_text()
    section = text.split("## Lessons\n", 1)[1].split("\n## ", 1)[0]
    assert text.count("## Lessons\n") == 1 and section.index(RULE) < section.index("Name the file before the write")
    assert "land the lessons" in text


def test_a_refused_live_check_is_not_applied_and_final_for_the_week(tmp_path, capsys):
    vault, cfg, repo = make_vault(tmp_path, mirror=False)   # the repo has no PROJECT.md: its visibility is unknown
    add_lesson(vault, "Measure from entry", rule="Measure age from entry into the state", promote_to="repo-agents")
    report = render(vault, cfg, capsys)
    add_lines(report, f"lesson [[Measure from entry]] apply {pd.rule8('Measure age from entry into the state')}")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["not_applied_count"] == 1 and summary["not_applied"][0]["detail"].startswith("public repo or visibility unknown")
    assert "· not applied: public repo or visibility unknown" in report.read_text() and not (repo / "AGENTS.md").exists()
    assert ledger(vault)["keys"][summary["not_applied"][0]["key"]]["result"] == "not applied"
    again = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert again["not_applied_count"] == 0 and again["applied"] == 0


def test_an_applied_promote_to_carries_the_ready_apply_line_which_lands_in_the_same_week(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "lesson [[Measure from entry]] promote to project")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    h = pd.rule8("Measure age from entry into the state")
    ready = f"ready: lesson [[Measure from entry]] apply {h}; lands as: under ## Lessons in [[Project - Example]]: - Measure age from entry into the state"
    assert summary["done"][0]["detail"] == ready
    marked = next(ln for ln in report.read_text().split("\n") if ln.startswith("- lesson [[Measure from entry]] promote to project"))
    assert marked.startswith(f"- lesson [[Measure from entry]] promote to project · applied 2026-12-06 · ready: lesson [[Measure from entry]] apply {h}; lands as: ")
    assert pw.OUTCOME_MARKER_RX.search(marked)   # read as marked: never parsed again
    assert run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)[0] == 3
    add_lines(report, f"lesson [[Measure from entry]] apply {h}")
    assert run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)[0] == 0
    assert "- Measure age from entry into the state <!-- lesson: " in (vault / "Notes/Projects/Project - Example.md").read_text()


def test_ok_keeps_the_ready_line_of_its_promote_proposal(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "ok 1,5")   # 1 keeps an idea, 5 promotes the lesson to repo-agents
    assert run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)[0] == 0
    marked = next(ln for ln in report.read_text().split("\n") if ln.startswith("- ok 1,5"))
    assert marked.startswith("- ok 1,5 · applied 2026-12-06 · ready: lesson [[Measure from entry]] apply ")


# ------------------------------------------------------------ a set refused with 7 is rolled back and retried (§6)
def fail_once(monkeypatch, when) -> dict:
    """``write_changes`` raises 7 the first time ``when(changes, call number)`` holds, as a file changed under the set would."""
    real, state = pd.write_changes, {"calls": 0, "failed": 0}

    def write(changes):
        state["calls"] += 1
        if not state["failed"] and when(changes, state["calls"]):
            state["failed"] += 1
            raise pc.PortfolioError(7, "a file changed since the plan was made; nothing written, re-run")
        real(changes)
    monkeypatch.setattr(pd, "write_changes", write)
    return state


def test_set_two_of_three_hits_7_and_sets_one_and_three_land(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] park until 2027-03-01: quiet", "task [[Fresh task]] done", "plan [[Project - Example]]: next step")
    state = fail_once(monkeypatch, lambda changes, _: any(c.path.name == "Fresh task.md" for c in changes))
    rc, _, err = run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)
    assert rc == 7 and state["failed"] == 1, err   # sets one and three landed first
    text = report.read_text()
    assert "quiet · applied 2026-12-06" in text and "next step · applied 2026-12-06" in text and "\n- task [[Fresh task]] done\n" in text
    assert sorted(e["line"] for e in ledger(vault)["keys"].values()) == ["idea [[New idea]] park until 2027-03-01: quiet", "plan [[Project - Example]]: next step"]
    assert "\nstatus: todo\n" in (vault / "Notes/Projects/Tasks/Fresh task.md").read_text()
    assert "- weekly | decisions | 2 applied, 0 not understood | [[Weekly 2026-W49]]" in daily(vault)
    monkeypatch.undo()
    assert run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)[0] == 0
    assert "- task [[Fresh task]] done · applied 2026-12-06" in report.read_text() and "\nstatus: done\n" in (vault / "Notes/Projects/Tasks/Fresh task.md").read_text()
    assert "- weekly | decisions | 3 applied, 0 not understood | [[Weekly 2026-W49]]" in daily(vault)


def test_ok_with_its_second_decision_hitting_7_is_marked_once_next_hour(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "ok 1,3,4")
    fail_once(monkeypatch, lambda _, n: n == 2)
    rc, out, _ = run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)
    first = json.loads(out)
    assert rc == 7 and "\n- ok 1,3,4\n" in report.read_text()   # sets 1 and 3 landed, the line waits for set 2
    assert len(ledger(vault)["keys"]) == 2 and "\nstatus: parked\n" not in (vault / "Notes/Projects/Ideas/Old idea.md").read_text()
    monkeypatch.undo()
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["applied"] == 3 and summary["skipped"] == []
    acks = [e["key"] for run_ in (first, summary) for bucket in ("done", "unknown", "not_applied", "routes", "skipped") for e in run_[bucket]]
    assert len(acks) == 3 and len(set(acks)) == 3   # each decision of the line acknowledged once across both runs, all in the second
    assert not any(first[b] for b in ("done", "unknown", "not_applied", "routes", "skipped"))
    assert report.read_text().count("- ok 1,3,4 · applied 2026-12-06") == 1 and "\nstatus: parked\n" in (vault / "Notes/Projects/Ideas/Old idea.md").read_text()


def test_a_reply_line_hitting_7_leaves_no_journal_entry_and_is_retried(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    render(vault, cfg, capsys)
    replies = tmp_path / "replies.json"
    replies.write_text(json.dumps([{"id": "r1", "body": "task [[Fresh task]] done", "outbox_id": 5, "week": "2026-W49"}]))
    fail_once(monkeypatch, lambda changes, _: any(c.path.name == "Fresh task.md" for c in changes))
    assert run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), capsys=capsys)[0] == 7
    led = ledger(vault)
    assert "r1" not in led.get("replies", {}) and led["keys"] == {}
    monkeypatch.undo()
    assert run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), capsys=capsys)[0] == 0
    assert ledger(vault)["replies"]["r1"]["applied"] == 1 and "\nstatus: done\n" in (vault / "Notes/Projects/Tasks/Fresh task.md").read_text()


def test_a_reply_with_one_applied_and_one_rolled_back_line_exits_7_and_the_second_run_finishes_it(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    render(vault, cfg, capsys)
    replies = tmp_path / "replies.json"
    replies.write_text(json.dumps([{"id": "r1", "body": "idea [[New idea]] park until 2027-03-01: quiet\ntask [[Fresh task]] done", "outbox_id": 5, "week": "2026-W49"}]))
    fail_once(monkeypatch, lambda changes, _: any(c.path.name == "Fresh task.md" for c in changes))
    rc, out, _ = run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)
    summary = json.loads(out)
    assert rc == 7 and [e["line"] for e in summary["done"]] == ["idea [[New idea]] park until 2027-03-01: quiet"]
    led = ledger(vault)
    assert [e["line"] for e in led["keys"].values()] == ["idea [[New idea]] park until 2027-03-01: quiet"] and "r1" not in led.get("replies", {})
    monkeypatch.undo()
    rc, out, _ = run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)
    again = json.loads(out)
    assert rc == 0 and [e["line"] for e in again["done"]] == ["task [[Fresh task]] done"] and [s["result"] for s in again["skipped"]] == ["applied"]
    assert ledger(vault)["replies"]["r1"] == {"processed_on": TODAY, "applied": 2, "not_understood": 0}
    assert (vault / "Notes/Projects/Ideas/New idea.md").read_text().count("| parked |") <= 1 and "\nstatus: done\n" in (vault / "Notes/Projects/Tasks/Fresh task.md").read_text()


def test_the_summary_line_is_rewritten_when_the_set_that_carried_it_is_rolled_back(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] park until 2027-03-01: quiet", "task [[Fresh task]] done")   # the last set carries the summary
    fail_once(monkeypatch, lambda changes, _: any(c.path.name == "Fresh task.md" for c in changes))
    assert run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)[0] == 7
    assert daily(vault).count("- weekly | decisions | 1 applied, 0 not understood | [[Weekly 2026-W49]]") == 1
    monkeypatch.undo()
    assert run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)[0] == 0
    d = daily(vault)
    assert d.count("- weekly | decisions |") == 1 and "- weekly | decisions | 2 applied, 0 not understood | [[Weekly 2026-W49]]" in d


def test_the_ledger_entry_of_an_apply_names_its_targets(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    add_lesson(vault)
    report = render(vault, cfg, capsys)
    add_lines(report, f"lesson [[Approved lesson]] apply {pd.rule8(RULE)}")
    assert run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)[0] == 0
    [entry] = [e for e in ledger(vault)["keys"].values() if e["line"].startswith("lesson [[Approved lesson]] apply")]
    assert entry["targets"] == [str(vault / "Notes/Projects/Project - Example.md")] and "undo" not in entry and entry["result"] == "applied"
    c = pc.load_config(cfg)
    idea = pd.Decision("note", "New idea", {"status": "dropped", "reason": "x"}, "idea [[New idea]] drop: x", "k", pd.Source("file", "W", None, None, 0), 0)
    assert pd.materialise(c, idea, TODAY, "user via weekly", {"keys": {}}, pc.NoteIndex.build(c, pc.note_dirs_for(c, pc.NOTE_TYPES)))[3] == {}


def test_the_ledger_entry_of_a_memory_apply_carries_its_undo_copy(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    memory, undo = tmp_path / "memory", tmp_path / "undo"
    memory.mkdir()
    (memory / "MEMORY.md").write_text("- [x](x.md) — an older line\n")
    cfg.write_text(cfg.read_text() + f'[lessons]\nmemory_dir = "{memory}"\nundo_dir = "{undo}"\n')
    add_lesson(vault, promote_to="memory")
    report = render(vault, cfg, capsys)
    add_lines(report, f"lesson [[Approved lesson]] apply {pd.rule8(RULE)}")
    assert run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)[0] == 0
    [entry] = [e for e in ledger(vault)["keys"].values() if e["line"].startswith("lesson [[Approved lesson]] apply")]
    target = str(memory / "lesson-approved-lesson.md")
    assert entry["targets"] == [target] and entry["undo"] == {target: str(undo / pl.promotion_key("Approved lesson", Path(target), vault))}
    assert (Path(entry["undo"][target]) / "MEMORY.md").read_text() == "- [x](x.md) — an older line\n"


@pytest.mark.parametrize("suffix,marked", [
    (" · applied 2026-12-06", True),
    (" · applied 2026-12-06 · ready: lesson [[Approved lesson]] apply 72a93eee; lands as: under ## Lessons in [[Project - Example]]: - x", True),
    (" · applied 2026-12-06 · then ship", False),
    (" · applied 2026-12-06 · ready: lesson [[Approved lesson]] apply later; lands as: x", False),
])
def test_only_the_exact_ready_shape_extends_an_applied_marker(suffix, marked):
    assert bool(pw.OUTCOME_MARKER_RX.search("- lesson [[Approved lesson]] promote to project" + suffix)) is marked


def test_a_line_typed_after_an_applied_date_is_read_again(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] park until 2027-03-01: quiet · applied 2026-12-06 · then ship")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert len(summary["done"]) + len(summary["unknown"]) == 1   # not skipped as settled


def test_the_ack_of_a_long_rule_keeps_where_it_lands_and_cuts_only_the_rule(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    rule = "Read the page before writing it " + "and check the heading again " * 4 + "see [[Project - Example]] for the reason, then write once."
    add_lesson(vault, status="inbox", rule=rule)
    report = render(vault, cfg, capsys)
    add_lines(report, "lesson [[Approved lesson]] promote to project")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    detail = summary["done"][0]["detail"]
    head = f"ready: lesson [[Approved lesson]] apply {pd.rule8(rule)}; lands as: under ## Lessons in [[Project - Example]]: - Read the page"
    assert detail.startswith(head) and detail.endswith("…") and len(detail) <= pd.ECHO_LIMIT
    assert detail.count("[[") == detail.count("]]")   # the cut never leaves a link open
    marked = next(ln for ln in report.read_text().split("\n") if ln.startswith("- lesson [[Approved lesson]] promote to project"))
    assert pw.OUTCOME_MARKER_RX.search(marked) and marked.count("[[") == marked.count("]]")
    assert pd.clip_rule("ab [[Project - Example]] cd", 10) == "ab…" and pd.clip_rule("short", 10) == "short"


def test_a_malformed_lesson_key_on_apply_is_not_applied(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    path = add_lesson(vault)
    report = render(vault, cfg, capsys)
    path.write_text(path.read_text().replace("created: 2026-11-30\n", "created: 2026-11-30\nmoment:\n  - a\n  - b\n"))
    add_lines(report, f"lesson [[Approved lesson]] apply {pd.rule8(RULE)}")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["not_applied_count"] == 1 and "moment" in summary["not_applied"][0]["detail"], summary


# ------------------------------------------------------------ a line is acknowledged once, with what earlier runs settled
def test_a_rolled_back_ok_line_whose_retry_is_already_so_reports_its_landed_decision_as_done(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "ok 1,8")   # 1 keeps New idea, 8 drops Touched task
    fail_once(monkeypatch, lambda changes, _: any(c.path.name == "Touched task.md" for c in changes))
    first = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert first["done"] == [] and first["skipped"] == []
    monkeypatch.undo()
    task = vault / "Notes/Projects/Tasks/Touched task.md"
    task.write_text(task.read_text().replace("\nstatus: todo\n", "\nstatus: dropped\n"))   # the user dropped it meanwhile
    second = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert [(e["line"], e["result"]) for e in second["done"]] == [("idea [[New idea]] keep", "applied")]
    assert [e["result"] for e in second["skipped"]] == ["already so"] and all(e["source"] == "file:Weekly 2026-W49" for e in second["done"] + second["skipped"])
    assert "- ok 1,8 · applied 2026-12-06" in report.read_text()


def test_a_healed_apply_is_reported_as_done(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    add_lesson(vault)
    page = vault / "Notes/Projects/Project - Example.md"
    key = pl.promotion_key("Approved lesson", page, vault)
    page.write_text(page.read_text().replace("## Status history", f"## Lessons\n\n- {RULE} <!-- lesson: {key} -->\n\n## Status history", 1))
    before = page.read_text()
    report = render(vault, cfg, capsys)
    add_lines(report, f"lesson [[Approved lesson]] apply {pd.rule8(RULE)}")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert [e["result"] for e in summary["done"]] == ["already so"] and summary["skipped"] == []
    assert page.read_text() == before and pc.Page.read(vault / "Notes/Projects/Lessons/Approved lesson.md").get("status") == "promoted"
    assert "apply " + pd.rule8(RULE) + " · already so" in report.read_text()


def test_an_apply_on_a_lesson_not_approved_is_not_applied(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    add_lesson(vault, status="inbox")
    report = render(vault, cfg, capsys)
    add_lines(report, f"lesson [[Approved lesson]] apply {pd.rule8(RULE)}")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert summary["not_applied"][0]["detail"] == "lesson is inbox" and "## Lessons" not in (vault / "Notes/Projects/Project - Example.md").read_text()


def test_vault_agents_and_repo_agents_applies_land(tmp_path, capsys):
    vault, cfg, repo = make_vault(tmp_path, mirror=False)
    (vault / "AGENTS.md").write_text("# Agents\n\nWords.\n")
    (repo / "PROJECT.md").write_text('---\nname: repo\nvisibility: private\nvault_pages:\n  - "[[Project - Example]]"\n---\n\n# repo\n')
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "contract")
    add_lesson(vault, "Vault lesson", rule="Keep the vault tidy", promote_to="vault-agents")
    add_lesson(vault, "Repo lesson", rule="Keep the repo tidy", promote_to="repo-agents")
    report = render(vault, cfg, capsys)
    add_lines(report, f"lesson [[Vault lesson]] apply {pd.rule8('Keep the vault tidy')}", f"lesson [[Repo lesson]] apply {pd.rule8('Keep the repo tidy')}")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert len(summary["done"]) == 2 and summary["not_applied"] == [], summary
    assert "### Lessons from the portfolio\n\n- Keep the vault tidy <!-- lesson: " in (vault / "AGENTS.md").read_text()
    assert "## Lessons from the portfolio\n\n- Keep the repo tidy <!-- lesson: " in (repo.resolve() / "AGENTS.md").read_text()


def test_promote_to_and_apply_in_one_run_land_and_the_tag_covers_their_vault_targets(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path)
    add_lesson(vault, status="inbox")
    report = render(vault, cfg, capsys)
    add_lines(report, "lesson [[Approved lesson]] promote to project", f"lesson [[Approved lesson]] apply {pd.rule8(RULE)}")
    summary = json.loads(run(cfg, "decisions", "--now", LATER, "--apply", "--json", capsys=capsys)[1])
    assert len(summary["done"]) == 2, summary
    assert str(vault / "Notes/Projects/Project - Example.md") in summary["touched"] and str(vault / "AGENTS.md") in summary["touched"]
    assert f"- {RULE} <!-- lesson: " in (vault / "Notes/Projects/Project - Example.md").read_text()


def test_ok_with_two_promote_proposals_keeps_both_ready_lines_without_an_open_link(tmp_path, capsys):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    long = "Write the page once and read it again before the next write " * 3
    add_lesson(vault, "A lesson with a long enough name to fill the marker", rule=long.strip(), status="inbox")
    report = render(vault, cfg, capsys)
    nums = [k for k, p in ledger(vault)["proposals"]["2026-W49"].items() if " promote to " in p["line"]]
    add_lines(report, "ok " + ",".join(nums))
    assert run(cfg, "decisions", "--now", LATER, "--apply", capsys=capsys)[0] == 0
    marked = next(ln for ln in report.read_text().split("\n") if ln.startswith("- ok "))
    assert pw.OUTCOME_MARKER_RX.search(marked) and marked.count("ready: lesson [[") >= 1
    assert marked.count("&#91;") == 0 and marked.count("[[") == marked.count("]]")   # never cut inside a link


# ------------------------------------------------------------ exit 7 on the reply writes and before a render
def test_a_reply_route_whose_ledger_write_hits_7_is_rolled_back_with_json_and_exit_7(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    render(vault, cfg, capsys)
    replies = tmp_path / "replies.json"
    replies.write_text(json.dumps([{"id": "r1", "body": "route 17 to alpha", "outbox_id": 5, "week": "2026-W49"}]))
    fail_once(monkeypatch, lambda changes, _: len(changes) == 1 and changes[0].path.name == ".decisions-ledger.json")
    rc, out, _ = run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)
    summary = json.loads(out)
    assert rc == 7 and summary["routes"] == [] and summary["rolled_back"][0]["source"] == "reply:r1"
    assert ledger(vault)["keys"] == {} and "r1" not in ledger(vault).get("replies", {})
    monkeypatch.undo()
    rc, out, _ = run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)
    assert rc == 0 and [r["item"] for r in json.loads(out)["routes"]] == [17]


def test_a_journal_write_that_hits_7_keeps_the_applied_lines_and_exits_7(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "idea [[New idea]] park until 2027-03-01: quiet")
    replies = tmp_path / "replies.json"
    replies.write_text(json.dumps([{"id": "r1", "body": "task [[Fresh task]] done", "outbox_id": 5, "week": "2026-W49"}]))
    fail_once(monkeypatch, lambda changes, _: len(changes) == 1 and '"replies"' in changes[0].after)
    rc, out, _ = run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)
    summary = json.loads(out)
    assert rc == 7 and sorted(e["source"] for e in summary["done"]) == ["file:Weekly 2026-W49", "reply:r1"]
    assert summary["rolled_back"] == [{"source": "reply:r1", "line_no": 0, "line": "", "key": ""}] and "r1" not in ledger(vault).get("replies", {})
    assert "quiet · applied 2026-12-06" in report.read_text()
    monkeypatch.undo()
    rc, out, _ = run(cfg, "decisions", "--now", LATER, "--apply", "--replies", str(replies), "--json", capsys=capsys)
    again = json.loads(out)
    assert rc == 0 and again["done"] == [] and [e["result"] for e in again["skipped"]] == ["applied"] and ledger(vault)["replies"]["r1"]["applied"] == 1


def test_weekly_apply_does_not_render_over_a_rolled_back_decision(tmp_path, capsys, monkeypatch):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    report = render(vault, cfg, capsys)
    add_lines(report, "task [[Fresh task]] done")
    fail_once(monkeypatch, lambda changes, _: any(c.path.name == "Fresh task.md" for c in changes))
    rc, _, err = run(cfg, "weekly", "--now", "2026-12-13T18:30", "--apply", capsys=capsys, today="2026-12-13")
    assert rc == 7 and "rolled back" in err and not (vault / "Notes/Projects/Weekly/Weekly 2026-W50.md").exists()


# ------------------------------------------------------------ the recogniser and bare names around apply
def test_the_recogniser_reads_a_numbered_apply_and_leaves_prose_alone():
    assert pd.looks_like_decision("5 apply 71015efb") and pd.looks_like_decision("- 5 apply: 71015efb")
    assert not pd.looks_like_decision("We apply the rule every week") and not pd.looks_like_decision("idea apply to everything later on")


def test_apply_inside_a_lesson_name_resolves_unless_a_code_follows(tmp_path):
    vault, cfg, _ = make_vault(tmp_path, mirror=False)
    add_lesson(vault, "When to apply", rule="r")
    add_lesson(vault)
    add_lesson(vault, "Approved lesson apply", rule="a decoy")
    r = parse(cfg, "lesson When to apply drop: obsolete")
    assert isinstance(r, pd.Decision) and (r.page, r.args["status"]) == ("When to apply", "dropped")
    r = parse(cfg, f"lesson Approved lesson apply: {pd.rule8(RULE)}")
    assert isinstance(r, pd.UnparsedLine) and r.message == "apply needs the 8-character code shown in the report"

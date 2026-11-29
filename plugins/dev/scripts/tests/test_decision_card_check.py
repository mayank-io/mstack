"""Tests for decision_card_check.py: the checker behind /dev:decision-card.

One passing card, then one mutation of it per rule. The contract pinned here: a card in
the full shape passes with no findings, every failure names its card and its rule and
exits 1, and a warning never fails a card unless --strict is given.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import decision_card_check as dc  # noqa: E402

PASSING = """\
# Decisions waiting

## 1. Waiting

### D7 — Move the nightly export to the new queue? (2026-01-05)

**Decide.** The export is stopped at the old queue's last run: does it move to the new queue as designed (the queue layout; [design §4](design.md#4-queue-layout))?

**What depends on it.**

| Depends on D7 | Today | After yes |
|---|---|---|
| Nightly export | runs on the old queue | runs on the new queue |
| Retry policy | three tries by hand | handled by the queue |

**Impact of each option.**

| # | Option | What happens | What is lost | Risk | One-way door? |
|---|---|---|---|---|---|
| 1 | Move now (rec) | export runs on the new queue tonight | the old queue's dashboards | a slow first run | **No**: point the job back at the old queue |
| 2 | Drop the old queue too | as 1, and the old queue is deleted | its run history | none found | **Yes**: the run history cannot be restored |

**Why 1.** The new queue retried every failed run in the measurement of 2026-01-05 (40 of 40). Cost is separate: about one day of work.

Background: the old queue was set up before retries existed.

**Answer [ab]:**
"""


def run(tmp_path, text, *args, name="decisions.md"):
    page = tmp_path / name
    page.write_text(text, encoding="utf-8")
    return dc.main([str(page), *args])


def rows(capsys):
    return [line.split("\t") for line in capsys.readouterr().out.splitlines()]


def rules(capsys, level):
    return [r[2] for r in rows(capsys) if r[1] == level]


def test_passing_card_has_no_findings(tmp_path, capsys):
    assert run(tmp_path, PASSING) == 0
    assert rows(capsys) == [["D7", "pass", "-", "5", "Move the nightly export to the new queue? (2026-01-05)"]]


FAILURES = [
    ("decide-missing", "**Decide.** The export", "The export"),
    ("decide-not-question", "as designed (the queue layout; [design §4](design.md#4-queue-layout))?",
     "as designed."),
    ("dependents-table-missing", "| Depends on D7 | Today | After yes |\n|---|---|---|\n"
     "| Nightly export | runs on the old queue | runs on the new queue |\n"
     "| Retry policy | three tries by hand | handled by the queue |\n", "The nightly export and the retry policy.\n"),
    ("dependents-table-missing", "| Depends on D7 | Today | After yes |", "| Thing | Before | Later |"),
    ("dependents-table-missing", "**What depends on it.**", "**Dependents.**"),
    ("options-table-missing", "**Impact of each option.**", "**Options.**"),
    ("door-column-missing", "| Risk | One-way door? |", "| Risk | Undo |"),
    ("door-value", "| **No**: point the job back at the old queue |", "| reversible |"),
    ("door-value", "| **No**: point the job back at the old queue |", "| No: point the job back |"),
    ("door-value", "| **Yes**: the run history cannot be restored |", "| |"),
    ("bare-section-ref", "**Why 1.** The new queue", "**Why 1.** Per §4.2 the new queue"),
    ("bare-section-ref", "Move the nightly export to the new queue?", "Move the export as §4 says?"),
    ("answer-line-missing", "**Answer [ab]:**", "Answer:"),
]


@pytest.mark.parametrize("rule,old,new", FAILURES, ids=[f"{f[0]}-{i}" for i, f in enumerate(FAILURES)])
def test_each_failure_names_its_card_and_rule(tmp_path, capsys, rule, old, new):
    assert old in PASSING
    assert run(tmp_path, PASSING.replace(old, new)) == 1
    captured = capsys.readouterr()
    failed = [line.split("\t") for line in captured.out.splitlines() if "\tfail\t" in line]
    assert [(r[0], r[2]) for r in failed] == [("D7", rule)]
    assert f"FAIL D7: {rule}" in captured.err


WARNINGS = [
    ("title-not-question", "new queue? (2026-01-05)", "new queue (2026-01-05)"),
    ("decide-extra-sentences", "queue-layout))?", "queue-layout))? The rest assumes yes."),
    ("options-columns", "| What is lost | Risk |", "| Cost | Risk |"),
    ("rec-not-first", "Move now (rec)", "Move now"),
    ("door-no-detail", "| **No**: point the job back at the old queue |", "| **No** |"),
    ("door-no-detail", "| **Yes**: the run history cannot be restored |", "| **Yes**: |"),
    ("door-header-old", "| Risk | One-way door? |", "| Risk | Door |"),
    ("door-cell-old", "| **No**: point the job back at the old queue |", "| two-way: point the job back at the old queue |"),
    ("door-cell-old", "| **Yes**: the run history cannot be restored |", "| *one-way*, the run history is gone |"),
    ("why-missing", "**Why 1.** The", "The"),
    ("prose-list", "Background: the old queue was set up before retries existed.",
     "Background: the old queue has dashboards, alerts, a retry script, a run log and a pager rule."),
    ("prose-list", "Background: the old queue was set up before retries existed.",
     "It keeps the dashboards as they are today; the alerts on the old pager; the run log for a year; the retry script."),
]


@pytest.mark.parametrize("rule,old,new", WARNINGS, ids=[f"{w[0]}-{i}" for i, w in enumerate(WARNINGS)])
def test_each_warning_passes_unless_strict(tmp_path, capsys, rule, old, new):
    assert old in PASSING
    text = PASSING.replace(old, new)
    assert run(tmp_path, text) == 0
    assert rules(capsys, "warn") == [rule]
    assert run(tmp_path, text, "--strict") == 1
    assert f"FAIL D7: {rule}" in capsys.readouterr().err


def test_section_ref_inside_link_or_code_is_not_bare(tmp_path, capsys):
    text = PASSING.replace("Background: the", "Background (`§9` is how not to write it; [plan §2.1](<plan a.md#2-1>)): the")
    assert run(tmp_path, text) == 0
    assert rules(capsys, "fail") == []


def test_bare_section_refs_are_listed_with_lines(tmp_path, capsys):
    run(tmp_path, PASSING.replace("Cost is separate", "See §4 and § 11. Cost is separate"))
    message = [r[4] for r in rows(capsys) if r[2] == "bare-section-ref"][0]
    assert message == "section reference outside a link: §4 (line 23), §11 (line 23)"


def test_list_inside_parentheses_is_not_a_prose_list(tmp_path, capsys):
    text = PASSING.replace("Background: the old queue", "Background: the old queue (jobs, alerts, logs, pagers)")
    assert run(tmp_path, text) == 0
    assert rules(capsys, "warn") == []


def test_fenced_code_is_ignored(tmp_path, capsys):
    text = PASSING.replace("**Answer [ab]:**", "```\n### D8 — a card inside code\nsee §3\n```\n\n**Answer [ab]:**")
    assert run(tmp_path, text) == 0
    assert [r[0] for r in rows(capsys)] == ["D7"]


def test_card_ends_at_next_heading_of_same_or_higher_level(tmp_path, capsys):
    text = PASSING + "\n## 2. Notes\n\nA note citing §9 that belongs to no card.\n"
    assert run(tmp_path, text) == 0
    assert rules(capsys, "fail") == []


def second_card(number=8):
    return PASSING.split("### D7", 1)[1].replace("D7", f"D{number}").join((f"\n### D{number}", ""))


def test_duplicate_number_on_the_page(tmp_path, capsys):
    assert run(tmp_path, PASSING + second_card(7)) == 1
    found = [(r[0], r[2], r[4]) for r in rows(capsys) if r[1] == "fail"]
    assert found == [("D7", "duplicate-d-number", "D7 is also on this page at line 29"),
                     ("D7", "duplicate-d-number", "D7 is also on this page at line 5")]


@pytest.mark.parametrize("where", ["archive/decisions-archive.md", "decisions-archive.md"])
def test_duplicate_number_in_the_default_archive(tmp_path, capsys, where):
    archive = tmp_path / where
    archive.parent.mkdir(exist_ok=True)
    archive.write_text("# Archive\n\n### D7 — an answered card (2025-12-01)\n\n### D3 — another\n", encoding="utf-8")
    assert run(tmp_path, PASSING) == 1
    captured = capsys.readouterr()
    assert f"D7 is also in the archive {archive} at line 3" in captured.out
    assert f"archive checked: {archive}" in captured.err


def test_named_archive_and_no_archive(tmp_path, capsys):
    other = tmp_path / "old.md"
    other.write_text("### D7 — an answered card\n", encoding="utf-8")
    assert run(tmp_path, PASSING, "--archive", str(other)) == 1
    default = tmp_path / "decisions-archive.md"
    default.write_text("### D7 — an answered card\n", encoding="utf-8")
    capsys.readouterr()
    assert run(tmp_path, PASSING, "--no-archive") == 0
    assert "archive checked" not in capsys.readouterr().err


def test_only_checks_the_named_cards(tmp_path, capsys):
    text = PASSING + second_card(8).replace("**Answer [ab]:**", "")
    assert run(tmp_path, text) == 1
    capsys.readouterr()
    assert run(tmp_path, text, "--only", "D7") == 0
    assert [r[0] for r in rows(capsys)] == ["D7"]
    assert run(tmp_path, text, "--only", "7,d8") == 1
    assert sorted({r[0] for r in rows(capsys)}) == ["D7", "D8"]


def test_only_still_sees_duplicates_of_the_named_card(tmp_path, capsys):
    assert run(tmp_path, PASSING + second_card(7), "--only", "D7") == 1
    assert set(rules(capsys, "fail")) == {"duplicate-d-number"}


@pytest.mark.parametrize("only,message", [("D99", "not on the page: D99"), ("seven", "--only takes D numbers")])
def test_only_with_an_unknown_card_is_a_usage_error(tmp_path, capsys, only, message):
    assert run(tmp_path, PASSING, "--only", only) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert message in captured.err


def test_answer_tag_must_match_when_given(tmp_path, capsys):
    assert run(tmp_path, PASSING, "--answer-tag", "ab") == 0
    capsys.readouterr()
    assert run(tmp_path, PASSING, "--answer-tag", "cd") == 1
    assert rules(capsys, "fail") == ["answer-line-missing"]


def test_missing_page_is_exit_2_with_nothing_on_stdout(tmp_path, capsys):
    assert dc.main([str(tmp_path / "absent.md")]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "absent.md" in captured.err


def test_page_without_cards_passes_with_a_zero_count(tmp_path, capsys):
    assert run(tmp_path, "# Decisions\n\nNothing waits.\n") == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "0 cards, 0 pass, 0 fail, 0 warnings" in captured.err


def test_json_output_carries_the_same_findings(tmp_path, capsys):
    assert run(tmp_path, PASSING.replace("**Answer [ab]:**", ""), "--json") == 1
    data = json.loads(capsys.readouterr().out)
    assert [(c["card"], c["passes"], [f["rule"] for f in c["findings"]]) for c in data] == [
        ("D7", False, ["answer-line-missing"])]


def test_summary_and_messages_go_to_stderr_only(tmp_path, capsys):
    run(tmp_path, PASSING)
    captured = capsys.readouterr()
    assert "1 cards, 1 pass, 0 fail, 0 warnings" in captured.err
    assert "decision_card_check" not in captured.out


def test_help_exits_zero_and_lists_the_rules(capsys):
    with pytest.raises(SystemExit) as exit_info:
        dc.main(["--help"])
    assert exit_info.value.code == 0
    out = capsys.readouterr().out
    for rule in ("decide-missing", "door-value", "bare-section-ref", "duplicate-d-number", "--only"):
        assert rule in out


@pytest.mark.parametrize("tail", [" (the rest assumes yes)", " (D8 and D9 assume yes; see [plan §2](plan.md#2)).", " (one) (two)", " (it is pane-scoped (the table ([design §3](d.md#3))))."])
def test_parenthetical_after_the_question_is_part_of_the_sentence(tmp_path, capsys, tail):
    assert run(tmp_path, PASSING.replace("queue-layout))?", "queue-layout))?" + tail)) == 0
    assert rules(capsys, "warn") == []


def test_decide_paragraph_is_exempt_from_prose_list(tmp_path, capsys):
    text = PASSING.replace("does it move to the new queue as designed",
                           "do the export, the alerts, the retry script, the run log and the pager rule move as designed")
    assert run(tmp_path, text) == 0
    assert rules(capsys, "warn") == []


def test_old_door_word_without_detail_gets_both_warnings(tmp_path, capsys):
    text = PASSING.replace("| **No**: point the job back at the old queue |", "| two-way |")
    assert run(tmp_path, text) == 0
    assert rules(capsys, "warn") == ["door-cell-old", "door-no-detail"]


def test_bold_colon_inside_the_emphasis_is_accepted(tmp_path, capsys):
    text = PASSING.replace("| **No**: point the job back at the old queue |", "| **No:** point the job back |")
    assert run(tmp_path, text) == 0
    assert rules(capsys, "warn") == []

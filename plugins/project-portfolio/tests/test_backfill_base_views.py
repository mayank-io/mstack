"""backfill_base_views: one view copied from the template into every project and program base, once."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import backfill_base_views as bb  # noqa: E402
import portfolio_core as pc  # noqa: E402

from test_triage import make_vault  # noqa: E402

TEMPLATE = '''filters:
  and:
    - 'list(project).contains(link("Project - <name>"))'

properties:
  file.name:
    displayName: Name

views:
  - type: table
    name: Tasks
    filters:
      and:
        - 'type == "task"'
    order:
      - file.name

  - type: table
    name: Lessons
    filters:
      and:
        - 'type == "lesson"'
        - file.inFolder("Notes/Projects/Lessons")
    order:
      - file.name
      - note.rule
    sort:
      - property: note.created
        direction: DESC
'''


def base_for(name: str, prefix: str = "Project", *, with_lessons: bool = False, trailing_key: bool = False) -> str:
    text = TEMPLATE.replace("Project - <name>", f"{prefix} - {name}")
    if not with_lessons:
        text = text.split("\n  - type: table\n    name: Lessons")[0] + "\n"
    if trailing_key:
        text += "summaries:\n  x: 1\n"
    return text


@pytest.fixture
def bases(tmp_path):
    _, c = make_vault(tmp_path)
    cfg = pc.load_config(c)
    d = cfg.vault / "Bases"
    d.mkdir()
    (d / "Project Template.base").write_text(TEMPLATE)
    (d / "Alpha.base").write_text(base_for("Alpha", "Program"))
    (d / "Beta.base").write_text(base_for("Beta"))
    (d / "Gamma.base").write_text(base_for("Gamma", with_lessons=True))
    (d / "People.base").write_text("filters:\n  and:\n    - 'type == \"person\"'\nviews:\n  - type: table\n    name: All\n")
    return c, d


def test_extract_view_is_the_whole_block():
    block = bb.extract_view(TEMPLATE, "Lessons")
    assert block.startswith("  - type: table\n    name: Lessons\n") and block.endswith("direction: DESC\n")
    assert "name: Tasks" not in block
    with pytest.raises(pc.PortfolioError) as e:
        bb.extract_view(TEMPLATE, "Nope")
    assert e.value.code == 1


def test_prefixes_come_from_the_config(bases):
    c, d = bases
    (d / "Delta.base").write_text(base_for("Delta", "Projekt"))
    assert bb.page_name((d / "Delta.base").read_text()) is None
    assert bb.page_name((d / "Delta.base").read_text(), ("Projekt - ",)) == "Delta"
    out = bb.backfill(d, d / "Project Template.base", "Lessons", dry_run=True, prefixes=("Projekt - ",))
    assert out["bases"] == ["Delta.base"]


def test_extract_view_outside_a_type_block_is_an_error_not_a_crash():
    with pytest.raises(pc.PortfolioError) as e:
        bb.extract_view("views:\n    name: Lessons\n  - type: table\n    name: Other\n", "Lessons")
    assert e.value.code == 1


def test_cli_refuses_a_template_outside_the_vault(bases, tmp_path, capsys):
    c, d = bases
    outside = tmp_path / "Outside.base"
    outside.write_text(TEMPLATE)
    rc = bb.main(["--config", str(c), "--template", str(outside), "--dry-run"])
    assert rc == 2 and "inside the vault" in capsys.readouterr().err


def test_backfill_updates_once_and_skips_the_rest(bases):
    c, d = bases
    dry = bb.backfill(d, d / "Project Template.base", "Lessons", dry_run=True)
    assert (dry["updated"], dry["skipped"], dry["bases"], dry["dry_run"]) == (2, 1, ["Alpha.base", "Beta.base"], True)
    assert "name: Lessons" not in (d / "Alpha.base").read_text()
    out = bb.backfill(d, d / "Project Template.base", "Lessons", dry_run=False)
    assert (out["updated"], out["skipped"]) == (2, 1)
    alpha = (d / "Alpha.base").read_text()
    assert alpha.count("name: Lessons") == 1 and alpha.endswith("direction: DESC\n")
    assert alpha.index("name: Tasks") < alpha.index("name: Lessons")
    assert 'link("Program - Alpha")' in alpha and "<name>" not in alpha
    assert "name: Lessons" not in (d / "People.base").read_text()
    again = bb.backfill(d, d / "Project Template.base", "Lessons", dry_run=False)
    assert (again["updated"], again["skipped"]) == (0, 3)
    assert (d / "Alpha.base").read_text() == alpha


def test_a_base_with_a_key_after_views_stops_the_run_and_writes_nothing(bases):
    c, d = bases
    (d / "Delta.base").write_text(base_for("Delta", trailing_key=True))
    with pytest.raises(pc.PortfolioError) as e:
        bb.backfill(d, d / "Project Template.base", "Lessons", dry_run=False)
    assert e.value.code == 1 and "Delta.base" in str(e.value)
    assert "name: Lessons" not in (d / "Beta.base").read_text()


def test_cli(bases, capsys):
    c, d = bases
    assert bb.main(["--config", str(c), "--dry-run"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["updated"] == 2
    assert bb.main(["--config", str(c), "--template", "Bases/missing.base"]) == 2
    assert bb.main(["--config", str(c), "--view", "Nope"]) == 1

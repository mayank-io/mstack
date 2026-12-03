"""Tests for portfolio_lessons.py (M4 7c1): the fourteen smoke rows of the plan's §4.1 as diff, the seven that write as apply,
the second apply, the heal, all or nothing across repos, the refusal order, the managed section, file modes, the daily line,
the memory file and index, the key values, and the mirror tag that sees only vault files.
Every test builds a throwaway vault, repos and memory dir under tmp_path with synthetic names.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import portfolio as pf
import portfolio_core as pc
import portfolio_lessons as pl
import portfolio_transitions as pt
import portfolio_weekly as pw

TODAY = "2026-12-06"
RULE = "Measure how long something has waited from the moment it entered its state, never from when it was created and never from its last write."
GIT_ENV = dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
VAULT_AGENTS = "# Agents\n\n## Working Rules\n\n- an existing rule\n\n## Later Section\n\nLater words.\n"


def git(cwd: Path, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, env=GIT_ENV, check=False)
    assert r.returncode == 0, r.stderr
    return r.stdout


def page(name: str, repos: tuple[str, ...] = (), ptype: str = "project") -> str:
    if ptype == "program":
        return f"---\ntype: program\narea: personal\n---\n\n# {name}\n\nA program.\n"
    repo_lines = "repos:\n" + "".join(f"  - {r}\n" for r in repos) if repos else "repos: []\n"
    return (f"---\ntype: project\nstatus: active\nstatus_since: 2026-11-30\narea: personal\ngoal: \"a goal\"\n{repo_lines}---\n\n# {name}\n\n"
            "## Overview\n\nWords.\n\n## Status history\n\n| Date | From | To | Reason | By |\n|---|---|---|---|---|\n\n## Notes\n")


def lesson_text(rule: str = RULE, promote_to: str = "project", project: str | None = "Project - Alpha", status: str = "approved", moment: str = "") -> str:
    proj = f"project: \"[[{project}]]\"\n" if project else ""
    mom = f"moment: {json.dumps(moment)}\n" if moment else ""
    return (f"---\ntype: lesson\n{proj}status: {status}\nrule: {json.dumps(rule)}\n{mom}promote_to: {promote_to}\npromoted_to: \"\"\n"
            "created: 2026-11-30\n---\n\n# Lesson\n\n## Original capture\n\nx\n\n## Promotion\n\n## Status history\n\n"
            "| Date | From | To | Reason | By |\n|---|---|---|---|---|\n")


def make_repo(root: Path, name: str, *, visibility: str | None = "private", pages: tuple[str, ...] = ("Project - Alpha",),
              agents: str | None = "# Repo agents\n\nRepo words.\n") -> Path:
    repo = root / name
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    vis = f"visibility: {visibility}\n" if visibility else ""
    vp = "vault_pages:\n" + "".join(f"  - \"[[{p}]]\"\n" for p in pages)
    (repo / "PROJECT.md").write_text(f"---\nname: {name}\n{vis}{vp}---\n\n# {name}\n")
    if agents is not None:
        (repo / "AGENTS.md").write_text(agents)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "seed")
    return repo


class World:
    def __init__(self, tmp_path: Path, *, mirror: bool = False, public: tuple[str, ...] = (), memory: bool = True, extra: str = ""):
        self.root = tmp_path.resolve()
        self.vault = self.root / "vault"
        for d in ("Notes/Projects/Lessons", "Notes/Projects/Tasks", "Notes/Projects/Ideas", "Daily Notes", "Templates"):
            (self.vault / d).mkdir(parents=True)
        self.repos = self.root / "repos"
        self.priv = make_repo(self.repos, "alpha-repo")
        P = self.vault / "Notes/Projects"
        (P / "Project - Alpha.md").write_text(page("Project - Alpha", (str(self.priv),)))
        (P / "Project - Empty.md").write_text(page("Project - Empty"))
        (P / "Program - Tools.md").write_text(page("Program - Tools", ptype="program"))
        (self.vault / "AGENTS.md").write_text(VAULT_AGENTS)
        (self.vault / "Daily Notes" / f"{TODAY}.md").write_text("## Notes\n\n- a line\n\n## Tomorrow\n")
        (self.vault / "Templates/Daily Note Template.md").write_text("## Notes\n\n## Tomorrow\n")
        self.memory = self.root / "memory"
        self.undo = self.root / "undo"
        self.memory.mkdir()
        self.git_dir = ""
        if mirror:
            gd = self.root / "mirror.git"
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(gd)], check=True, env=GIT_ENV)
            subprocess.run(["git", "--git-dir", str(gd), "config", "core.bare", "false"], check=True, env=GIT_ENV)
            subprocess.run(["git", "--git-dir", str(gd), "config", "core.worktree", str(self.vault)], check=True, env=GIT_ENV)
            subprocess.run(["git", "--git-dir", str(gd), "--work-tree", str(self.vault), "add", "-A"], check=True, env=GIT_ENV)
            subprocess.run(["git", "--git-dir", str(gd), "--work-tree", str(self.vault), "commit", "-q", "-m", "seed"], check=True, env=GIT_ENV)
            self.git_dir = str(gd)
        mem = f'memory_dir = "{self.memory}"\nundo_dir = "{self.undo}"\n' if memory else ""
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
[lessons]
{mem}vault_before = "## Later Section"
public_repos = {json.dumps(list(public))}
{extra}
''')

    @property
    def cfg(self) -> pc.Config:
        return pc.load_config(self.cfg_path)

    def add_lesson(self, name: str = "Measure from entry", **kw) -> Path:
        path = self.vault / "Notes/Projects/Lessons" / f"{name}.md"
        path.write_text(lesson_text(**kw))
        return path

    def add_project(self, name: str, *repos: Path) -> Path:
        path = self.vault / "Notes/Projects" / f"{name}.md"
        path.write_text(page(name, tuple(str(r) for r in repos)))
        return path

    def info(self, name: str = "Measure from entry") -> pw.LessonInfo:
        p = pc.Page.read(self.vault / "Notes/Projects/Lessons" / f"{name}.md")
        return pw.lesson_from_page(self.cfg, p, [])

    def diffs(self, name: str = "Measure from entry") -> list[pl.PromotionDiff]:
        return pl.promotion_diffs(self.cfg, self.info(name))

    def refusal(self, name: str = "Measure from entry") -> str | None:
        """The apply-time answer: the diffs' own refusals, then the live repo checks."""
        return pl.live_refusals(self.cfg, self.info(name), self.diffs(name))

    def run(self, *args: str, capsys) -> tuple[int, str, str]:
        rc = pf.main(["--config", str(self.cfg_path), "--today", TODAY, "promote-lesson", *args])
        out = capsys.readouterr()
        return rc, out.out, out.err

    def lesson_page(self, name: str = "Measure from entry") -> pc.Page:
        return pc.Page.read(self.vault / "Notes/Projects/Lessons" / f"{name}.md")

    def daily(self) -> str:
        return (self.vault / "Daily Notes" / f"{TODAY}.md").read_text()

    def snapshot(self) -> dict[str, str]:
        out = {}
        for base in (self.vault, self.repos, self.memory, self.undo):
            if base.exists():
                for p in sorted(base.rglob("*")):
                    if p.is_file() and ".git" not in p.parts:
                        out[str(p)] = p.read_text()
        return out


def key_of(name: str, rel_or_abs: str) -> str:
    return hashlib.sha256(f"{name}\0{rel_or_abs}".encode()).hexdigest()[:16]


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


# =================================================================== the fourteen smoke rows as diff (14)
def test_row01_diff_project_page_under_lessons(world):
    world.add_lesson()
    [d] = world.diffs()
    page_path = world.vault / "Notes/Projects/Project - Alpha.md"
    key = key_of("Measure from entry", "Notes/Projects/Project - Alpha.md")
    assert (d.kind, d.path, d.heading, d.key, d.refusal) == ("project", page_path, "## Lessons", key, None)
    assert d.line == f"- {RULE} <!-- lesson: {key} -->"
    assert (d.create_file, d.create_heading) == (False, True)


def test_row02_diff_two_repos_one_public(world):
    pub = make_repo(world.repos, "beta-public", visibility="public", pages=("Project - Beta",))
    priv = make_repo(world.repos, "beta-private", pages=("Project - Beta",))
    world.add_project("Project - Beta", priv, pub)
    world.add_lesson(promote_to="repo-agents", project="Project - Beta")
    d1, d2 = world.diffs()
    assert d1.path == priv / "AGENTS.md" and d2.path == pub / "AGENTS.md" and d1.refusal is None and d2.refusal is None   # the render runs no git
    assert world.refusal() == f"public repo or visibility unknown: {pub}"


def test_row03_diff_repo_agents_existing_and_missing_file(world):
    world.add_lesson(promote_to="repo-agents")
    [d] = world.diffs()
    assert (d.kind, d.path, d.heading, d.refusal) == ("repo-agents", world.priv / "AGENTS.md", "## Lessons from the portfolio", None)
    assert d.key == key_of("Measure from entry", str(world.priv / "AGENTS.md")) and (d.create_file, d.create_heading) == (False, True)
    bare = make_repo(world.repos, "gamma-repo", pages=("Project - Gamma",), agents=None)
    world.add_project("Project - Gamma", bare)
    world.add_lesson("Gamma lesson", promote_to="repo-agents", project="Project - Gamma")
    [g] = world.diffs("Gamma lesson")
    assert g.refusal is None and (g.create_file, g.create_heading) == (True, True)


def test_row04_diff_vault_agents(world):
    world.add_lesson(promote_to="vault-agents")
    [d] = world.diffs()
    assert (d.kind, d.path, d.heading, d.refusal) == ("vault-agents", world.vault / "AGENTS.md", "### Lessons from the portfolio", None)
    assert d.key == key_of("Measure from entry", "AGENTS.md") and d.create_heading


def test_row05_diff_memory(world):
    world.add_lesson("Measure a queue age from entry into the state", promote_to="memory")
    [d] = world.diffs("Measure a queue age from entry into the state")
    assert d.path == world.memory / "lesson-measure-a-queue-age-from-entry-into-the-state.md" and d.refusal is None and d.create_file
    assert f"lesson_key: {d.key}" in d.line


def test_row05b_memory_dir_empty_is_refused(tmp_path):
    w = World(tmp_path, memory=False)
    w.add_lesson(promote_to="memory")
    assert [d.refusal for d in w.diffs()] == ["no memory_dir configured"]


def test_row06_diff_no_project(world):
    for target in ("project", "repo-agents"):
        world.add_lesson(promote_to=target, project=None)
        assert [d.refusal for d in world.diffs()] == ["lesson has no project"]


def test_row07_diff_project_without_repos(world):
    world.add_lesson(promote_to="repo-agents", project="Project - Empty")
    assert [d.refusal for d in world.diffs()] == ["project has no repos"]


def test_row08_diff_program_page(world):
    world.add_lesson(project="Program - Tools")
    [d] = world.diffs()
    assert d.refusal is None and d.path.name == "Program - Tools.md" and d.create_heading
    world.add_lesson(promote_to="repo-agents", project="Program - Tools")
    assert [d.refusal for d in world.diffs()] == ["program has no repos"]


def test_row09_diff_repo_does_not_name_the_page(world, tmp_path):
    other = make_repo(world.repos, "other-repo", pages=("Project - Someone Else",))
    world.add_project("Project - Alpha", other)
    world.add_lesson(promote_to="repo-agents")
    assert world.refusal() == f"{other} does not name the page"
    # PROJECT.md that resolves outside the repo (a link to another repo's contract) does not count either
    linked = make_repo(world.repos, "linked-repo")
    (linked / "PROJECT.md").unlink()
    (linked / "PROJECT.md").symlink_to(world.priv / "PROJECT.md")
    world.add_project("Project - Alpha", linked)
    assert world.refusal() == f"{linked} does not name the page"


def test_row10_diff_dirty_or_symlinked_agents(world):
    world.add_lesson(promote_to="repo-agents")
    (world.priv / "AGENTS.md").write_text("# Repo agents\n\nEdited words.\n")
    assert world.refusal() == "AGENTS.md has uncommitted changes"
    git(world.priv, "checkout", "--", "AGENTS.md")
    (world.priv / "AGENTS.md").unlink()
    (world.priv / "AGENTS.md").symlink_to(world.root / "elsewhere.md")
    git(world.priv, "add", "-A")
    git(world.priv, "commit", "-q", "-m", "link")
    assert world.refusal() == f"{world.priv / 'AGENTS.md'} is a symlink"


def test_row11_diff_target_already_carries_the_key(world):
    world.add_lesson()
    [d] = world.diffs()
    p = world.vault / "Notes/Projects/Project - Alpha.md"
    p.write_text(pl.append_under(p.read_text(), "## Lessons", d.line, "## Status history"))
    [again] = world.diffs()
    assert again.refusal is None and pl.carries_key(again)
    changes, word = pl.plan_promotion(world.cfg, world.info(), [again], TODAY, "user")
    assert word == "already so" and {c.path.name for c in changes} == {"Measure from entry.md", f"{TODAY}.md"}


def test_row12_diff_rule_edited_since_the_diff(world):
    world.add_lesson()
    frozen = world.info()
    diffs = pl.promotion_diffs(world.cfg, frozen)   # the render's diff, from the frozen lesson
    assert diffs[0].refusal is None and RULE in diffs[0].line
    world.add_lesson(rule=RULE + " Edited.")
    with pytest.raises(pc.PortfolioError) as e:
        pl.plan_promotion(world.cfg, frozen, diffs, TODAY, "user")
    assert e.value.code == 10 and str(e.value) == "rule changed since the diff"


def test_row13_diff_rule_with_comment_and_newline(world):
    rule = "Keep <!-- this --> out\nof the key"
    world.add_lesson(rule=rule)
    [d] = world.diffs()
    assert d.line == f"- Keep < !-- this --> out of the key <!-- lesson: {d.key} -->"
    assert world.info().rule == rule and pl.rule8(rule) == hashlib.sha256(rule.encode()).hexdigest()[:8]


def test_row14_diff_memory_slug_collides(world):
    world.add_lesson(promote_to="memory")
    (world.memory / "lesson-measure-from-entry.md").write_text("---\nname: x\nmetadata:\n  lesson_key: 0123456789abcdef\n---\n\nother\n")
    assert [d.refusal for d in world.diffs()] == ["memory file exists"]


# =================================================================== the seven that write, as apply (7)
def test_row01_apply_project_page(world, capsys):
    world.add_lesson()
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 0, err
    text = (world.vault / "Notes/Projects/Project - Alpha.md").read_text()
    key = key_of("Measure from entry", "Notes/Projects/Project - Alpha.md")
    assert f"Words.\n\n## Lessons\n\n- {RULE} <!-- lesson: {key} -->\n\n## Status history\n" in text
    lp = world.lesson_page()
    assert lp.get("status") == "promoted" and lp.get("promoted_to") == "[[Project - Alpha]]"
    row = pc.newest_history_row(lp, "## Status history", "status")
    assert row["to"] == "status: promoted" and row["from"] == "status: approved" and row["reason"] == "apply 71015efb"


def test_row03_apply_repo_agents(world, capsys):
    world.add_lesson(promote_to="repo-agents")
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 0, err
    key = key_of("Measure from entry", str(world.priv / "AGENTS.md"))
    assert (world.priv / "AGENTS.md").read_text() == f"# Repo agents\n\nRepo words.\n\n## Lessons from the portfolio\n\n- {RULE} <!-- lesson: {key} -->\n"
    assert world.lesson_page().get("promoted_to") == f"{world.priv}/AGENTS.md"
    assert git(world.priv, "status", "--porcelain") == " M AGENTS.md\n"   # left uncommitted on the checked-out branch
    bare = make_repo(world.repos, "gamma-repo", pages=("Project - Gamma",), agents=None)
    world.add_project("Project - Gamma", bare)
    world.add_lesson("Gamma lesson", promote_to="repo-agents", project="Project - Gamma")
    rc, _, err = world.run("Gamma lesson", "--apply", capsys=capsys)
    assert rc == 0, err
    gkey = key_of("Gamma lesson", str(bare / "AGENTS.md"))
    assert (bare / "AGENTS.md").read_text() == f"## Lessons from the portfolio\n\n- {RULE} <!-- lesson: {gkey} -->\n"


def test_row04_apply_vault_agents(world, capsys):
    world.add_lesson(promote_to="vault-agents")
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 0, err
    key = key_of("Measure from entry", "AGENTS.md")
    assert (world.vault / "AGENTS.md").read_text() == VAULT_AGENTS.replace(
        "## Later Section", f"### Lessons from the portfolio\n\n- {RULE} <!-- lesson: {key} -->\n\n## Later Section")
    assert world.lesson_page().get("promoted_to") == "AGENTS.md"


def test_row05_apply_memory(world, capsys):
    name = "Measure a queue age from entry into the state"
    world.add_lesson(name, promote_to="memory", moment="the weekly report aged a task by its last edit")
    rc, _, err = world.run(name, "--apply", capsys=capsys)
    assert rc == 0, err
    mem = world.memory / "lesson-measure-a-queue-age-from-entry-into-the-state.md"
    assert mem.is_file()
    assert (world.memory / "MEMORY.md").read_text() == f"- [{name}](lesson-measure-a-queue-age-from-entry-into-the-state.md) — {RULE[:60]}\n"
    assert world.lesson_page(name).get("promoted_to") == str(mem)


def test_row08_apply_program_page_at_the_end(world, capsys):
    world.add_lesson(project="Program - Tools")
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 0, err
    key = key_of("Measure from entry", "Notes/Projects/Program - Tools.md")
    assert (world.vault / "Notes/Projects/Program - Tools.md").read_text().endswith(f"A program.\n\n## Lessons\n\n- {RULE} <!-- lesson: {key} -->\n")


def test_row11_apply_heals_status(world, capsys):
    world.add_lesson()
    [d] = world.diffs()
    p = world.vault / "Notes/Projects/Project - Alpha.md"
    p.write_text(pl.append_under(p.read_text(), "## Lessons", d.line, "## Status history"))
    before = p.read_text()
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 3 and "already so" in err
    assert p.read_text() == before   # the target is not written twice
    lp = world.lesson_page()
    assert lp.get("status") == "promoted" and lp.get("promoted_to") == "[[Project - Alpha]]"
    assert "(healed: the target already carried the key)" in world.daily()


def test_row13_apply_rule_with_comment_and_newline(world, capsys):
    rule = "Keep <!-- this --> out\nof the key"
    world.add_lesson(rule=rule)
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 0, err
    key = key_of("Measure from entry", "Notes/Projects/Project - Alpha.md")
    text = (world.vault / "Notes/Projects/Project - Alpha.md").read_text()
    assert f"- Keep < !-- this --> out of the key <!-- lesson: {key} -->\n" in text and text.count("<!-- lesson:") == 1
    assert f"apply {pl.rule8(rule)}" in world.daily()


# =================================================================== second apply, heal, all or nothing, refusal order (4)
def test_second_apply_is_already_so(world, capsys):
    world.add_lesson(promote_to="repo-agents")
    assert world.run("Measure from entry", "--apply", capsys=capsys)[0] == 0
    snap = world.snapshot()
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 3 and "already so" in err and "already promoted" in err
    assert world.snapshot() == snap


def test_heal_through_plan_promotion_returns_the_status_changes(world):
    world.add_lesson(promote_to="vault-agents")
    [d] = world.diffs()
    a = world.vault / "AGENTS.md"
    a.write_text(pl.append_under(a.read_text(), d.heading, d.line, "## Later Section"))
    changes, word = pl.plan_promotion(world.cfg, world.info(), world.diffs(), TODAY, "user")
    assert word == "already so" and a not in {c.path for c in changes}
    pc.write_changes(changes)
    assert world.lesson_page().get("status") == "promoted" and world.lesson_page().get("promoted_to") == "AGENTS.md"


def test_two_repos_are_one_all_or_nothing_write(world, capsys):
    r1 = make_repo(world.repos, "delta-one", pages=("Project - Delta",))
    r2 = make_repo(world.repos, "delta-two", pages=("Project - Delta",))
    world.add_project("Project - Delta", r1, r2)
    world.add_lesson(promote_to="repo-agents", project="Project - Delta")
    (r2 / "AGENTS.md").write_text("# Repo agents\n\nHand edit.\n")
    snap = world.snapshot()
    rc, out, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 10 and "AGENTS.md has uncommitted changes" in err and out == ""
    assert world.snapshot() == snap   # nothing written for the clean repo either
    git(r2, "checkout", "--", "AGENTS.md")
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 0, err
    assert all("<!-- lesson: " in (r / "AGENTS.md").read_text() for r in (r1, r2))
    assert world.lesson_page().get("promoted_to") == f"{r1}/AGENTS.md; {r2}/AGENTS.md"


def test_refusal_order(world):
    repo = make_repo(world.repos, "every-fault", visibility="public", pages=("Project - Nobody",))
    world.add_project("Project - Alpha", repo)
    world.add_lesson(promote_to="repo-agents")
    real_agents = world.root / "real-agents.md"
    real_agents.write_text("x\n")
    (repo / "AGENTS.md").unlink()
    (repo / "AGENTS.md").symlink_to(real_agents)
    git(repo, "checkout", "-q", "-b", "side")
    seen = [world.refusal()]
    (repo / "PROJECT.md").write_text("---\nname: every-fault\nvisibility: private\nvault_pages:\n  - \"[[Project - Nobody]]\"\n---\n")
    seen.append(world.refusal())
    (repo / "AGENTS.md").unlink()
    (repo / "AGENTS.md").write_text("# Agents\n")
    seen.append(world.refusal())
    (repo / "PROJECT.md").write_text("---\nname: every-fault\nvisibility: private\nvault_pages:\n  - \"[[Project - Alpha]]\"\n---\n")
    seen.append(world.refusal())
    git(repo, "checkout", "-q", "main")   # side has no commit of its own: the working changes come along
    seen.append(world.refusal())
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "contract and agents")
    seen.append(world.refusal())
    assert seen == [f"public repo or visibility unknown: {repo}", f"{repo / 'AGENTS.md'} is a symlink", f"{repo} does not name the page",
                    f"{repo} is on branch side", "AGENTS.md has uncommitted changes", None]


def test_public_repo_in_config_is_refused_with_code_10(tmp_path, capsys):
    w = World(tmp_path, public=(str(tmp_path.resolve() / "repos" / "alpha-repo"),))
    w.add_lesson(promote_to="repo-agents")
    assert pc.is_public_repo(w.cfg, w.priv)
    snap = w.snapshot()
    rc, out, err = w.run("Measure from entry", "--apply", "--json", capsys=capsys)
    assert rc == 10 and f"not applied: public repo or visibility unknown: {w.priv}" in err
    report = json.loads(out)
    assert report["result"] == "not applied" and report["reason"] == f"public repo or visibility unknown: {w.priv}"
    assert w.snapshot() == snap and w.lesson_page().get("status") == "approved"


def test_missing_visibility_is_refused(world):
    (world.priv / "PROJECT.md").write_text("---\nname: alpha-repo\nvault_pages:\n  - \"[[Project - Alpha]]\"\n---\n")
    world.add_lesson(promote_to="repo-agents")
    assert world.refusal() == f"public repo or visibility unknown: {world.priv}"


# =================================================================== managed section, modes (2)
def test_dirty_only_inside_the_managed_heading_does_not_block(world, capsys):
    world.add_lesson(promote_to="repo-agents")
    world.add_lesson("Second lesson", rule="Name the branch in the report.", promote_to="repo-agents")
    assert world.run("Measure from entry", "--apply", capsys=capsys)[0] == 0
    rc, _, err = world.run("Second lesson", "--apply", capsys=capsys)
    assert rc == 0, err
    text = (world.priv / "AGENTS.md").read_text()
    assert text.index("Measure how long") < text.index("Name the branch") and text.count("## Lessons from the portfolio") == 1
    world.add_lesson("Third lesson", rule="A third rule.", promote_to="repo-agents")
    (world.priv / "AGENTS.md").write_text(text.replace("Repo words.", "Changed words."))
    assert world.refusal("Third lesson") == "AGENTS.md has uncommitted changes"


def test_modes_do_not_follow_the_umask(world, capsys, monkeypatch):
    monkeypatch.setattr(pc, "UMASK", 0o022)
    bare = make_repo(world.repos, "gamma-repo", pages=("Project - Gamma",), agents=None)
    world.add_project("Project - Gamma", bare)
    world.add_lesson("Gamma lesson", promote_to="repo-agents", project="Project - Gamma")
    world.add_lesson(promote_to="memory")
    os.chmod(world.vault / "Notes/Projects/Lessons/Measure from entry.md", 0o600)
    old = os.umask(0o077)
    try:
        assert world.run("Gamma lesson", "--apply", capsys=capsys)[0] == 0
        assert world.run("Measure from entry", "--apply", capsys=capsys)[0] == 0
    finally:
        os.umask(old)
    for p in (bare / "AGENTS.md", world.memory / "lesson-measure-from-entry.md", world.memory / "MEMORY.md"):
        assert p.stat().st_mode & 0o777 == 0o644, p
    assert (world.vault / "Notes/Projects/Lessons/Measure from entry.md").stat().st_mode & 0o777 == 0o600   # an existing file keeps its mode


# =================================================================== daily line, memory file and index (3)
def test_daily_line_names_the_target_and_the_tag(tmp_path, capsys):
    w = World(tmp_path, mirror=True)
    w.add_lesson(promote_to="repo-agents")
    rc, _, err = w.run("Measure from entry", "--apply", "--by", "user via weekly", capsys=capsys)
    assert rc == 0, err
    lines = [ln for ln in w.daily().splitlines() if ln.startswith("- project-portfolio |")]
    assert len(lines) == 1
    assert lines[0].startswith(f"- project-portfolio | [[Measure from entry]] | lesson promoted → repo-agents: {w.priv}/AGENTS.md | "
                               "apply 71015efb | user via weekly | tag pre-promote-lesson-")
    assert w.daily().index("- a line") < w.daily().index("- project-portfolio") < w.daily().index("## Tomorrow")


def test_memory_frontmatter_and_body(world, capsys):
    long_rule = ("Every lesson that lands in memory carries its key in the frontmatter so a replayed write by another path "
                 "is answered already so and never written twice.")
    world.add_lesson(rule=long_rule, promote_to="memory", moment="a replayed decision wrote the same memory twice")
    assert world.run("Measure from entry", "--apply", capsys=capsys)[0] == 0
    mem = world.memory / "lesson-measure-from-entry.md"
    key = key_of("Measure from entry", str(mem))
    desc = long_rule[:117].rsplit(" ", 1)[0] + "…"
    assert len(desc) <= 118 and desc.endswith("answered…")
    assert mem.read_text() == (f"---\nname: lesson-measure-from-entry\ndescription: \"{desc}\"\nmetadata:\n  node_type: memory\n  type: feedback\n"
                               f"  lesson_key: {key}\n---\n\n{long_rule}\n\n**Why:** a replayed decision wrote the same memory twice\n\n"
                               f"**How to apply:** {long_rule}\n")
    world.add_lesson("No moment", rule="Short rule.", promote_to="memory")
    assert world.run("No moment", "--apply", capsys=capsys)[0] == 0
    assert "**Why:**" not in (world.memory / "lesson-no-moment.md").read_text()


def test_memory_index_appended_and_undo_copy_written(world, capsys):
    (world.memory / "MEMORY.md").write_text("# Memory Index\n\n- [Old](old.md) — an old one")
    world.add_lesson(promote_to="memory")
    rc, out, err = world.run("Measure from entry", "--apply", "--json", capsys=capsys)
    assert rc == 0, err
    key = key_of("Measure from entry", str(world.memory / "lesson-measure-from-entry.md"))
    assert (world.memory / "MEMORY.md").read_text() == ("# Memory Index\n\n- [Old](old.md) — an old one\n"
                                                        f"- [Measure from entry](lesson-measure-from-entry.md) — {RULE[:60]}\n")
    assert (world.undo / key / "MEMORY.md").read_text() == "# Memory Index\n\n- [Old](old.md) — an old one"
    report = json.loads(out)
    assert report["result"] == "applied" and report["undo"] == {str(world.memory / "lesson-measure-from-entry.md"): str(world.undo / key)}
    assert report["targets"] == [str(world.memory / "lesson-measure-from-entry.md")]


# =================================================================== key values (2)
def test_rule8_of_the_live_rule():
    assert pl.rule8(RULE) == "71015efb"


def test_promotion_key_values(tmp_path):
    vault = tmp_path.resolve() / "vault"
    vault.mkdir()
    assert pl.promotion_key("Measure from entry", vault / "Notes/Projects/Project - Alpha.md", vault) == \
        hashlib.sha256(b"Measure from entry\0Notes/Projects/Project - Alpha.md").hexdigest()[:16]
    moved = tmp_path.resolve() / "moved"
    moved.mkdir()
    assert pl.promotion_key("L", vault / "AGENTS.md", vault) == pl.promotion_key("L", moved / "AGENTS.md", moved)   # moving the vault keeps it
    outside = tmp_path.resolve() / "repo" / "AGENTS.md"
    assert pl.promotion_key("L", outside, vault) == hashlib.sha256(f"L\0{outside}".encode()).hexdigest()[:16]


# =================================================================== the tag sees only vault files, the CLI (4)
@pytest.mark.parametrize("target", ["repo-agents", "memory"])
def test_mirror_tag_receives_only_vault_paths(tmp_path, capsys, monkeypatch, target):
    w = World(tmp_path, mirror=True)
    w.add_lesson(promote_to=target)
    seen: list[list[Path]] = []
    real = pt.tag_mirror

    def spy(cfg, command, touched):
        seen.append(list(touched))
        return real(cfg, command, touched)

    monkeypatch.setattr(pt, "tag_mirror", spy)
    rc, _, err = w.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 0, err
    assert len(seen) == 1 and {p.name for p in seen[0]} == {"Measure from entry.md", f"{TODAY}.md"}
    assert all(p.resolve().is_relative_to(w.vault) for p in seen[0])


def test_dry_run_prints_the_diff_and_writes_nothing(world, capsys):
    world.add_lesson(promote_to="vault-agents")
    snap = world.snapshot()
    rc, out, err = world.run("Measure from entry", capsys=capsys)
    assert rc == 0 and "dry-run" in err
    assert "+### Lessons from the portfolio" in out and "+status: promoted" in out and "lesson promoted → vault-agents: AGENTS.md" in out
    assert world.snapshot() == snap


def test_target_flag_bad_lessons_and_unapproved_lessons(world, capsys):
    world.add_lesson()
    assert world.run("Measure from entry", "--target", "memory", capsys=capsys)[0] == 2
    assert world.run("Measure from entry", "--target", "project", capsys=capsys)[0] == 0
    assert world.run("No such lesson", capsys=capsys)[0] == 2
    world.add_lesson("Inbox lesson", status="inbox")
    rc, _, err = world.run("Inbox lesson", "--apply", capsys=capsys)
    assert rc == 10 and "not applied: lesson is inbox" in err
    world.add_lesson("No target", promote_to="")
    assert world.run("No target", capsys=capsys)[0] == 2


def test_json_shape_of_a_diff(world, capsys):
    world.add_lesson()
    rc, out, _ = world.run("Measure from entry", "--json", capsys=capsys)
    report = json.loads(out)
    assert rc == 0 and report["result"] == "diff" and report["rule8"] == "71015efb" and report["apply"] is False
    assert report["targets"] == [str(world.vault / "Notes/Projects/Project - Alpha.md")]
    [t] = report["diffs"]
    assert set(t) == {"kind", "path", "heading", "line", "key", "create_file", "create_heading", "refusal"} and t["kind"] == "project"


# =================================================================== refusal codes, dedupe, escaping, render-safe diffs
def test_m1_unapproved_lesson_is_not_applied_with_its_status(world):
    world.add_lesson(status="proposed")
    with pytest.raises(pc.PortfolioError) as e:
        pl.plan_promotion(world.cfg, world.info(), world.diffs(), TODAY, "user")
    assert e.value.code == 10 and str(e.value) == "lesson is proposed"


def test_m1_non_utf8_target_is_a_refusal(world, capsys):
    world.add_lesson(promote_to="vault-agents")
    (world.vault / "AGENTS.md").write_bytes(b"# Agents\n\xff\xfe broken\n")
    [d] = world.diffs()
    assert d.refusal is not None and "cannot be read as UTF-8 text" in d.refusal
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 10 and "not applied:" in err


def test_m2_one_repo_listed_twice_is_one_target(world, capsys):
    link = world.root / "alpha-link"
    link.symlink_to(world.priv)
    world.add_project("Project - Alpha", world.priv, Path(str(world.priv) + "/"), link)
    world.add_lesson(promote_to="repo-agents")
    assert [d.path for d in world.diffs()] == [world.priv / "AGENTS.md"]
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 0, err
    assert (world.priv / "AGENTS.md").read_text().count("<!-- lesson: ") == 1


@pytest.mark.parametrize("bad", ["ring\x07bell", "left\u202eright", "zero\u200bwidth", "line\u2028sep"])
def test_m3_rule_with_control_or_bidi_characters_is_refused(world, bad):
    world.add_lesson(rule=bad)
    [d] = world.diffs()
    assert d.refusal is not None and d.refusal.startswith("rule contains a control or invisible character")


@pytest.mark.parametrize("rule,lead,vault_lead", [
    ("# Heading rule", "&#35; Heading rule", "&#35; Heading rule"), ("```python", "&#96;``python", "&#96;``python"),
    ("> quoted", "&gt; quoted", "&gt; quoted"), ("1. numbered", "1&#46; numbered", "1&#46; numbered"), ("---", "&#45;--", "&#45;--"),
    ("[ ] not a task", "[ ] not a task", "&#91; ] not a task"), ("[x] not ticked", "[x] not ticked", "&#91;x] not ticked"),
    ("#claude-code goes here and #ai too", "#claude-code goes here and #ai too", "&#35;claude-code goes here and &#35;ai too"),
])
def test_m3_leading_block_marker_is_escaped_in_every_target(world, rule, lead, vault_lead):
    key = "0" * 16
    assert pl.bullet(rule, key) == f"- {lead} <!-- lesson: {key} -->"                  # repo AGENTS.md: verbatim apart from block markers
    assert pl.bullet(rule, key, vault=True) == f"- {vault_lead} <!-- lesson: {key} -->"   # project page, vault AGENTS.md
    for target in ("project", "vault-agents"):
        world.add_lesson(rule=rule, promote_to=target)
        assert world.diffs()[0].line.startswith(f"- {vault_lead} <!-- lesson: ")
    world.add_lesson(rule=rule, promote_to="repo-agents")
    assert world.diffs()[0].line.startswith(f"- {lead} <!-- lesson: ")
    world.add_lesson(rule=rule, promote_to="memory")
    [d] = world.diffs()
    body = d.line.split("\n")
    i = body.index("---", 1)
    assert body[i + 2] == lead and body[-2] == f"**How to apply:** {lead}"   # one line; the lines after it stay outside any block
    assert all(not ln.startswith(("```", "# ", ">")) for ln in body[i + 1:])


def test_m3_fence_rule_cannot_swallow_the_memory_file(world, capsys):
    world.add_lesson(rule="```\nstill the rule", promote_to="memory", moment="a moment")
    assert world.run("Measure from entry", "--apply", capsys=capsys)[0] == 0
    text = (world.memory / "lesson-measure-from-entry.md").read_text()
    assert "\n&#96;`` still the rule\n\n**Why:** a moment\n\n**How to apply:** &#96;`` still the rule\n" in text


def test_m4_the_render_path_runs_no_git(world, monkeypatch):
    for name in ("delta-one", "delta-two"):
        make_repo(world.repos, name, pages=("Project - Delta",))
    world.add_project("Project - Delta", world.repos / "delta-one", world.repos / "delta-two")
    world.add_lesson(promote_to="repo-agents", project="Project - Delta")

    def no_git(*a, **k):
        raise AssertionError(f"git ran at render: {a}")

    monkeypatch.setattr(pl.subprocess, "run", no_git)
    monkeypatch.setattr(pl, "_contract", no_git)
    diffs = world.diffs()
    assert len(diffs) == 2 and all(d.refusal is None for d in diffs)


def test_m4_live_checks_run_again_under_the_lock(tmp_path, capsys, monkeypatch):
    w = World(tmp_path, mirror=True)
    w.add_lesson(promote_to="repo-agents")
    real_plan = pl.plan_promotion

    def plan_then_go_public(*a, **k):
        out = real_plan(*a, **k)
        (w.priv / "PROJECT.md").write_text("---\nname: alpha-repo\nvisibility: public\nvault_pages:\n  - \"[[Project - Alpha]]\"\n---\n")
        return out

    monkeypatch.setattr(pl, "plan_promotion", plan_then_go_public)
    snap = w.snapshot()
    rc, _, err = w.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 10 and f"public repo or visibility unknown: {w.priv}" in err
    after = w.snapshot()
    after.pop(str(w.priv / "PROJECT.md"))
    snap.pop(str(w.priv / "PROJECT.md"))
    assert after == snap
    tags = subprocess.run(["git", "--git-dir", w.git_dir, "tag"], capture_output=True, text=True, env=GIT_ENV, check=True).stdout
    assert tags == ""   # refused before git was touched


def test_m5_targets_changed_since_the_diff(world):
    world.add_lesson(promote_to="repo-agents")
    diffs = world.diffs()
    second = make_repo(world.repos, "alpha-second")
    world.add_project("Project - Alpha", world.priv, second)
    with pytest.raises(pc.PortfolioError) as e:
        pl.plan_promotion(world.cfg, world.info(), diffs, TODAY, "user")
    assert (e.value.code, str(e.value)) == (10, "targets changed since the diff")


def test_m5_detached_head(world):
    world.add_lesson(promote_to="repo-agents")
    git(world.priv, "checkout", "-q", "--detach")
    assert world.refusal() == f"{world.priv} is on a detached HEAD"


def test_m5_default_branch_origin_head_then_main_then_master(world):
    world.add_lesson(promote_to="repo-agents")
    git(world.priv, "update-ref", "refs/remotes/origin/trunk", "HEAD")
    git(world.priv, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    assert world.refusal() == f"{world.priv} is on branch main"   # origin/HEAD names trunk
    git(world.priv, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
    assert world.refusal() is None   # main exists and is checked out
    old = make_repo(world.repos, "old-repo")
    git(old, "branch", "-q", "-m", "master")
    world.add_project("Project - Alpha", old)
    assert world.refusal() is None   # no main: master is the default
    git(old, "branch", "-q", "-m", "dev")
    assert world.refusal() == f"{old} has no default branch (no origin/HEAD, main or master)"


def test_m5_repo_that_is_not_its_own_work_tree(world):
    sub = world.priv / "sub"
    sub.mkdir()
    (sub / "PROJECT.md").write_text("---\nname: sub\nvisibility: private\nvault_pages:\n  - \"[[Project - Alpha]]\"\n---\n")
    world.add_project("Project - Alpha", sub)
    world.add_lesson(promote_to="repo-agents")
    assert world.refusal() == f"{sub} is not its own git work tree"


def test_m5_vault_max_full(tmp_path):
    w = World(tmp_path, extra="vault_max = 1")
    (w.vault / "AGENTS.md").write_text(VAULT_AGENTS.replace("## Later Section", "### Lessons from the portfolio\n\n- an old one\n\n## Later Section"))
    w.add_lesson(promote_to="vault-agents")
    assert [d.refusal for d in w.diffs()] == ["vault AGENTS.md already holds 1 lessons (lessons.vault_max 1)"]


def test_m5_missing_vault_before_heading_goes_at_the_end(world, capsys):
    (world.vault / "AGENTS.md").write_text("# Agents\n\nWords.\n")
    world.add_lesson(promote_to="vault-agents")
    assert world.run("Measure from entry", "--apply", capsys=capsys)[0] == 0
    key = key_of("Measure from entry", "AGENTS.md")
    assert (world.vault / "AGENTS.md").read_text() == f"# Agents\n\nWords.\n\n### Lessons from the portfolio\n\n- {RULE} <!-- lesson: {key} -->\n"


def test_m5_no_vault_agents(world, capsys):
    (world.vault / "AGENTS.md").unlink()
    world.add_lesson(promote_to="vault-agents")
    assert [d.refusal for d in world.diffs()] == ["no AGENTS.md at the vault root"]
    assert world.run("Measure from entry", "--apply", capsys=capsys)[0] == 10
    assert not (world.vault / "AGENTS.md").exists()


def test_m5_bare_name_and_relative_repo_entries(world):
    world.add_lesson(promote_to="repo-agents")
    (world.vault / "Notes/Projects/Project - Alpha.md").write_text(page("Project - Alpha", ("some-public-repo",)))
    assert world.refusal() == "public repo or visibility unknown: some-public-repo"
    (world.vault / "Notes/Projects/Project - Alpha.md").write_text(page("Project - Alpha", ("rel/repo",)))
    assert world.refusal() == "relative repo path: rel/repo"


def test_m5_refusal_order_across_two_repos(world):
    pub = make_repo(world.repos, "z-public", visibility="public")
    world.add_project("Project - Alpha", world.priv, pub)
    world.add_lesson(promote_to="repo-agents")
    (world.priv / "AGENTS.md").write_text("dirty\n")
    assert world.refusal() == f"public repo or visibility unknown: {pub}"   # step 1 on the second repo before step 5 on the first


def test_m5_rollback_restores_the_first_repo(world, capsys, monkeypatch):
    r1 = make_repo(world.repos, "delta-one", pages=("Project - Delta",))
    r2 = make_repo(world.repos, "delta-two", pages=("Project - Delta",))
    world.add_project("Project - Delta", r1, r2)
    world.add_lesson(promote_to="repo-agents", project="Project - Delta")
    snap = world.snapshot()
    real_replace = os.replace

    def failing(src, dst, *a, **k):
        if Path(dst) == r2 / "AGENTS.md":
            raise OSError(28, "No space left on device")
        return real_replace(src, dst, *a, **k)

    monkeypatch.setattr(os, "replace", failing)
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 4 and "originals were restored" in err
    assert world.snapshot() == snap and "<!-- lesson:" not in (r1 / "AGENTS.md").read_text()


def test_low_heal_still_checks_visibility_and_contract(world):
    world.add_lesson(promote_to="repo-agents")
    [d] = world.diffs()
    a = world.priv / "AGENTS.md"
    a.write_text(pl.append_under(a.read_text(), d.heading, d.line))
    git(world.priv, "checkout", "-q", "-b", "side")   # git state is not checked for a heal
    assert world.refusal() is None
    (world.priv / "PROJECT.md").write_text("---\nname: alpha-repo\nvisibility: private\nvault_pages:\n  - \"[[Project - Other]]\"\n---\n")
    assert world.refusal() == f"{world.priv} does not name the page"
    (world.priv / "PROJECT.md").write_text("---\nname: alpha-repo\nvault_pages:\n  - \"[[Project - Alpha]]\"\n---\n")
    assert world.refusal() == f"public repo or visibility unknown: {world.priv}"


def test_low_json_error_object_on_every_error_path(world, capsys):
    world.add_lesson()
    for args, code in ((("--target", "memory"), 2), (("--by", "nobody", "--apply"), 2)):
        rc, out, _ = world.run("Measure from entry", *args, "--json", capsys=capsys)
        report = json.loads(out)
        assert rc == code and report["code"] == code and report["result"] == "error" and report["reason"]
    rc, out, _ = world.run("No such lesson", "--json", capsys=capsys)
    assert rc == 2 and json.loads(out)["lesson"] == "No such lesson"


def test_low_undo_named_only_when_a_copy_was_written(world, capsys):
    world.add_lesson(promote_to="memory")
    rc, out, _ = world.run("Measure from entry", "--apply", "--json", capsys=capsys)
    report = json.loads(out)
    assert rc == 0 and "undo" not in report and not world.undo.exists()   # no MEMORY.md before: nothing to copy


def test_low_memory_heal_restores_the_index_line(world, capsys):
    world.add_lesson(promote_to="memory")
    assert world.run("Measure from entry", "--apply", capsys=capsys)[0] == 0
    index = world.memory / "MEMORY.md"
    line = index.read_text()
    index.write_text("# Memory Index\n")
    world.add_lesson(promote_to="memory")   # approved again, as after a crash between the write and the status set
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 3, err
    assert index.read_text() == "# Memory Index\n" + line


def test_nit_bullet_goes_after_the_last_item_continuation(world):
    text = "## Lessons\n\n- first\n  continued\n\nprose\n"
    assert pl.append_under(text, "## Lessons", "- second") == "## Lessons\n\n- first\n  continued\n- second\n\nprose\n"


def test_nit_gitignored_agents_is_refused(world):
    bare = make_repo(world.repos, "gamma-repo", pages=("Project - Gamma",), agents=None)
    (bare / ".gitignore").write_text("AGENTS.md\n")
    git(bare, "add", ".gitignore")
    git(bare, "commit", "-q", "-m", "ignore")
    world.add_project("Project - Gamma", bare)
    world.add_lesson("Gamma lesson", promote_to="repo-agents", project="Project - Gamma")
    assert world.refusal("Gamma lesson") == f"AGENTS.md is ignored by git in {bare}"


def test_iter2_heal_never_overwrites_the_undo_copy(world, capsys):
    original = "# Memory Index\n\n- [Old](old.md) — an old one\n"
    (world.memory / "MEMORY.md").write_text(original)
    world.add_lesson(promote_to="memory")
    assert world.run("Measure from entry", "--apply", capsys=capsys)[0] == 0
    key = key_of("Measure from entry", str(world.memory / "lesson-measure-from-entry.md"))
    copy = world.undo / key / "MEMORY.md"
    assert copy.read_text() == original
    (world.memory / "MEMORY.md").write_text("# Memory Index\n\n- [Edited](edited.md) — the user changed it\n")   # the index line is gone
    world.add_lesson(promote_to="memory")   # approved again: the heal path
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 3, err
    assert "](lesson-measure-from-entry.md)" in (world.memory / "MEMORY.md").read_text()   # the heal put the line back
    assert copy.read_text() == original   # and left the first undo copy alone


def test_iter2_global_excludes_file_is_honoured(world, monkeypatch):
    home = world.root / "home"
    home.mkdir()
    (home / "global-ignore").write_text("AGENTS.md\n")
    (home / ".gitconfig").write_text(f"[core]\n\texcludesFile = {home / 'global-ignore'}\n")
    for var in ("GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME", "GIT_CONFIG_NOSYSTEM"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(home))
    bare = make_repo(world.repos, "gamma-repo", pages=("Project - Gamma",), agents=None)
    world.add_project("Project - Gamma", bare)
    world.add_lesson("Gamma lesson", promote_to="repo-agents", project="Project - Gamma")
    assert pl.global_excludes_file() == str(home / "global-ignore")
    assert world.refusal("Gamma lesson") == f"AGENTS.md is ignored by git in {bare}"
    (home / ".gitconfig").write_text("")
    assert pl.global_excludes_file() is None and world.refusal("Gamma lesson") is None


# =================================================================== shared working sets, undo dir, locked re-check, git edge cases
def plan_two(world, first: str, second: str, ws=None):
    ws = ws if ws is not None else pt.WorkingSet(world.cfg, TODAY)
    for name in (first, second):
        info = world.info(name)
        pl.plan_promotion(world.cfg, info, pl.promotion_diffs(world.cfg, info), TODAY, "user", ws)
    return ws


@pytest.mark.parametrize("target", ["project", "repo-agents", "memory"])
def test_b1_two_promotions_on_one_target_in_one_set_keep_both(world, target):
    world.add_lesson("Lesson one", rule="First rule.", promote_to=target)
    world.add_lesson("Lesson two", rule="Second rule.", promote_to=target)
    ws = plan_two(world, "Lesson one", "Lesson two")
    pc.write_changes(ws.plan().changes)
    if target == "memory":
        index = (world.memory / "MEMORY.md").read_text()
        assert "](lesson-lesson-one.md)" in index and "](lesson-lesson-two.md)" in index
    else:
        path = world.vault / "Notes/Projects/Project - Alpha.md" if target == "project" else world.priv / "AGENTS.md"
        text = path.read_text()
        assert "First rule." in text and "Second rule." in text and text.count("## Lessons") == 1
    assert world.lesson_page("Lesson one").get("status") == world.lesson_page("Lesson two").get("status") == "promoted"
    assert sum(ln.startswith("- project-portfolio | [[Lesson") for ln in world.daily().splitlines()) == 2


def test_b1_vault_max_counts_the_pending_text(tmp_path):
    w = World(tmp_path, extra="vault_max = 1")
    w.add_lesson("Lesson one", rule="First rule.", promote_to="vault-agents")
    w.add_lesson("Lesson two", rule="Second rule.", promote_to="vault-agents")
    ws = pt.WorkingSet(w.cfg, TODAY)
    one = w.info("Lesson one")
    pl.plan_promotion(w.cfg, one, pl.promotion_diffs(w.cfg, one), TODAY, "user", ws)
    before = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v) for k, v in vars(ws).items()}
    two = w.info("Lesson two")
    with pytest.raises(pc.PortfolioError) as e:
        pl.plan_promotion(w.cfg, two, pl.promotion_diffs(w.cfg, two), TODAY, "user", ws)
    assert e.value.code == 10 and "already holds 1 lessons" in str(e.value)
    assert ws.texts == before["texts"] and ws.daily_lines == before["daily_lines"]


def test_b1_a_transition_then_a_promotion_on_one_page(world):
    world.add_lesson()
    ws = pt.WorkingSet(world.cfg, TODAY)
    pt.transition(world.cfg, "set-milestone", "Project - Alpha", "ship the thing", "planned", "user", TODAY, ws)
    info = world.info()
    pl.plan_promotion(world.cfg, info, pl.promotion_diffs(world.cfg, info), TODAY, "user", ws)
    pc.write_changes(ws.plan().changes)
    page = pc.Page.read(world.vault / "Notes/Projects/Project - Alpha.md")
    assert page.get("milestone") == "ship the thing" and "## Lessons\n\n- " + RULE in page.text


def test_b1_failing_transition_leaves_the_set_unchanged(world):
    world.add_lesson("Lesson one", rule="First rule.")
    world.add_lesson("Lesson two", rule="Second rule.")
    ws = pt.WorkingSet(world.cfg, TODAY)
    one = world.info("Lesson one")
    pl.plan_promotion(world.cfg, one, pl.promotion_diffs(world.cfg, one), TODAY, "user", ws)
    texts, befores, lines, commands = dict(ws.texts), dict(ws.befores), list(ws.daily_lines), list(ws.commands)
    two = world.info("Lesson two")
    with pytest.raises(pc.PortfolioError) as e:
        pl.plan_promotion(world.cfg, two, pl.promotion_diffs(world.cfg, two), TODAY, "nobody", ws)   # validate_by refuses
    assert e.value.code == 2
    assert (ws.texts, ws.befores, ws.daily_lines, ws.commands) == (texts, befores, lines, commands)


@pytest.mark.parametrize("shape", ["dir-symlink", "file", "copy-symlink"])
def test_h2_unsafe_undo_location_is_refused(world, shape):
    (world.memory / "MEMORY.md").write_text("# Memory Index\n")
    world.add_lesson(promote_to="memory")
    [d] = world.diffs()
    undo = world.undo / d.key
    world.undo.mkdir()
    outside = world.root / "outside"
    outside.mkdir()
    if shape == "dir-symlink":
        undo.symlink_to(outside)
    elif shape == "file":
        undo.write_text("x")
    else:
        undo.mkdir()
        (undo / "MEMORY.md").symlink_to(outside / "MEMORY.md")
    [again] = world.diffs()
    expected = f"{undo / 'MEMORY.md'} is a symlink" if shape == "copy-symlink" else f"{undo} is a symlink or not a directory"
    assert again.refusal == expected
    assert not (outside / "MEMORY.md").exists()


def test_h2_record_names_no_undo_it_did_not_write(world, capsys):
    (world.memory / "MEMORY.md").write_text("# Memory Index\n")
    world.add_lesson(promote_to="memory")
    rc, out, _ = world.run("Measure from entry", "--apply", "--json", capsys=capsys)
    assert rc == 0 and "undo" in json.loads(out)
    world.add_lesson(promote_to="memory")   # heal: the copy exists and is not written again
    rc, out, _ = world.run("Measure from entry", "--apply", "--json", capsys=capsys)
    assert rc == 3 and "undo" not in json.loads(out)


def test_h3_repos_changed_before_the_lock(world, capsys, monkeypatch):
    world.add_lesson(promote_to="repo-agents")
    second = make_repo(world.repos, "alpha-second")
    real_plan = pl.plan_promotion

    def plan_then_edit(*a, **k):
        out = real_plan(*a, **k)
        world.add_project("Project - Alpha", world.priv, second)
        return out

    monkeypatch.setattr(pl, "plan_promotion", plan_then_edit)
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 10 and "targets changed since the diff" in err
    assert "<!-- lesson:" not in (world.priv / "AGENTS.md").read_text() and world.lesson_page().get("status") == "approved"


def test_h3_key_removed_from_a_healed_target_before_the_lock(world, capsys, monkeypatch):
    world.add_lesson(promote_to="vault-agents")
    [d] = world.diffs()
    a = world.vault / "AGENTS.md"
    original = a.read_text()
    a.write_text(pl.append_under(original, d.heading, d.line, "## Later Section"))
    real_plan = pl.plan_promotion

    def plan_then_strip(*a_, **k):
        out = real_plan(*a_, **k)
        a.write_text(original)
        return out

    monkeypatch.setattr(pl, "plan_promotion", plan_then_strip)
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 10 and "no longer carries the lesson's key" in err and world.lesson_page().get("status") == "approved"


def test_h4_staged_change_is_refused(world):
    world.add_lesson(promote_to="repo-agents")
    (world.priv / "AGENTS.md").write_text("# Repo agents\n\nRepo words.\n\n## Lessons from the portfolio\n\n- staged\n")
    git(world.priv, "add", "AGENTS.md")
    assert world.refusal() == "AGENTS.md has staged changes"


def test_h4_deleted_committed_agents_is_refused(world):
    world.add_lesson(promote_to="repo-agents")
    (world.priv / "AGENTS.md").unlink()
    assert world.refusal() == "AGENTS.md is deleted or unmerged"


def test_h4_agents_spelled_in_another_case_is_refused(world):
    bare = make_repo(world.repos, "gamma-repo", pages=("Project - Gamma",), agents=None)
    (bare / "agents.md").write_text("# lower case\n")
    git(bare, "add", "agents.md")
    git(bare, "commit", "-q", "-m", "lower")
    world.add_project("Project - Gamma", bare)
    world.add_lesson("Gamma lesson", promote_to="repo-agents", project="Project - Gamma")
    assert world.refusal("Gamma lesson") == f"{bare} has agents.md, not AGENTS.md"


def test_h4_non_utf8_committed_agents_is_refused(world):
    (world.priv / "AGENTS.md").write_bytes(b"# bad \xff bytes\n")
    git(world.priv, "commit", "-qam", "bytes")
    (world.priv / "AGENTS.md").write_text("# fine now\n")
    world.add_lesson(promote_to="repo-agents")
    assert world.refusal() == "HEAD:AGENTS.md is not UTF-8 text"


def test_h4_removing_a_committed_lesson_is_refused(world):
    (world.priv / "AGENTS.md").write_text("# Repo agents\n\n## Lessons from the portfolio\n\n- committed rule <!-- lesson: 0123456789abcdef -->\n")
    git(world.priv, "commit", "-qam", "a lesson")
    (world.priv / "AGENTS.md").write_text("# Repo agents\n\n## Lessons from the portfolio\n\n")
    world.add_lesson(promote_to="repo-agents")
    assert world.refusal() == "AGENTS.md has uncommitted changes (a committed lesson was removed)"


def test_m5_vault_escapes_comments_math_html_and_link_definitions():
    key = "0" * 16
    assert pl.bullet("50% of $5 and %% more $$", key, vault=True) == f"- 50&#37; of &#36;5 and &#37;&#37; more &#36;&#36; <!-- lesson: {key} -->"
    assert pl.bullet("50% of $5", key) == f"- 50% of $5 <!-- lesson: {key} -->"   # repo and memory keep them
    for vault in (False, True):
        assert pl.flatten_rule("<style>x</style>", vault) == "&lt;style>x</style>"
        assert pl.flatten_rule("[a]: /somewhere", vault) == "&#91;a]: /somewhere"
        assert pl.flatten_rule("[^1]: a footnote", vault) == "&#91;^1]: a footnote"
    assert pl.flatten_rule("see [[Page#Heading]] and #tag", vault=True) == "see [[Page#Heading]] and &#35;tag"   # no space before # in a link


def test_m5_memory_rule_starting_with_html_stays_one_line(world):
    world.add_lesson(rule="<pre>keep it short", promote_to="memory")
    [d] = world.diffs()
    assert "\n&lt;pre>keep it short\n\n**How to apply:** &lt;pre>keep it short\n" in d.line


@pytest.mark.parametrize("name", ["Bad\nname", "Tab\tname", "Bidi" + chr(0x202E) + "name"])
def test_m5_lesson_name_with_control_characters_is_refused(world, name):
    world.add_lesson(promote_to="memory")
    info = replace(world.info(), name=name)
    [d] = pl.promotion_diffs(world.cfg, info)
    assert d.refusal is not None and d.refusal.startswith("lesson name contains a control or invisible character")


@pytest.mark.parametrize("target", ["vault-agents", "memory", "repo-agents"])
def test_m6_a_directory_at_the_target_path_is_a_refusal(world, target, capsys):
    world.add_lesson(promote_to=target)
    path = {"vault-agents": world.vault / "AGENTS.md", "memory": world.memory / "lesson-measure-from-entry.md",
            "repo-agents": world.priv / "AGENTS.md"}[target]
    if path.exists():
        path.unlink()
    path.mkdir()
    [d] = world.diffs()
    assert d.refusal == f"{path} is not a regular file"
    assert world.run("Measure from entry", "--apply", capsys=capsys)[0] == 10


def test_m6_malformed_project_page_never_breaks_the_render(world):
    (world.vault / "Notes/Projects/Project - Alpha.md").write_text(page("Project - Alpha").replace("repos: []", "repos: [unclosed"))
    world.add_lesson(promote_to="repo-agents")
    [d] = world.diffs()
    assert d.refusal is not None and d.refusal.startswith("project [[Project - Alpha]] cannot be read")


def test_l7_origin_head_is_read_as_a_full_ref(world):
    world.add_lesson(promote_to="repo-agents")
    git(world.priv, "update-ref", "refs/remotes/origin/trunk", "HEAD")
    git(world.priv, "branch", "origin/trunk")   # a local branch that makes the short name ambiguous
    git(world.priv, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    assert world.refusal() == f"{world.priv} is on branch main"


def test_l7_repo_local_excludes_file_wins_over_the_global_one(world, monkeypatch):
    home = world.root / "home"
    home.mkdir()
    (home / "global-ignore").write_text("AGENTS.md\n")
    (home / ".gitconfig").write_text(f"[core]\n\texcludesFile = {home / 'global-ignore'}\n")
    for var in ("GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME", "GIT_CONFIG_NOSYSTEM"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(home))
    bare = make_repo(world.repos, "gamma-repo", pages=("Project - Gamma",), agents=None)
    (world.root / "local-ignore").write_text("other.txt\n")
    git(bare, "config", "--local", "core.excludesFile", str(world.root / "local-ignore"))
    world.add_project("Project - Gamma", bare)
    world.add_lesson("Gamma lesson", promote_to="repo-agents", project="Project - Gamma")
    assert world.refusal("Gamma lesson") is None


def test_extra_unborn_repo_takes_a_lesson(world, capsys):
    repo = world.repos / "unborn-repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "PROJECT.md").write_text("---\nname: unborn-repo\nvisibility: private\nvault_pages:\n  - \"[[Project - Alpha]]\"\n---\n")
    world.add_project("Project - Alpha", repo)
    world.add_lesson(promote_to="repo-agents")
    assert world.refusal() is None
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 0, err
    assert (repo / "AGENTS.md").read_text().startswith("## Lessons from the portfolio\n\n- ")


def test_extra_crlf_page_stays_crlf(world, capsys):
    p = world.vault / "Notes/Projects/Project - Alpha.md"
    p.write_bytes(p.read_text().replace("\n", "\r\n").encode())
    world.add_lesson()
    rc, _, err = world.run("Measure from entry", "--apply", capsys=capsys)
    assert rc == 0, err
    raw = p.read_bytes().decode()
    key = key_of("Measure from entry", "Notes/Projects/Project - Alpha.md")
    assert f"Words.\r\n\r\n## Lessons\r\n\r\n- {RULE} <!-- lesson: {key} -->\r\n\r\n## Status history\r\n" in raw
    assert "\n" not in raw.replace("\r\n", "")


def test_extra_promotion_diffs_with_a_note_index(world):
    world.add_lesson()
    index = pc.NoteIndex.build(world.cfg, ("Notes/Projects",))
    info = world.info()
    with_index = pl.promotion_diffs(world.cfg, info, index)
    assert with_index == pl.promotion_diffs(world.cfg, info) and with_index[0].path.name == "Project - Alpha.md"
    changes, word = pl.plan_promotion(world.cfg, info, with_index, TODAY, "user", index=index)
    assert word == "applied" and any(c.path.name == "Project - Alpha.md" for c in changes)

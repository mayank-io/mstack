# mstack: instructions for agents

mstack is a public marketplace of Claude Code plugins. Read this before adding or changing anything in it.

## 1. Design tenets

### 1.1 This repository is public: nothing private enters it

Everything committed here is readable by anyone. Nothing project-specific or personal goes in, in code, skills, tests, examples, comments or commit messages:

- script, command or tool names that belong to a private repository
- hostnames, internal URLs and machine names
- session names and agent names from a private setup
- client or customer identifiers
- a person's name or initials, including in tags, examples and fixtures
- a rule or tenet attributed to a named person
- the names of private projects, vaults and channels

Examples use neutral placeholders (`<your-command>`, `example.com`, `[ab]`, a queue, an export job). An example lifted from a real private document is private even when no name appears in it.

### 1.2 Project-specific behaviour is a contract here and an implementation elsewhere

A skill that drives a project-specific action (landing a branch, spawning workers, opening a document set) is split into two layers:

| Layer | Lives in | Holds |
|---|---|---|
| Contract | this repository, in the skill | which keys the skill reads, what each one means, what the skill does when a key is missing |
| Implementation | the private repository being worked in, or the owner's private plugin repository | the real scripts, values and wording |

The contract is read from a repo-local config file. The convention is `devtools/session-duties.toml` at the root of the repository the session works in:

```toml
[land]
command = "<command that lands a reviewed branch on main>"

[land_free]
command = "<command that lands a change needing no review>"

[swarm]
spawn = "<command that starts one worker>"
capacity = "<command that prints how many workers may run>"
```

Rules for a skill that uses it:

- The skill names every key it reads and documents it with placeholder values only.
- A missing file or key is reported in words and the skill stops or asks. It never falls back to a guessed command.
- The skill never contains a real value, and never names the script a private repository happens to use.
- New project-specific needs become new keys, not new skills that hard-code one project.

Per-user settings follow the same split: a plugin ships defaults, and the user's own values live in `~/.mstack/<plugin>/`, outside this repository.

### 1.3 The personal-data check must pass

`scripts/check_personal_data.py` runs in the pre-commit hook (`scripts/install-hooks.sh`), in `scripts/publish.sh` and in CI. A change that fails it does not ship.

- The private terms it looks for are in a file outside the repository (`~/.mstack/private-terms.txt` by default), because the list is itself private. When a new private name comes into use (a script, a host, a session, a project), add it to that file first.
- `scripts/personal-data-allow.txt` is for strings that match a rule and are not private. It is not a way past a finding.
- `scripts/publish.sh` also runs a model review of the staged diff for anything the term list cannot know. Fix what it finds; overriding it is the owner's decision alone.

### 1.4 Design documents live in a private repository

A plugin's design documents, implementation plans and working notes are kept in a private repository. `docs/` is gitignored here. The public repository carries the README, each skill's `SKILL.md`, and code with its tests.

## 2. Working in this repository

- Publish only with `scripts/publish.sh [patch|minor|major] "<message>"`. It runs the checks, bumps the marketplace version, commits and pushes.
- Tests: `python -m pytest plugins scripts`. Script code ships with tests and a `--help`.
- Skills only, no command wrappers. See the Conventions section of `README.md`.
- No tool attribution or trailers in commit messages.

---
name: complete-status
description: Use when the user says "status", "status?", "complete status", "complete-status", "full status", or asks where the project stands, and whenever a session that owns a project reports an event (a landing, a failure, a finished review, a new blocker). Produces the complete status report for the whole project the session owns - milestones, backlog, landing tables, decisions, blockers with time estimates, paused items, next project - re-read from source, never from memory.
---

# Complete Status

Produce the complete status of the **whole program this session owns**: every project, then detail. The reader has been away and reads only this message: they must be able to see what is done, what is moving, what is waiting on them and where to click, without asking a follow-up.

**Violating the letter of these rules is violating their spirit.** A status that covers only the last event, answers from memory, or says "unchanged" is not a status.

## When this runs

| Trigger | What to send |
|---|---|
| The user asks: "status", "status?", "complete status", "full status" | The full report, sections 1 to 9 below. |
| Any change the session reports (a landing, a red chain, a review result, a new blocker, a decision made) | The event reply: one-line headline of what changed, then sections 1 to 4 in full (and section 5 if the session lands or tracks landings), any row that waits on the user, then the `Next project:` line. Never the event alone. |

Scope is the whole program, never the event. A reply about one landing still shows every project and the whole backlog.

## Step 1: re-read before answering

Never answer from memory. Before writing a single row:

1. Read the **project list** the program keeps (the unified backlog's project or lanes section, or the dashboard). The projects table (§2) is derived from it, never typed from memory, so a project cannot drop out of the report. A project the session knows about that is not in that list is added to the list first, then reported.
2. Read the backlog or dashboard file the project keeps, from disk, now, and every lane document it indexes.
3. Read the **last result** of every in-flight item: the subagent's final output, the peer session's last message, the chain log, the review verdict. An item is in the state its last result says, not the state it was dispatched in.
4. For a session that lands or tracks landings: read the landing log, and get every SHA from `git rev-parse` / `git log` at this moment, not from an earlier message.
5. Get the local time zone (`date +%Z`) for every time in the report.
6. **Fix disagreements at the source first.** A backlog row whose prose and status disagree (prose says landed, status says in progress), or an exec summary older than its rows, is corrected in the backlog file before the answer goes out. The report then quotes the corrected file.

If a source cannot be read (file missing, peer not answering), the row says so in words. It is never filled in from memory.

## Step 2: write the report in this order

Status comes before decisions: the projects table leads, detail follows for what moved, and a D-numbered decision appears only after the results it depends on. Nothing appears in §3 to §9 whose project is not a row of §2.

### 1. Headline

One line. For a requested status: where the program stands. For an event reply: what changed.

### 2. Projects

The first table of every report, one row per project the program owns, including paused ones: `# | Project | Goal | Owner sessions | State | Where it stands | Waiting on the user`.

- **Goal** is what the project exists to achieve, in one plain sentence a reader outside the team understands ("research agents' corpus searches finish faster so readings end sooner"), never the mechanism.
- **Where it stands** is one sentence: the current milestone or item and its state.
- **Waiting on the user** lists the decision ids open for that project, or `—`.
- The row set, the names and the goals come from the project list (Step 1 item 1), a committed file; the report copies them and never rewrites a goal. A goal that reads wrong is fixed in that file first. Paused and frozen projects are rows here, not an afterthought.

### 3. Per-project detail

Only for projects that moved since the last report or that wait on the user; an unchanged project has its §2 row and no section. Each such project gets a bold heading of its §2 number and name (`**Project 2, Metal search daemon and reading performance**`), then:

- **Completed milestones:** one line each (`✅ M1, <what it delivered>`).
- **In-progress milestone(s):** a table, one row per task: `Item | Owner | State | Notes`.
- **Pending milestones:** one line each (`⏳ M4, <what it will deliver>, <what it waits on>`).

### 4. Backlog lanes

One row per lane in the backlog's lane index: `Lane | Open items | Top item | Moved since last report | State`. The full item lists stay in the lane documents; the report does not reprint them. Below the table, three short tables for the program's own queue: **Done** (`Item | State`), **In flight** (`Item | Owning session | Stage | State`, every row with its session and its stage: plan, plan review round N, implementing, code review, land ready, in chain), **Next** (`Item | State`, in pickup order).

### 5. Landings (only for a session that lands, or tracks what lands)

Always the **full** set, every time. Never a delta, never "unchanged", never "same as before". All five parts are tables, never prose. Times in the user's local zone, with the zone named in the column header.

- **5.1 Reached main, in time order.** ONE table of everything that reached main: each chain with `Start | End | Duration | Result (✅ or ❌) | Pushed SHAs`, red chains included with what failed in words, and chain-free or direct docs landings interspersed at the time they landed.
- **5.2 Chain in flight.** `Chain | Start | Running for | Current step`.
- **5.3 Queue.** In order: `# | Item | State`.
- **5.4 Not ready yet.** `Item | Why not`.
- **5.5 Mains.** `Repo | main SHA`, one row per repo.

A part with nothing in it keeps its header and a single row saying `none`.

### 6. Decisions waiting on the user

One table, grouped by project, placed after the results the decisions depend on. `Decision | State | Open this`. The Decision cell is the id, what is being decided, and the options in a clause each ("D83, how to run the 11 exit readings: (1) serially tonight, (2) three in parallel tomorrow"), never "D83". A decision the user has already said they do not follow is restated from its goal, not its mechanism.

### 7. Blockers

`Blocker | State | Time remaining (est.) | Hinges on`, then a **Total** row. Every figure is an estimate and is labelled as one. Say what each hinges on, and build it from observed pace, not hope: the number of plan review rounds still to run, about 35 minutes per landing chain, about 10 minutes per regeneration, unless this project has measured a different pace, in which case use that and say so.

### 8. Paused on the user's word

Every item the user has paused that is not in the current stream, each with `⏸`, listed every time so nothing drops out of view.

### 9. Next project

The last line of every report and every event reply, exactly one line: `Next project: <what the session picks up next>`.

## Row rules (every table)

1. **The State cell starts with exactly one glyph, then words.**

   | Glyph | Meaning |
   |---|---|
   | ✅ | landed / done |
   | 🔄 | in progress |
   | ⏳ | queued, or waiting on another item |
   | ⛔ | waiting on the user |
   | ⏸ | paused |
   | ❌ | failed / red |

2. **Never the word "green".** Say what happened: "landed", "passed", "tests pass", "clean".
3. **Full task names, never bare ids.** The Item cell says what the task does in plain words, with the id in brackets after: "Regenerate the exit readings with the new scorer (B41)". The same for decisions, milestones, chains and issues.
4. **Every row that waits on the user (⛔) names what to open, in the row.** The file to review as a full absolute path, and the same for any URL, doc or page the user must open. "See the plan" is not a path.
5. **Times carry a zone.** Local zone of the user, named.

## Before sending: check

- Every source was read in this turn; no row comes from memory.
- The projects table is first, has every project in the project list, and every row has a Goal.
- Every milestone of each moved project appears: completed, in progress, pending.
- The lane table covers every indexed lane; the queue has all three parts; every in-flight row has an owning session and a stage.
- Nothing in §3 to §9 belongs to a project missing from §2.
- Every State cell starts with one of the six glyphs. The word "green" appears nowhere.
- No bare id anywhere, in a table or in prose.
- Every ⛔ row carries a full path or URL, and every decision states its options.
- Landing parts (if this session lands or tracks landings) are complete tables, with SHAs read just now.
- Every blocker has an estimate labelled as an estimate, what it hinges on, and there is a total.
- Paused-on-the-user's-word items are listed.
- The last line is `Next project: …`.

## Red flags: stop, this is not a complete status

- "Only one thing changed, I'll report that" → the event reply still carries the whole projects table.
- "The projects are obvious" → the table of every project, with its goal, comes first; the 2026-11-26 report that led with the day's streams and had no project list was sent back.
- "The landing table is unchanged since last time" → print it in full anyway.
- "I remember where that agent got to" → read its last result.
- "The backlog row is stale but I know the truth" → fix the row, then report.
- "The user knows what D83 is" → write what it decides and its options, from the goal.
- "The file is in the usual place" → write the full path in the row.
- "It should take about an hour" → label it an estimate and say what it hinges on.

## Worked example

`example.md` in this skill's directory shows a full report and an event reply for the same project. Match its shape, not its content.

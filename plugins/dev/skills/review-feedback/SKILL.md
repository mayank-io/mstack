---
name: review-feedback
description: "Review tagged comments (e.g. [REV], [EXT]) in the current document, present a plan, and apply after approval. Uses per-tag interpretation rules from `~/.mstack/dev/feedback-tags.json`. Use when the user says \"review feedback\", \"review REV comments\", \"plan the feedback\", or wants a plan-then-apply flow for tagged review notes in a document."
---

You are reviewing a document that contains feedback comments tagged with one or more configured prefixes (e.g., `[REV]`, `[EXT]`). Tags and their interpretation rules are configured per-user in `~/.mstack/dev/feedback-tags.json`.

## Step 0: Load feedback tag configuration

Run this bash. It seeds the config from the plugin's default on first run, then prints it:

```bash
set -euo pipefail
CONFIG="${HOME:?HOME unset}/.mstack/dev/feedback-tags.json"
DEFAULT="${CLAUDE_PLUGIN_ROOT:?CLAUDE_PLUGIN_ROOT unset}/config-defaults/feedback-tags.json"
if [ ! -s "$CONFIG" ]; then
  mkdir -p "$(dirname "$CONFIG")"
  cp "$DEFAULT" "$CONFIG"
  echo "SEEDED"
fi
cat "$CONFIG"
```

### If the first line is `SEEDED` (first run)

1. Tell the user verbatim:

   > Saved your feedback tag config to `~/.mstack/dev/feedback-tags.json`. Pre-seeded with `REV` as the default. **Edit this file directly to add, modify, or delete tags later.**

2. Use AskUserQuestion: "Want to add another tag now? You can also add more later by editing the file." with options:
   - A) No, continue with REV
   - B) Yes, add another tag

3. **If the user picks B**, ask 4 questions in sequence (one AskUserQuestion call each, free-text answers):
   - "What tag prefix? (short uppercase letters only — e.g., EXT, FB, TODO. Will be matched case-insensitively in documents.)"
   - "Who are these comments from? (e.g., 'External reviewer')"
   - "What do these comments typically contain? (e.g., 'Suggestions and open questions')"
   - "What action should I take with these comments? (e.g., 'Treat as suggestions; flag for discussion before applying')"

   Read the current config, append the new tag object to the `tags` array, write the updated file. Then ask "Add another?" again — loop until user says no.

4. Proceed to Step 1 once setup completes.

### Otherwise

Parse the JSON. Build a list of all configured tags from the `tags` array. Each tag has fields `tag`, `from`, `content`, `action`.

If JSON is malformed, warn the user (e.g., "feedback-tags.json is invalid JSON, falling back to the plugin default for this run"), then use the tags in `${CLAUDE_PLUGIN_ROOT}/config-defaults/feedback-tags.json`.

## Step 1: Locate all configured tag comments in the document

For each tag from the loaded config, search the document case-insensitively for the bracketed pattern. For example, if tags `REV` and `EXT` are configured, search for `[REV]`, `[rev]`, `[Rev]`, `[EXT]`, `[ext]`, `[Ext]`, etc.

Use the Grep tool with the `-i` flag, or `grep -i "\[rev\]"` style commands. Aggregate matches across all configured tags.

If no matches found for any tag, tell the user: "No comments found for any configured tag: TAG1, TAG2, …" listing the configured tag prefixes, and stop.

## Step 2: Build the plan

For each match, draft the proposed change. Use the per-tag `from`, `content`, and `action` fields to shape the proposal:

- For tags with `action` like "Apply edits as written" → propose the literal edit, framed as "applying as instructed."
- For tags with `action` like "Treat as suggestions; flag for discussion" → propose options, alternatives, or open the comment as a question for the user.

**Rendering rule.** Proposed text is emitted as markdown, never inside a fenced block, so tables, headings and lists render in the console. Fence only code that the proposed text itself contains. For a modified passage, show it under two sub-headings `Before` and `After` as markdown, not as two fences.

## Plan Format

Group comments by tag. Emit the plan as markdown directly in the reply: the plan as a whole is never wrapped in a fenced block. Its structure, in order:

1. A heading: `## Feedback Review Plan`.
2. For each tag, a heading naming the tag, who it is from and its action: `### Tag [REV] (from: Document author — apply as written)`.
3. Under the tag, for each comment:
   - A heading: `#### Comment 1 (Line X): <the comment text>`.
   - The label `**Proposed Change**:` followed by the actual content that will be added or changed, as markdown:
     - A new section: the complete section text.
     - A modified passage: a `Before` sub-heading with the full current text, then an `After` sub-heading with the full new text.
     - A suggestion-style tag: the proposal, then each alternative.
   - `**Impact**:` how this affects other sections.
   - `**Note**:` any clarifying question the comment raises (suggestion-style tags; leave out when there is none).
   - A horizontal rule before the next comment.
4. `## Summary of Changes`: a bullet list of all major changes, grouped by tag if helpful.
5. `## Questions for Clarification`: a bullet list of any ambiguous feedback that needs clarification.
6. The closing line: `Please review and approve, or provide additional guidance.`

**IMPORTANT**: Under "Proposed Change", always show the complete, actual content that will be added or modified. Do not just describe what will be changed — show the exact text, code, sections, or paragraphs that will appear in the document. Proposed text is emitted as markdown, never inside a fenced block, so tables, headings and lists render in the console. Fence only code that the proposed text itself contains. For a modified passage, show it under two sub-headings `Before` and `After` as markdown, not as two fences.

## Step 3: Wait for approval

Present the plan and stop. Do not apply changes until the user approves.

## Step 4: Apply on approval

Once approved, apply all proposed changes:
- Update content per the plan
- Remove the bracketed tag (and its inline note) for every comment incorporated
- Maintain consistency throughout

## Important Rules

- **Present plan BEFORE making changes** — wait for user approval
- **Be comprehensive** — address every comment for every configured tag
- **Ask clarifying questions** — if feedback is unclear, raise it in the plan
- **Show impact** — explain how each change affects the document
- **After approval**:
  - Remove all configured-tag brackets
  - Apply all approved changes
  - Maintain consistency throughout

Review the document and present your plan now.

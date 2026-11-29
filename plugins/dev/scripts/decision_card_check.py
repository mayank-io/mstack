#!/usr/bin/env python3
"""Check the decision cards on a markdown page against the card shape.

A card is a heading `### D<number> — <title as a question> (<date>)` and everything under it
up to the next heading of the same or a higher level. The shape it must have:

    **Decide.**                 one sentence in question form
    **What depends on it.**     table: Depends on | Today | After yes
    **Impact of each option.**  table: # | Option | What happens | What is lost | Risk | One-way door?
                                recommended option first, labelled (rec); every door cell
                                starts `**Yes**` (then what cannot be undone) or `**No**`
                                (then the way back), the word in bold
    **Why <n>.**                one paragraph
    background                  last
    **Answer [<tag>]:**         the reader's answer line

Failures (exit 1):
    decide-missing            no **Decide.** paragraph
    decide-not-question       the Decide paragraph holds no question
    dependents-table-missing  no table under **What depends on it.** with Today and After columns
    options-table-missing     no table under **Impact of each option.**
    door-column-missing       the options table has no `One-way door?` column
    door-value                a door cell does not start with **Yes** or **No** (bold required)
    bare-section-ref          a `§4` outside a markdown link (name the section in words, then link it)
    answer-line-missing       no **Answer [<tag>]:** line
    duplicate-d-number        the same D number twice on the page, or on the page and in its archive

Warnings (exit 0 unless --strict):
    title-not-question, decide-extra-sentences (a parenthetical after the ? is not one),
    options-columns, rec-not-first, why-missing, prose-list (a sentence
    outside Decide that reads as a list of four or more items and belongs in bullets; a
    heuristic),
    door-header-old (the column is headed `Door`, the earlier name), door-cell-old (a cell
    starts `one-way` or `two-way`, the earlier wording), door-no-detail (nothing follows the
    bold word)

Output: one tab-separated row per finding on stdout
    <card> <fail|warn|pass> <rule> <line> <message>
and a summary on stderr. --json prints the same data as a JSON array of cards.

The archive is looked for next to the page as `archive/<page-stem>-archive.md` and
`<page-stem>-archive.md`; name another with --archive, or skip it with --no-archive.

Exit: 0 every checked card passes; 1 at least one card fails; 2 bad arguments or unreadable file.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

FAIL, WARN = "fail", "warn"
DOOR_HEADER, DOOR_HEADER_OLD = "one-way door?", "door"
DOOR_CELL = re.compile(r"^\*\*(yes|no)[:.]?\*\*(.*)$", re.IGNORECASE | re.DOTALL)
DOOR_CELL_OLD = ("one-way", "two-way")
DOOR_DETAIL = {"yes": "what cannot be undone", "no": "the way back",
               "one-way": "what cannot be undone", "two-way": "the way back"}
EXPECTED_OPTION_COLUMNS = ("what happens", "what is lost", "risk")
LIST_ITEM_MAX_WORDS = 6
LIST_MIN_ITEMS = 4

HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
CARD_TITLE = re.compile(r"^D(\d+)\b\s*(?:[—–:-]\s*)?(.*)$")
FENCE = re.compile(r"^\s*(```|~~~)")
LABEL = re.compile(r"^\*\*([^*]+?)[.:]?\*\*[.:]?")
ANSWER = re.compile(r"^\*\*Answer \[([^\]]+)\]:\*\*")
BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
TABLE_RULE = re.compile(r"^[\s|:-]+$")
LINK = re.compile(r"!?\[([^\]]*)\]\((?:<[^>]*>|[^)]*)\)")
CODE_SPAN = re.compile(r"`[^`]*`")
SECTION_REF = re.compile(r"§\s*\d+(?:\.\d+)*")
PARENTHETICAL = re.compile(r"\([^()]*\)")
SENTENCE_END = re.compile(r"(?<=[.?!])\s+(?=[A-Z*\[`])")
TRAILING_PAREN = re.compile(r"\s*\([^()]*\)\s*$")


@dataclass
class Finding:
    level: str
    rule: str
    line: int
    message: str


@dataclass
class Block:
    kind: str  # "table" | "bullets" | "para"
    line: int
    lines: list[str]
    open: bool = True  # False once a blank line has closed it

    @property
    def text(self) -> str:
        return " ".join(s.strip() for s in self.lines)


@dataclass
class Card:
    number: int
    title: str
    line: int
    body: list[tuple[int, str]]  # (line number, text), fenced code removed
    findings: list[Finding] = field(default_factory=list)

    @property
    def name(self) -> str:
        return f"D{self.number}"

    def add(self, level: str, rule: str, line: int, message: str) -> None:
        self.findings.append(Finding(level, rule, line, message))

    def failed(self, strict: bool = False) -> bool:
        return any(f.level == FAIL or strict for f in self.findings)


def parse_cards(text: str) -> list[Card]:
    """Every card on the page, in order. Fenced code never opens, closes or fills a card."""
    cards: list[Card] = []
    current: Card | None = None
    current_level = 0
    fenced = False
    for number, line in enumerate(text.splitlines(), start=1):
        if FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        heading = HEADING.match(line)
        if heading:
            level = len(heading.group(1))
            title = CARD_TITLE.match(heading.group(2))
            if title:
                current = Card(int(title.group(1)), title.group(2).strip(), number, [])
                current_level = level
                cards.append(current)
                continue
            if current is not None and level <= current_level:
                current = None
        if current is not None:
            current.body.append((number, line))
    return cards


def split_blocks(body: list[tuple[int, str]]) -> list[Block]:
    blocks: list[Block] = []
    for number, line in body:
        if not line.strip():
            kind = None
        elif line.lstrip().startswith("|"):
            kind = "table"
        elif BULLET.match(line):
            kind = "bullets"
        elif blocks and blocks[-1].kind == "bullets" and line.startswith((" ", "\t")) and blocks[-1].open:
            kind = "bullets"
        else:
            kind = "para"
        if kind is None:
            if blocks:
                blocks[-1].open = False
            continue
        if blocks and blocks[-1].kind == kind and blocks[-1].open:
            blocks[-1].lines.append(line)
        else:
            blocks.append(Block(kind, number, [line]))
    return blocks


def label_of(block: Block) -> str | None:
    if block.kind != "para":
        return None
    match = LABEL.match(block.lines[0].strip())
    return match.group(1).strip().lower() if match else None


def find_label(blocks: list[Block], prefix: str) -> int | None:
    for index, block in enumerate(blocks):
        label = label_of(block)
        if label is not None and label.startswith(prefix):
            return index
    return None


def table_after(blocks: list[Block], index: int) -> Block | None:
    """The first table under the label at `index`, before the next label."""
    for block in blocks[index + 1:]:
        if block.kind == "table":
            return block
        if label_of(block) is not None:
            return None
    return None


def split_row(line: str) -> list[str]:
    cells = re.split(r"(?<!\\)\|", line.strip())
    if cells and not cells[0].strip():
        cells = cells[1:]
    if cells and not cells[-1].strip():
        cells = cells[:-1]
    return [c.strip() for c in cells]


def parse_table(block: Block) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """(header cells, [(line number, row cells)]) with the |---| rule dropped."""
    rows = [(block.line + offset, split_row(line)) for offset, line in enumerate(block.lines)
            if not TABLE_RULE.match(line)]
    if not rows:
        return [], []
    return rows[0][1], rows[1:]


def plain(cell: str) -> str:
    return re.sub(r"[*_`]", "", cell).strip().lower()


def check_title(card: Card) -> None:
    title = TRAILING_PAREN.sub("", card.title)
    if not title.rstrip().endswith("?"):
        card.add(WARN, "title-not-question", card.line, "the title is not a question")


def ends_with_question(text: str) -> bool:
    """True when the text ends on its question; a parenthetical after the ? belongs to that sentence."""
    while PARENTHETICAL.search(text):
        text = PARENTHETICAL.sub("", text)
    text = text.rstrip(" .")
    return text.endswith("?")


def check_decide(card: Card, blocks: list[Block]) -> None:
    index = find_label(blocks, "decide")
    if index is None:
        card.add(FAIL, "decide-missing", card.line, "no **Decide.** paragraph")
        return
    block = blocks[index]
    text = LABEL.sub("", LINK.sub(r"\1", block.text).strip(), count=1).strip()
    if "?" not in text:
        card.add(FAIL, "decide-not-question", block.line, "Decide is not in question form (no sentence ends with ?)")
    elif not ends_with_question(text):
        card.add(WARN, "decide-extra-sentences", block.line, "Decide runs on after its question; it is one sentence")


def check_dependents(card: Card, blocks: list[Block]) -> None:
    index = find_label(blocks, "what depends on it")
    table = table_after(blocks, index) if index is not None else None
    if table is None:
        card.add(FAIL, "dependents-table-missing", blocks[index].line if index is not None else card.line,
                 "no table under **What depends on it.**")
        return
    header = [plain(c) for c in parse_table(table)[0]]
    if "today" not in header or not any(c.startswith("after") for c in header):
        card.add(FAIL, "dependents-table-missing", table.line,
                 "the table under **What depends on it.** lacks the Today and After yes columns")


def check_options(card: Card, blocks: list[Block]) -> None:
    index = find_label(blocks, "impact of each option")
    table = table_after(blocks, index) if index is not None else None
    if table is None:
        card.add(FAIL, "options-table-missing", blocks[index].line if index is not None else card.line,
                 "no table under **Impact of each option.**")
        return
    header, rows = parse_table(table)
    names = [plain(c) for c in header]
    missing = [c for c in EXPECTED_OPTION_COLUMNS if c not in names]
    if missing:
        card.add(WARN, "options-columns", table.line, "the options table lacks: " + ", ".join(missing))
    if rows and "(rec)" not in " ".join(rows[0][1]).lower():
        card.add(WARN, "rec-not-first", rows[0][0], "the first option row is not labelled (rec)")
    if DOOR_HEADER in names:
        door = names.index(DOOR_HEADER)
    elif DOOR_HEADER_OLD in names:
        door = names.index(DOOR_HEADER_OLD)
        card.add(WARN, "door-header-old", table.line, "the column is headed Door; the header is now `One-way door?`")
    else:
        card.add(FAIL, "door-column-missing", table.line, "the options table has no `One-way door?` column")
        return
    for line, cells in rows:
        check_door_cell(card, line, cells[door].strip() if door < len(cells) else "")


def check_door_cell(card: Card, line: int, cell: str) -> None:
    match = DOOR_CELL.match(cell)
    old = next((d for d in DOOR_CELL_OLD if plain(cell).startswith(d)), None)
    if match:
        word, rest = match.group(1).lower(), match.group(2)
    elif old:
        word, rest = old, plain(cell)[len(old):]
        card.add(WARN, "door-cell-old", line, f"the door cell starts {old}; it now starts **Yes** or **No**")
    else:
        shown = cell if len(cell) <= 40 else cell[:37] + "..."
        card.add(FAIL, "door-value", line, f"the door cell is '{shown}'; it must start with **Yes** or **No**")
        return
    if not rest.strip(" .,:;*_"):
        card.add(WARN, "door-no-detail", line, f"the door cell says {word} without naming {DOOR_DETAIL[word]}")


def check_section_refs(card: Card) -> None:
    found: list[str] = []
    first_line = 0
    for number, line in [(card.line, card.title)] + card.body:
        for ref in SECTION_REF.findall(LINK.sub("", CODE_SPAN.sub("", line))):
            found.append("".join(ref.split()) + f" (line {number})")
            first_line = first_line or number
    if found:
        card.add(FAIL, "bare-section-ref", first_line,
                 "section reference outside a link: " + ", ".join(found))


def check_why(card: Card, blocks: list[Block]) -> None:
    if find_label(blocks, "why") is None:
        card.add(WARN, "why-missing", card.line, "no **Why <n>.** paragraph")


def check_answer(card: Card, answer_tag: str | None) -> None:
    tags = [(n, m.group(1)) for n, line in card.body if (m := ANSWER.match(line.strip()))]
    if not tags:
        card.add(FAIL, "answer-line-missing", card.line, "no **Answer [<tag>]:** line")
    elif answer_tag and all(tag != answer_tag for _, tag in tags):
        card.add(FAIL, "answer-line-missing", tags[0][0],
                 f"no **Answer [{answer_tag}]:** line (found [{tags[0][1]}])")


def reads_as_list(sentence: str) -> bool:
    """True when a sentence is a list of four or more items written as prose."""
    if sentence.count(";") >= LIST_MIN_ITEMS - 1:
        return True
    if sentence.count(",") < 2:
        return False
    run = 0
    for segment in re.split(r",\s*|\s+(?:and|or)\s+", sentence):
        run = run + 1 if 0 < len(segment.split()) <= LIST_ITEM_MAX_WORDS else 0
        if run >= LIST_MIN_ITEMS:
            return True
    return False


def check_prose_lists(card: Card, blocks: list[Block]) -> None:
    for block in blocks:
        if block.kind != "para" or (label_of(block) or "").startswith("decide"):
            continue  # a Decide question that names several things is not a list to bullet
        text = LINK.sub(r"\1", CODE_SPAN.sub("code", block.text))
        while PARENTHETICAL.search(text):
            text = PARENTHETICAL.sub("", text)
        if any(reads_as_list(s) for s in SENTENCE_END.split(text)):
            card.add(WARN, "prose-list", block.line, "a list of four or more items is written as prose; use bullets")


def check_card(card: Card, answer_tag: str | None = None) -> None:
    blocks = split_blocks(card.body)
    check_title(card)
    check_decide(card, blocks)
    check_dependents(card, blocks)
    check_options(card, blocks)
    check_why(card, blocks)
    check_section_refs(card)
    check_prose_lists(card, blocks)
    check_answer(card, answer_tag)
    card.findings.sort(key=lambda f: (f.level != FAIL, f.line))


def check_duplicates(cards: list[Card], archives: dict[str, list[Card]]) -> None:
    """Record duplicate-d-number on every page card whose number appears again."""
    for card in cards:
        twins = [c.line for c in cards if c.number == card.number and c is not card]
        if twins:
            card.add(FAIL, "duplicate-d-number", card.line,
                     f"{card.name} is also on this page at line " + ", ".join(map(str, twins)))
        for path, archived in archives.items():
            lines = [c.line for c in archived if c.number == card.number]
            if lines:
                card.add(FAIL, "duplicate-d-number", card.line,
                         f"{card.name} is also in the archive {path} at line " + ", ".join(map(str, lines)))


def default_archives(page: Path) -> list[Path]:
    name = f"{page.stem}-archive{page.suffix}"
    return [p for p in (page.parent / "archive" / name, page.parent / name) if p.is_file()]


def parse_only(values: list[str]) -> set[int]:
    numbers: set[int] = set()
    for value in values:
        for item in value.split(","):
            match = re.fullmatch(r"[Dd]?(\d+)", item.strip())
            if not match:
                raise ValueError(f"--only takes D numbers such as D130, not '{item}'")
            numbers.add(int(match.group(1)))
    return numbers


def check_page(page: Path, archives: list[Path], only: set[int] | None = None,
               answer_tag: str | None = None) -> list[Card]:
    """Check the page's cards (all, or those in `only`) and return them with findings."""
    cards = parse_cards(page.read_text(encoding="utf-8"))
    check_duplicates(cards, {str(p): parse_cards(p.read_text(encoding="utf-8")) for p in archives})
    if only is not None:
        missing = sorted(only - {c.number for c in cards})
        if missing:
            raise ValueError("not on the page: " + ", ".join(f"D{n}" for n in missing))
        cards = [c for c in cards if c.number in only]
    for card in cards:
        check_card(card, answer_tag)
    return cards


def render_rows(cards: list[Card]) -> list[str]:
    rows = []
    for card in cards:
        if not card.findings:
            rows.append("\t".join((card.name, "pass", "-", str(card.line), card.title)))
        for f in card.findings:
            rows.append("\t".join((card.name, f.level, f.rule, str(f.line), f.message)))
    return rows


def render_json(cards: list[Card], strict: bool) -> str:
    return json.dumps([{
        "card": c.name, "title": c.title, "line": c.line, "passes": not c.failed(strict),
        "findings": [{"level": f.level, "rule": f.rule, "line": f.line, "message": f.message} for f in c.findings],
    } for c in cards], indent=2)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="decision_card_check.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("page", type=Path, help="the markdown page holding the decision cards")
    parser.add_argument("--only", action="append", default=[], metavar="D130",
                        help="check only this card; repeatable, or comma-separated")
    parser.add_argument("--archive", action="append", default=[], type=Path, metavar="PATH",
                        help="an archive page to search for duplicate D numbers; repeatable")
    parser.add_argument("--no-archive", action="store_true", help="do not look for an archive")
    parser.add_argument("--answer-tag", metavar="TAG",
                        help="require the answer line to carry this tag, e.g. the reader's initials")
    parser.add_argument("--strict", action="store_true", help="a warning fails the card")
    parser.add_argument("--json", action="store_true", help="print a JSON array of cards instead of rows")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        archives = [] if args.no_archive else (args.archive or default_archives(args.page))
        only = parse_only(args.only) if args.only else None
        cards = check_page(args.page, archives, only, args.answer_tag)
    except (OSError, UnicodeDecodeError, ValueError) as error:
        print(f"decision_card_check: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(render_json(cards, args.strict))
    else:
        for row in render_rows(cards):
            print(row)
    failing = [c for c in cards if c.failed(args.strict)]
    warnings = sum(f.level == WARN for c in cards for f in c.findings)
    for card in failing:
        rules = sorted({f.rule for f in card.findings if f.level == FAIL or args.strict})
        print(f"FAIL {card.name}: {', '.join(rules)}", file=sys.stderr)
    for path in archives:
        print(f"archive checked: {path}", file=sys.stderr)
    print(f"decision_card_check: {len(cards)} cards, {len(cards) - len(failing)} pass, "
          f"{len(failing)} fail, {warnings} warnings", file=sys.stderr)
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main())

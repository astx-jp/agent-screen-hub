#!/usr/bin/env python3
"""Read-only screen state classifier for Claude Code and Antigravity CLI.

The parser intentionally consumes one *visible viewport* capture.  Scrollback is
useful for diagnostics, but it is unsafe as a state source because it contains
dialogs and spinners that have already been resolved.
"""

from __future__ import annotations

import argparse
import datetime as dt
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
from typing import Any


SCHEMA_VERSION = 1
ANSI_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
ANSI_OSC_RE = re.compile(r"\x1b\].*?(?:\x07|\x1b\\)")
BORDER_RE = re.compile(
    r"^\s*[─━]{2,}(?:\s+\S.*\S)?\s*[─━]{1,}\s*$"
)
# A line that is *purely* border-drawing characters but too short to satisfy
# BORDER_RE (its closing-border search needs at least two) is still border
# debris, not draft text. Composer collapse (draft -> empty) can leave one
# such stray character behind for a frame or two before a full redraw erases
# it, between the `❯` line and the real closing border (2026-10-02, observed
# live: an empty composer's hardcopy showed a bare "─" on the line below `❯`,
# which parse_input then read as a one-character draft).
BORDER_DEBRIS_RE = re.compile(r"^\s*[─━]+\s*$")
# The composer is the only row that starts, in column 0, with `❯` (or `!` in shell
# mode) followed by U+00A0. Dialog cursors and messages already sent use an ordinary
# space (recorded from Claude Code 2.1.258 and 2.1.358; tests/fixtures/screens).
COMPOSER_PROMPT_RE = re.compile("^(?P<mark>[❯!])\u00a0")
# An untitled full-width rule: the top of a dialog, or the bottom of the composer.
PLAIN_RULE_RE = re.compile(r"^[─━]{8,}\s*$")
MODE_FOOTER_RE = re.compile(r"^\s*(?:⏵⏵|⏸|\? for shortcuts)")
# A dialog that opens while the composer holds text is drawn above the composer,
# without a cursor, and says this instead of its usual key hints.
DIALOG_OVER_DRAFT_RE = re.compile(r"^\s{0,4}Send or clear your message to answer\b", re.IGNORECASE)
NUMBERED_OPTION_RE = re.compile(
    r"^\s*(?P<cursor>❯\s*)?(?P<number>[0-9]{1,2})\.\s+(?P<label>\S.*)$"
)
CHECKBOX_OPTION_RE = re.compile(
    r"^\s*(?P<cursor>❯\s*)?(?P<mark>[☐☑☒◉○●])\s+(?P<label>\S.*)$"
)
SUBMIT_RE = re.compile(
    r"^\s*(?P<cursor>❯\s*)?(?:Submit|送信|確定)\s*$", re.IGNORECASE
)
# The feedback-drafts list (opened from the footer hint, or sometimes left
# open by /exit) has no numbered/checkbox options for NUMBERED_OPTION_RE or
# CHECKBOX_OPTION_RE to match - it's a plain cursor-selected list with its own
# distinct footer. Its own discard action ("d") must never be sent by wk, so
# this only needs to be recognized as a pending dialog, not acted on; `choice`
# being non-None already routes it through the existing "never auto-answer an
# unknown choice dialog, surface it for a human" path (2026-10-02, observed
# live on session-inv-6408 after /exit, wk-status read it as "unknown" with no
# dialog detected at all).
FEEDBACK_DRAFTS_FOOTER_RE = re.compile(
    r"Enter to review\W*d to discard\W*Esc to close", re.IGNORECASE
)
FEEDBACK_DRAFTS_TITLE_RE = re.compile(r"^\s*Feedback drafts\s*$")
INTERACTION_FOOTER_RE = re.compile(
    r"(?:Enter to (?:select|confirm|submit)|Esc to cancel|Tab to amend|"
    r"Space to (?:toggle|select))",
    re.IGNORECASE,
)
LEGACY_SPINNER_RE = re.compile(
    r"^\s*[✢✳✶✻✽]\s+.*(?:…|\.{3}).*"
    r"\((?:(?:[0-9]+h\s+)?(?:[0-9]+m\s+)?[0-9]+s)"
    r"(?:\s*·[^)]*)?\)\s*$"
)
CURRENT_SPINNER_RE = re.compile(
    r"^\s*[·*]\s+.*(?:…|\.{3}).*"
    r"\((?:(?:[0-9]+h\s+)?(?:[0-9]+m\s+)?[0-9]+s)"
    r"(?:\s*·[^)]*)?\)\s*$"
)
# 作業中の行が応答本文の行右端へ上書きされ、行頭が記号でなくなる/幅不足で括弧が
# 閉じない表示(2026-10-10 demo-3実機: "...今回私が触ったons, and performance.… (11m")。
# 行頭固定にせず、末尾の「… (経過時間」だけで拾う。tail内かつDONE行より新しい場合のみ有効。
OVERLAID_SPINNER_RE = re.compile(
    r"(?:…|\.{3})\s*\((?:[0-9]+h\s*)?(?:[0-9]+m\s*)?[0-9]*s?"
    r"(?:\s*·[^)]*)?\)?\s*$"
)
DONE_MARKER_RE = re.compile(
    r"^\s*[✢✳✶✻✽]\s+\S.*?\s+for\s+"
    r"(?:(?:[0-9]+h\s+)?(?:[0-9]+m\s+)?[0-9]+s)"
    r"\s*·\s*done\s+[0-9]{1,2}:[0-9]{2}\s*$",
    re.IGNORECASE,
)
WAITING_BACKGROUND_AGENTS_RE = re.compile(
    r"^\s*[✢✳✶✻✽]?\s*Waiting for [0-9]+ background agents? to finish\s*$",
    re.IGNORECASE,
)
ACTIVE_BACKGROUND_AGENT_RE = re.compile(
    r"^\s*[◯○⏺]\s+\S+",
    re.IGNORECASE,
)
BACKGROUND_AGENT_ELAPSED_RE = re.compile(r"(?:[0-9]+h\s+)?[0-9]+m\s+[0-9]+s\b")
BACKGROUND_AGENT_TOKENS_RE = re.compile(
    r"(?:↓\s*)?[0-9]+(?:\.[0-9]+)?[kKmM]?\s+tokens?\b", re.IGNORECASE
)
FINISHED_BACKGROUND_AGENT_RE = re.compile(
    r"\bAgent\s+[\"“].+[\"”]\s+finished\b|"
    r"\b(?:all\s+)?background agents?\s+(?:have\s+)?finished\b",
    re.IGNORECASE,
)
BACKGROUND_ACTIVITY_TAIL_ROWS = 16
# A spinner/compacting indicator is only meaningful near the composer.  Claude
# Code redraws the whole viewport each frame, but a screen hardcopy can catch a
# frame where the top of the visible region still holds a previous turn's
# processing line that scrolled up without being cleared.  Bounding the search
# to the tail (same rationale/size as BACKGROUND_ACTIVITY_TAIL_ROWS) prevents
# that stale line from producing a false busy match (2026-09-30, observed as a
# ~30s false "session busy" after an already-finished turn).
BUSY_SPINNER_TAIL_ROWS = 16
# A composer's wrapped draft body cannot legitimately span the whole viewport.
# Bound how far past the opening `❯` line the closing border search looks so a
# garbled/unrecognized border further down the screen cannot pull unrelated
# rows (footer, next turn's output, ...) into the parsed draft text (2026-09-30,
# implicated in draft-probe misclassification when a redraw briefly corrupted a
# box-drawing row).
COMPOSER_BODY_MAX_LINES = 20
QUEUED_PLACEHOLDERS = {
    "Press up to edit queued messages",
}
HELPER_COMMANDS = {"caffeinate"}
# MCP server sidecars (e.g. "mcp-server-darwin-arm64") are spawned once at
# session start and sit idle in Claude's own process group/tty for the whole
# session lifetime, waiting on stdio for the next tool call. They are never
# the interactive foreground program a user is watching, so they must not
# make a session read as busy just because they share its process group
# (2026-10-02, session-inv-6408: a long-lived pencil MCP server read as
# foreground_descendant_process while the session was actually idle).
MCP_SIDECAR_RE = re.compile(r"(?:^|[-_])mcp-server(?:$|[-_])", re.IGNORECASE)


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def clean_lines(text: str) -> list[str]:
    text = ANSI_OSC_RE.sub("", text)
    # U+00A0 is ordinary spacing except in the composer's prompt, which it identifies.
    lines = []
    for line in text.splitlines():
        line = ANSI_CSI_RE.sub("", line).rstrip("\r")
        prompt = COMPOSER_PROMPT_RE.match(line)
        start = prompt.end() if prompt else 0
        lines.append(line[:start] + line[start:].replace("\u00a0", " "))
    return lines


def is_border(line: str) -> bool:
    return bool(BORDER_RE.match(line))


def _interaction_footer(lines: list[str], first: int) -> tuple[list[int], str]:
    indexes = [
        index
        for index, line in enumerate(lines)
        if index >= max(0, first - 1) and INTERACTION_FOOTER_RE.search(line)
    ]
    return indexes, " · ".join(lines[index].strip() for index in indexes[-2:])


def _dialog_prompt(lines: list[str], first_option: int) -> str:
    index = first_option - 1
    while index >= 0 and not lines[index].strip():
        index -= 1
    end = index
    while (
        index >= 0
        and first_option - index <= 8
        and lines[index].strip()
        and not is_border(lines[index])
    ):
        index -= 1
    if end < index + 1:
        return ""
    return " ".join(line.strip() for line in lines[index + 1 : end + 1]).strip()


def numbered_rows(lines: list[str]) -> list[tuple[int, re.Match[str]]]:
    return [(i, match) for i, line in enumerate(lines) if (match := NUMBERED_OPTION_RE.match(line))]


def options_around(
    rows: list[tuple[int, re.Match[str]]], position: int
) -> list[tuple[int, re.Match[str]]]:
    """The options 1, 2, 3... that contain rows[position], aligned in one column.

    Numbered lines elsewhere (a sent message, the question, a description) are not options.
    """
    found = [rows[position]]
    for step, candidates in ((-1, reversed(rows[:position])), (1, rows[position + 1:])):
        edge = rows[position][1]
        for row in candidates:
            if step < 0 and int(edge["number"]) == 1:
                break
            if int(row[1]["number"]) == int(edge["number"]) + step and row[1].end("number") == edge.end("number"):
                found.append(row)
                edge = row[1]
    return sorted(found, key=lambda row: row[0])


def numbered_dialog(lines: list[str]) -> tuple[list[tuple[int, re.Match[str]]], int, int] | None:
    """(options, row of the cursor, selected number) of the lowest numbered list with a cursor."""
    rows = numbered_rows(lines)
    rules = [i for i, line in enumerate(lines) if PLAIN_RULE_RE.match(line)]
    for position in range(len(rows) - 1, -1, -1):
        index, match = rows[position]
        if not match["cursor"]:
            continue
        # A sent message is drawn as `❯ 1. ...` in column 0 too. It is above the dialog's top rule.
        if lines[index].startswith("❯") and rules and index < rules[0]:
            continue
        return options_around(rows, position), index, int(match["number"])
    return None


def find_composer(lines: list[str]) -> tuple[int, int, int] | None:
    """(rule above, prompt row, rule below) of the composer on screen."""
    for index in range(len(lines) - 1, -1, -1):
        if not COMPOSER_PROMPT_RE.match(lines[index]):
            continue
        before = next(
            (pos for pos in range(index - 1, max(-1, index - 4), -1) if is_border(lines[pos])),
            None,
        )
        # The text's own rules are indented like the rest of the text.
        after = next(
            (
                pos
                for pos in range(index + 1, len(lines))
                if is_border(lines[pos]) and not lines[pos][0].isspace()
            ),
            None,
        )
        if before is not None and after is not None:
            return before, index, after
    return None


def composer_text(lines: list[str], index: int, after: int) -> list[str]:
    mark = "!" if lines[index].startswith("!") else ""
    return [mark + lines[index][2:].strip()] + [
        line.strip() for line in lines[index + 1 : after] if not re.match(r"^[─━]+\s*$", line)
    ]


def shows_composer_end(lines: list[str]) -> bool:
    """A long text pushes the prompt off the top; its last rows, rule and mode footer stay."""
    last = next((i for i in range(len(lines) - 1, -1, -1) if is_border(lines[i]) and not lines[i][0].isspace()), None)
    return (
        last is not None
        and bool(PLAIN_RULE_RE.match(lines[last]))
        and any(MODE_FOOTER_RE.match(line) for line in lines[last + 1 :])
        and _open_dialog(lines[last + 1 :]) is None
    )


def _dialog_over_draft(lines: list[str]) -> dict[str, Any] | None:
    """The dialog above a composer that holds text, given the rows above the composer's top rule."""
    last = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].strip()), None)
    rule = next((i for i, line in enumerate(lines) if PLAIN_RULE_RE.match(line)), None)
    for index in range(len(lines) - 1, -1, -1):
        if not DIALOG_OVER_DRAFT_RE.match(lines[index]):
            continue
        if index != last and (rule is None or rule > index):
            continue  # quoted in the conversation
        top = rule + 1 if rule is not None and rule < index else 0
        rows = [row for row in numbered_rows(lines[:index]) if row[0] >= top]
        options = options_around(rows, len(rows) - 1) if rows else []
        checkboxes = any(CHECKBOX_OPTION_RE.match(line) for line in lines[top:index])
        if len(options) < 2 and not checkboxes:
            continue  # the hint alone is a quotation
        return {
            "kind": "choice",
            "prompt": _dialog_prompt(lines, options[0][0]) if options else "",
            "options": [
                {"number": int(match["number"]), "label": match["label"].strip()} for _, match in options
            ],
            "selected": None,
            "footer": lines[index].strip(),
            "over_draft": True,
        }
    return None


def parse_choice(lines: list[str]) -> dict[str, Any] | None:
    """The dialog that waits for an answer.

    This and find_composer are the one judgement of who receives the next key; sc cmd,
    sc select, sc clear-draft and sc status all use it. Text inside the composer is never
    a dialog, and a visible composer does not by itself mean that no dialog is open.
    """
    composer = find_composer(lines)
    if composer:
        before, index, after = composer
        # A dialog leaves the composer on screen only while it holds text.
        over = _dialog_over_draft(lines[:before]) if any(composer_text(lines, index, after)) else None
        return over or _open_dialog(lines[after + 1 :])
    if shows_composer_end(lines):
        return None
    return _open_dialog(lines)


def _open_dialog(lines: list[str]) -> dict[str, Any] | None:
    for index, line in enumerate(lines):
        if not FEEDBACK_DRAFTS_FOOTER_RE.search(line):
            continue
        title_index = next(
            (i for i in range(index - 1, -1, -1) if FEEDBACK_DRAFTS_TITLE_RE.match(lines[i])),
            None,
        )
        if title_index is None:
            continue
        return {
            "kind": "feedback_drafts",
            "prompt": "Feedback drafts",
            "options": [],
            "selected": None,
            "footer": line.strip(),
        }

    checkbox: list[tuple[int, re.Match[str]]] = []
    submit_indexes: list[int] = []
    for index, line in enumerate(lines):
        check = CHECKBOX_OPTION_RE.match(line)
        if check:
            checkbox.append((index, check))
        submit = SUBMIT_RE.match(line)
        if submit:
            submit_indexes.append(index)

    if checkbox and submit_indexes:
        first = checkbox[0][0]
        footer_indexes, footer = _interaction_footer(lines, first)
        has_cursor = any(match.group("cursor") for _, match in checkbox) or any(
            SUBMIT_RE.match(lines[index]).group("cursor") for index in submit_indexes
        )
        if has_cursor and footer_indexes and max(submit_indexes) <= max(footer_indexes):
            options = [
                {
                    "number": position,
                    "label": match.group("label").strip(),
                    "checked": match.group("mark") in {"☑", "☒", "◉", "●"},
                }
                for position, (_, match) in enumerate(checkbox, 1)
            ]
            return {
                "kind": "multi_select",
                "prompt": _dialog_prompt(lines, first),
                "options": options,
                "selected": (
                    "submit"
                    if any(SUBMIT_RE.match(lines[index]).group("cursor") for index in submit_indexes)
                    else next(
                        position
                        for position, (_, match) in enumerate(checkbox, 1)
                        if match.group("cursor")
                    )
                ),
                "footer": footer,
            }

    numbered = numbered_dialog(lines)
    if not numbered:
        return None
    rows, selected_index, selected = numbered
    if len(rows) < 2:
        return None
    first = rows[0][0]
    footer_indexes, footer = _interaction_footer(lines, first)
    # A Markdown numbered list can occur in normal output.  Require the TUI cursor,
    # sibling options, and an interaction footer in the same visible region.
    if not footer_indexes or max(footer_indexes) < selected_index:
        return None
    if max(footer_indexes) - selected_index > 16:
        return None
    options = [
        {
            "number": int(match.group("number")),
            "label": match.group("label").strip(),
        }
        for _, match in rows
    ]
    context = "\n".join(lines[max(0, first - 8) : max(footer_indexes) + 1]).lower()
    kind = "permission" if any(
        marker in context
        for marker in (
            "do you want to proceed?",
            "permission",
            "overrides auto mode",
            "tab to amend",
        )
    ) else "choice"
    return {
        "kind": kind,
        "prompt": _dialog_prompt(lines, first),
        "options": options,
        "selected": selected,
        "footer": footer,
    }


def parse_input(lines: list[str]) -> dict[str, Any]:
    unknown = {"state": "unknown", "preview": "", "characters": None}
    composer = find_composer(lines)
    if not composer:
        return unknown
    _, index, after = composer
    # Shell mode is somebody's command in progress, not a place for a message.
    if lines[index].startswith("!") or after - index > 1 + COMPOSER_BODY_MAX_LINES:
        return unknown
    normalized = " ".join(" ".join(composer_text(lines, index, after)).split())
    if not normalized:
        return {"state": "empty", "preview": "", "characters": 0}
    if normalized in QUEUED_PLACEHOLDERS:
        return {"state": "queued", "preview": normalized, "characters": 0}
    preview = normalized[:240]
    return {
        "state": "draft",
        "preview": preview,
        "characters": len(normalized),
        "truncated": len(normalized) > len(preview),
        # GNU screen hardcopy exposes rendered characters but not their
        # colour/rendition. Claude Code's dim prompt suggestion occupies
        # this same composer position, so this read-only capture cannot
        # distinguish it from a real draft.
        "possible_prompt_suggestion": True,
    }


def key_focus(lines: list[str]) -> str:
    """Who receives the next key: composer, dialog or unknown."""
    if parse_choice(lines):
        return "dialog"
    return "composer" if find_composer(lines) or shows_composer_end(lines) else "unknown"


ONBOARDING_QUESTION_RE = re.compile(r"^\s*Teach auto mode about your environment\?\s*$")
TRUST_QUESTION_RE = re.compile(
    r"^\s*Trust this folder\?\s*$|Is this a project you created or one you trust\?"
)
TRUST_OPTION_RE = re.compile(
    r"^\s*(?P<cursor>[❯>])?\s*(?:[12]\.\s*)?(?P<label>Yes, I trust this folder|No, exit)\s*$"
)


def trust_state(lines: list[str]) -> str:
    """The folder trust prompt: YES (Yes is selected), UP or DOWN (the key that moves to Yes), or NONE.

    The prompt takes the whole screen, so only the key hint stands below its two options. A
    conversation that quotes the prompt has a composer or another dialog below it; without the
    hint the screen may be half drawn, and that is no reason to answer.
    """
    rows = [line for line in lines if line.strip()]
    if not rows or not re.match(r"\s*enter to confirm\b", rows.pop(), re.IGNORECASE):
        return "NONE"
    options = [TRUST_OPTION_RE.match(line) for line in rows[-2:]]
    if len(options) < 2 or not all(options) or not any(map(TRUST_QUESTION_RE.search, rows[:-2])):
        return "NONE"
    yes = [option["label"].startswith("Yes") for option in options]
    cursor = [bool(option["cursor"]) for option in options]
    if sum(yes) != 1 or sum(cursor) != 1:
        return "NONE"
    if yes == cursor:
        return "YES"
    return "UP" if yes[0] else "DOWN"


# "↑ 1 more", shown where options do not fit on the screen.
MORE_ROWS_RE = re.compile(r"[↑↓] \d+ more\b")


def onboarding_state(lines: list[str]) -> str:
    """The auto-mode question: the number of "Not now", SELECTED when it is under the cursor, or NONE.

    parse_choice keeps out the same words in a conversation, and the label another dialog below them.
    """
    choice = parse_choice(lines)
    # Over a draft, keys go to the composer and not to the options.
    if not choice or choice.get("over_draft") or not any(ONBOARDING_QUESTION_RE.match(line) for line in lines):
        return "NONE"
    number = next((o["number"] for o in choice["options"] if o["label"] == "Not now"), None)
    if number is None:
        return "NONE"
    return "SELECTED" if choice["selected"] == number else str(number)


def select_state(lines: list[str]) -> str:
    """What sc select sees: "<selected> <count> <digest>", NONE, DRAFT or UNREADABLE."""
    if not any(line.strip() for line in lines):
        return "UNREADABLE"
    choice = parse_choice(lines)
    if choice and choice.get("over_draft"):
        return "DRAFT"  # keys go to the composer, not to the dialog
    if not choice and key_focus(lines) == "composer":
        return "NONE"
    # The person named an option, so an unfamiliar key hint is no reason to refuse.
    numbered = numbered_dialog(lines)
    if not numbered:
        # Half-drawn dialog, or a numbered list in the conversation while the composer is hidden.
        return "UNREADABLE" if numbered_rows(lines) else "NONE"
    rows, _, selected = numbered
    top = max((i for i in range(rows[0][0]) if PLAIN_RULE_RE.match(lines[i])), default=0)
    # Only what stands above the options identifies the dialog. The options scroll, and a preview
    # beside them changes, while the selection moves.
    head = [line.strip() for line in lines[top : rows[0][0]]]
    body = "\n".join(line for line in head if line and not MORE_ROWS_RE.match(line))
    digest = hashlib.sha256(body.encode("utf-8", errors="replace")).hexdigest()[:16]
    return f"{selected} {rows[-1][1]['number']} {digest}"


# Claude Code collapses a long paste to "[Pasted text #1 +12 lines]", or keeps both ends as
# "[...Truncated text #1 +12 lines...]". Whitespace is removed before matching.
COLLAPSED_PASTE_RE = re.compile(
    r"\[(?:Pastedtext#\d+(?:\+(\d+)lines?)?|\.\.\.Truncatedtext#\d+\+(\d+)lines\.\.\.)\]"
)
# The number in the display counts the line breaks of the hidden part (60 lines: "+59 lines").
HIDDEN_LINES = r"(?:[^\n]*\n){%d}[^\n]*"
# Footer or advert fragments drawn over the right edge of the text (2026-10-10, demo-3).
COMPOSER_OVERLAY_RE = re.compile(r"\s*(?:←\s*[0-9]+\s+agents?\b.*|ad·.*|/rc\s*$)")


def accounts_for(marks: list[re.Match[str]], actual: str, expected: str) -> bool:
    """Whether the visible text and the collapsed lines (marks) make up exactly the expected text."""
    parts: list[str] = []
    hidden, end = None, 0
    for mark in [*marks, None]:
        shown = actual[end : mark.start() if mark else len(actual)]
        if shown:
            if hidden is not None:
                parts.append(HIDDEN_LINES % hidden)
                hidden = None
            parts.append(r"\s*".join(map(re.escape, shown)))
        if mark:
            hidden = (hidden or 0) + int(mark[1] or mark[2] or 0)
            end = mark.end()
    if hidden is not None:
        parts.append(HIDDEN_LINES % hidden)
    return re.fullmatch(r"\s*".join(["", *parts, ""]), expected) is not None


def compare_input(lines: list[str], expected: str, own_paste: str = "", record: bool = False) -> str:
    """Compare the composer with the text sc cmd sent.

    EMPTY / MATCH / NEAR (part of the text, or own_paste) / OTHER / UNKNOWN. While a dialog waits for
    an answer: DIALOG when the composer is hidden, which means that it is empty; DIALOG_MATCH when it
    is shown and holds exactly the text or own_paste; DIALOG_OTHER when it holds something else.
    With record, a collapsed display that accounts for the whole text is returned as "COLLAPSED <display>".
    """
    dialog = parse_choice(lines)
    composer = find_composer(lines)
    if not composer:
        return "DIALOG" if dialog else "UNKNOWN"
    actual = "".join(COMPOSER_OVERLAY_RE.sub("", part) for part in composer_text(lines, *composer[1:]))
    actual, expected_norm = "".join(actual.split()), "".join(expected.split())
    marks = list(COLLAPSED_PASTE_RE.finditer(actual))
    # A display without a number of lines says nothing about a text that is shorter than the display.
    if record and marks and len(expected_norm) > sum(len(m.group()) for m in marks if not (m[1] or m[2])):
        if accounts_for(marks, actual, expected):
            return "COLLAPSED " + actual
    if dialog:
        return "DIALOG_MATCH" if actual and actual in (expected_norm, own_paste) else "DIALOG_OTHER"
    if not actual:
        return "EMPTY"
    if actual == expected_norm:
        return "MATCH"
    if expected_norm and len(actual) >= min(8, len(expected_norm)) and actual in expected_norm:
        return "NEAR"  # only part of a long text is visible
    if any(m.group() not in expected_norm for m in marks):
        # The hidden part cannot be compared, and somebody else's paste can look alike, so only
        # the display recorded right after our own paste counts.
        return "NEAR" if actual == own_paste else "OTHER"
    if expected_norm and len(actual) >= 8:
        # Fragments of an overlay may remain inside the text; accept 85% matching in order.
        blocks = difflib.SequenceMatcher(None, actual, expected_norm, autojunk=False).get_matching_blocks()
        return "NEAR" if sum(block.size for block in blocks) >= 0.85 * len(actual) else "OTHER"
    return "OTHER"


def parse_busy(lines: list[str]) -> dict[str, Any]:
    # Only the current viewport reaches this function.  Search from the bottom,
    # and only within the tail (see BUSY_SPINNER_TAIL_ROWS), so the returned
    # marker describes the most recent active indicator near the composer, not
    # a stale processing line left over higher up the screen.
    for line in reversed(lines[-BUSY_SPINNER_TAIL_ROWS:]):
        stripped = line.strip()
        if re.match(
            r"^(?:[✢✳✶✻✽·*]\s+)?Compacting(?:…|\.{3})(?:\s.*)?$",
            stripped,
            re.I,
        ):
            return {"active": True, "marker": stripped[:200], "kind": "compacting"}
        if DONE_MARKER_RE.match(line):
            # A turn-completion line ("<symbol> Cooked for 5m 40s · done 7:04")
            # is more recent than anything above it in the tail. A spinner
            # line still visible above it is stale screen residue from a
            # redraw that has not been cleared yet, not current activity
            # (2026-10-02, session-inv-873: "✻ Calculating… (5m 39s · ↓ 21.tokens)"
            # lingered one row above "✻ Cooked for 5m 40s · done 7:04" and was
            # misread as an active spinner).
            return {"active": False, "marker": None, "kind": None}
        if (
            LEGACY_SPINNER_RE.match(line)
            or CURRENT_SPINNER_RE.match(line)
            or re.search(r"…\s*\([0-9]+[hms]", line) and OVERLAID_SPINNER_RE.search(line)
        ):
            return {"active": True, "marker": stripped[:200], "kind": "spinner"}
    return {"active": False, "marker": None, "kind": None}


def parse_background_activity(lines: list[str]) -> dict[str, Any]:
    """Find live Claude Code subagent activity in the viewport's tail only."""
    tail = lines[-BACKGROUND_ACTIVITY_TAIL_ROWS:]
    latest_finished = max(
        (index for index, line in enumerate(tail) if FINISHED_BACKGROUND_AGENT_RE.search(line)),
        default=-1,
    )
    for index in range(len(tail) - 1, latest_finished, -1):
        stripped = tail[index].strip()
        if WAITING_BACKGROUND_AGENTS_RE.match(stripped):
            return {"active": True, "marker": stripped[:200], "kind": "waiting_agents"}
        if ACTIVE_BACKGROUND_AGENT_RE.match(stripped) and (
            BACKGROUND_AGENT_ELAPSED_RE.search(stripped)
            or BACKGROUND_AGENT_TOKENS_RE.search(stripped)
        ):
            return {"active": True, "marker": stripped[:200], "kind": "agent_row"}
    return {"active": False, "marker": None, "kind": None}


def parse_viewport(text: str) -> dict[str, Any]:
    lines = clean_lines(text)
    return {
        "rows": len(lines),
        "choice": parse_choice(lines),
        "input": parse_input(lines),
        "busy": parse_busy(lines),
        "background": parse_background_activity(lines),
    }


AGY_FOOTER_RE = re.compile(
    r"(?P<hint>\? for shortcuts|esc to cancel)\s+[^·]+·\s*[^·]+·\s*(?:low|medium|high|xhigh|max)"
)
# agy shows "Loading..." before "Generating..."; accept any single-word verb.
AGY_ANY_SPINNER_RE = re.compile(r"[⠀-⣿]\s+[A-Za-z]+(?:\.{3}|…)(?:\s.*)?")


# An empty agy composer shows a dim mode hint, e.g.
# "Auto mode: edits & safe commands auto-approved (shift+tab to cycle)".
# hardcopy drops the dim attribute, so recognize the hint by its shape.
AGY_PLACEHOLDER_RE = re.compile(r"[A-Za-z][\w &-]* mode: .*\(shift\+tab to cycle\)")


def agy_viewport(text: str) -> tuple[str, str]:
    lines = [line.strip() for line in clean_lines(text) if line.strip()]
    if not lines:
        return "unknown", ""
    if AGY_ANY_SPINNER_RE.fullmatch(lines[-1]):
        return "busy", ""
    footer = AGY_FOOTER_RE.fullmatch(lines[-1]) if len(lines) >= 3 else None
    if not footer:
        return "unknown", ""
    # "esc to cancel" replaces "? for shortcuts" only while a turn runs.
    if footer.group("hint") == "esc to cancel":
        return "busy", ""
    body = lines[:-1]
    # Some screen sizes leave a second border between the input and footer.
    if is_border(body[-1]):
        body = body[:-1]
    if len(body) < 2 or not is_border(body[-2]) or not body[-1].startswith(">"):
        return "unknown", ""
    if len(body) >= 3 and AGY_ANY_SPINNER_RE.fullmatch(body[-3]):
        return "busy", ""
    draft = body[-1][1:].strip()
    if AGY_PLACEHOLDER_RE.fullmatch(draft):
        draft = ""
    return ("input_pending", draft) if draft else ("idle", "")


def parse_ps(text: str) -> dict[int, dict[str, Any]]:
    rows: dict[int, dict[str, Any]] = {}
    for raw in text.splitlines():
        parts = raw.strip().split(None, 7)
        if len(parts) < 8 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        pid, ppid, pgid, tpgid = (int(parts[pos]) for pos in range(4))
        rows[pid] = {
            "pid": pid,
            "ppid": ppid,
            "pgid": pgid,
            "tpgid": tpgid,
            "tty": parts[4],
            "stat": parts[5],
            "elapsed": parts[6],
            "command_line": parts[7],
        }
    return rows


def ps_snapshot() -> dict[int, dict[str, Any]]:
    result = subprocess.run(
        [
            "/bin/ps",
            "-axo",
            "pid=,ppid=,pgid=,tpgid=,tty=,stat=,etime=,command=",
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return parse_ps(result.stdout)


def descendants(rows: dict[int, dict[str, Any]], root: int) -> list[dict[str, Any]]:
    by_parent: dict[int, list[dict[str, Any]]] = {}
    for row in rows.values():
        by_parent.setdefault(row["ppid"], []).append(row)
    found: list[dict[str, Any]] = []
    queue = [root]
    seen = {root}
    while queue:
        parent = queue.pop(0)
        for row in by_parent.get(parent, []):
            if row["pid"] in seen:
                continue
            seen.add(row["pid"])
            found.append(row)
            queue.append(row["pid"])
    return found


def command_name(command_line: str) -> str:
    first = command_line.strip().split(None, 1)[0] if command_line.strip() else "?"
    return os.path.basename(first)


def process_signals(
    claude_pid: int | None,
    *,
    first: dict[int, dict[str, Any]] | None = None,
    second: dict[int, dict[str, Any]] | None = None,
    sample_delay: float = 0.15,
) -> dict[str, Any]:
    if not claude_pid:
        return {"ok": False, "foreground": [], "background": [], "unclassified": []}
    first = first if first is not None else ps_snapshot()
    if second is None:
        time.sleep(sample_delay)
        second = ps_snapshot()
    first_desc = {row["pid"]: row for row in descendants(first, claude_pid)}
    second_desc = {row["pid"]: row for row in descendants(second, claude_pid)}
    stable_pids = set(first_desc) & set(second_desc)
    claude_row = second.get(claude_pid, {})
    claude_pgid = int(claude_row.get("pgid", claude_pid))

    foreground: list[dict[str, Any]] = []
    background_groups: dict[int, list[dict[str, Any]]] = {}
    unclassified: list[dict[str, Any]] = []
    for pid in sorted(stable_pids):
        row = second_desc[pid]
        if "Z" in row["stat"]:
            continue
        name = command_name(row["command_line"])
        if name in HELPER_COMMANDS or MCP_SIDECAR_RE.search(name):
            continue
        pgid = row["pgid"]
        detached = pgid > 0 and pgid != claude_pgid and (
            row["tty"] in {"?", "??", "-"} or row["tpgid"] != pgid
        )
        if detached:
            background_groups.setdefault(pgid, []).append(row)
        elif row["tty"] not in {"?", "??", "-"} and (
            row["tpgid"] == row["pgid"] or "+" in row["stat"]
        ):
            foreground.append(
                {
                    "pid": pid,
                    "command": name,
                    "elapsed": row["elapsed"],
                }
            )
        else:
            unclassified.append(
                {
                    "pid": pid,
                    "command": name,
                    "elapsed": row["elapsed"],
                }
            )

    background = []
    for pgid, group in sorted(background_groups.items()):
        leader = next((row for row in group if row["pid"] == pgid), group[0])
        background.append(
            {
                "pgid": pgid,
                "pids": sorted(row["pid"] for row in group),
                "command": command_name(leader["command_line"]),
                "elapsed": leader["elapsed"],
            }
        )
    return {
        "ok": claude_pid in first and claude_pid in second,
        "foreground": foreground,
        "background": background,
        "unclassified": unclassified,
    }


def _verify_private_state_fd(
    fd: int, *, kind: str, label: str, expected_mode: int
) -> None:
    """Reject state objects that are not the exact private inode expected."""
    metadata = os.fstat(fd)
    expected_kind = (
        stat.S_ISDIR(metadata.st_mode)
        if kind == "directory"
        else stat.S_ISREG(metadata.st_mode)
    )
    if (
        not expected_kind
        or metadata.st_uid != os.geteuid()
        or stat.S_IMODE(metadata.st_mode) != expected_mode
    ):
        raise PermissionError(f"unsafe {label}")


def _require_safe_dir_fd_support() -> None:
    """Do not fall back to pathname traversal on platforms without openat."""
    if not getattr(os, "O_NOFOLLOW", 0) or os.open not in os.supports_dir_fd:
        raise OSError("safe dir_fd operations are unavailable")


def _validate_component(component: str, *, label: str) -> None:
    if (
        not component
        or component in {".", ".."}
        or os.sep in component
        or (os.altsep is not None and os.altsep in component)
    ):
        raise ValueError(f"invalid {label} component")


def _open_private_state_base(state_base: Path) -> int:
    """Open the configured trust boundary; descendants use only dir_fd calls."""
    _require_safe_dir_fd_support()
    directory_fd = os.open(
        state_base,
        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
    )
    try:
        _verify_private_state_fd(
            directory_fd,
            kind="directory",
            label="state base",
            expected_mode=0o700,
        )
    except Exception:
        os.close(directory_fd)
        raise
    return directory_fd


def _open_private_child_dir(parent_fd: int, name: str) -> int:
    """Resolve and verify one session component from an already-open parent."""
    _validate_component(name, label="session")
    directory_fd = os.open(
        name,
        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
        dir_fd=parent_fd,
    )
    try:
        _verify_private_state_fd(
            directory_fd,
            kind="directory",
            label=f"state directory: {name}",
            expected_mode=0o700,
        )
    except Exception:
        os.close(directory_fd)
        raise
    return directory_fd


def read_hook_state(path: str | None) -> dict[str, Any] | None:
    """Read a hook snapshot only from verified, no-follow file descriptors."""
    if not path:
        return None
    state_path = Path(path)
    try:
        session_dir = state_path.parent
        state_base = session_dir.parent
        _validate_component(state_path.name, label="state file")
        directory_fd = _open_private_state_base(state_base)
        try:
            session_fd = _open_private_child_dir(directory_fd, session_dir.name)
            try:
                file_fd = os.open(
                    state_path.name,
                    os.O_RDONLY | os.O_NOFOLLOW,
                    dir_fd=session_fd,
                )
                try:
                    _verify_private_state_fd(
                        file_fd,
                        kind="file",
                        label="state file",
                        expected_mode=0o600,
                    )
                except Exception:
                    os.close(file_fd)
                    raise
                with os.fdopen(file_fd, "r", encoding="utf-8") as state_handle:
                    value = json.load(state_handle)
            finally:
                os.close(session_fd)
        finally:
            os.close(directory_fd)
    except (OSError, PermissionError, ValueError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def _hook_background(hook: dict[str, Any] | None) -> bool:
    if not hook or hook.get("phase") != "background":
        return False
    tasks = hook.get("background_tasks")
    crons = hook.get("session_crons")
    return (isinstance(tasks, list) and bool(tasks)) or (
        isinstance(crons, list) and bool(crons)
    )


def classify_status(
    *,
    name: str,
    screen_id: str,
    claude_pid: int | None,
    viewport: str,
    processes: dict[str, Any] | None = None,
    hook: dict[str, Any] | None = None,
    expected_session_id: str | None = None,
    expected_launch_id: str | None = None,
) -> dict[str, Any]:
    ui = parse_viewport(viewport)
    processes = processes or {"foreground": [], "background": [], "unclassified": []}
    hook_ignored_reason = None
    if hook and hook.get("wk_session_name") not in {None, name}:
        hook_ignored_reason = "wk_session_name_mismatch"
        hook = None
    if (
        hook
        and expected_session_id
        and hook.get("session_id")
        and hook.get("session_id") != expected_session_id
    ):
        hook_ignored_reason = "session_id_mismatch"
        hook = None
    if (
        hook
        and expected_launch_id
        and hook.get("launch_id") != expected_launch_id
    ):
        hook_ignored_reason = "launch_id_mismatch"
        hook = None
    hook_phase = hook.get("phase") if hook else None
    reasons: list[str] = []

    choice = ui["choice"]
    input_state = ui["input"]["state"]
    tui_busy = bool(ui["busy"]["active"])
    # A permission/choice dialog halts the parent session even if its preceding
    # viewport still contains an agent activity line.
    tui_background = bool(ui["background"]["active"]) and not choice
    foreground = bool(processes.get("foreground"))
    process_background = bool(processes.get("background"))
    unclassified_process = bool(processes.get("unclassified"))
    process_ok = processes.get("ok", True) is not False
    hook_background = _hook_background(hook)
    hook_waiting = hook_phase in {"waiting_choice", "waiting_permission", "waiting_input"}
    hook_busy = hook_phase == "busy"
    known_hook_phases = {
        "idle",
        "busy",
        "background",
        "waiting_choice",
        "waiting_permission",
        "waiting_input",
        "error",
        "ended",
    }
    phase_untrusted = hook_phase not in known_hook_phases

    if choice:
        state, confidence = "waiting_choice", "high"
        reasons.append("tui_choice_widget")
    elif not claude_pid:
        state, confidence = "unknown", "low"
        reasons.append("claude_process_not_found")
    elif tui_busy:
        state, confidence = "busy", "high"
        reasons.append("tui_active_spinner")
    elif tui_background:
        state, confidence = "background", "high"
        reasons.append("tui_active_background_agent")
    elif input_state == "empty" and phase_untrusted:
        # An empty composer plus process evidence previously let SessionStart or
        # an absent/stale hook fall through to idle.  Only exact `idle` proves it.
        state, confidence = "unknown", "low"
        reasons.append("hook_phase_untrusted")
    elif foreground:
        state, confidence = "busy", "medium"
        reasons.append("foreground_descendant_process")
    elif hook_waiting:
        state, confidence = "waiting_choice", "medium"
        reasons.append("hook_waiting_without_tui_confirmation")
    elif hook_busy:
        # UserPromptSubmit without a matching Stop can be left behind by an
        # interrupt/crash.  A visibly empty composer and no process evidence is a
        # contradiction, not proof of idle.
        if input_state == "empty":
            state, confidence = "unknown", "low"
            reasons.append("hook_busy_conflicts_with_empty_tui")
        else:
            state, confidence = "busy", "medium"
            reasons.append("hook_turn_active")
    elif input_state == "draft":
        state, confidence = "input_pending", "high"
        reasons.append("tui_nonempty_composer")
    elif input_state == "queued":
        state, confidence = "queued_input", "high"
        reasons.append("tui_queued_input")
    elif hook_background:
        state, confidence = "background", "high"
        reasons.append("hook_background_tasks")
    elif process_background:
        state, confidence = "background", "medium"
        reasons.append("stable_detached_descendant_process")
    elif unclassified_process:
        state, confidence = "unknown", "low"
        reasons.append("unclassified_descendant_process")
    elif not process_ok:
        state, confidence = "unknown", "low"
        reasons.append("process_snapshot_failed")
    elif input_state == "empty" and hook_phase == "idle":
        state = "idle"
        confidence = "high"
        reasons.append("tui_empty_composer")
    else:
        state, confidence = "unknown", "low"
        reasons.append("idle_not_proven")

    input_safe = state in {"idle", "background"} and input_state == "empty"
    work_active = (
        state in {"busy", "background"}
        or tui_busy
        or tui_background
        or foreground
        or process_background
        or hook_background
    )
    attention_required = state in {
        "waiting_choice",
        "input_pending",
        "queued_input",
        "unknown",
    }
    if state == "idle":
        gate = "accept"
    elif state == "background" and input_safe:
        gate = "defer"
    else:
        gate = "refuse"

    digest = hashlib.sha256(viewport.encode("utf-8", errors="replace")).hexdigest()[:16]
    hook_out: dict[str, Any] = {"available": hook is not None}
    if hook_ignored_reason:
        hook_out["ignored_reason"] = hook_ignored_reason
    if hook:
        hook_out.update(hook)
    return {
        "schema_version": SCHEMA_VERSION,
        "observed_at": now_iso(),
        "name": name,
        "screen_id": screen_id,
        "lifecycle": {"state": "running" if claude_pid else "degraded"},
        "state": state,
        "confidence": confidence,
        "attention_required": attention_required,
        "work_active": work_active,
        "input_safe": input_safe,
        "reason_codes": reasons,
        "command_gate": {"decision": gate, "reasons": reasons},
        "screen": {"capture_ok": True, "rows": ui["rows"], "digest": digest},
        "claude": {"pid": claude_pid},
        "tui": {
            "choice": choice,
            "input": ui["input"],
            "busy": ui["busy"],
            "background": ui["background"],
        },
        "processes": processes,
        "hook": hook_out,
    }


def dead_status(name: str) -> dict[str, Any]:
    reasons = ["screen_session_not_found"]
    return {
        "schema_version": SCHEMA_VERSION,
        "observed_at": now_iso(),
        "name": name,
        "screen_id": None,
        "lifecycle": {"state": "gone"},
        "state": "dead",
        "confidence": "high",
        "attention_required": True,
        "work_active": False,
        "input_safe": False,
        "reason_codes": reasons,
        "command_gate": {"decision": "refuse", "reasons": reasons},
        "screen": {"capture_ok": False, "rows": 0, "digest": None},
        "claude": {"pid": None},
        "tui": {
            "choice": None,
            "input": {"state": "unknown", "preview": "", "characters": None},
            "busy": {"active": False, "marker": None, "kind": None},
        },
        "processes": {"foreground": [], "background": []},
        "hook": {"available": False},
    }


def unavailable_status(name: str, screen_id: str, reason: str) -> dict[str, Any]:
    result = dead_status(name)
    reasons = [reason]
    result.update(
        {
            "screen_id": screen_id,
            "lifecycle": {"state": "degraded"},
            "state": "unknown",
            "confidence": "low",
            "reason_codes": reasons,
            "command_gate": {"decision": "refuse", "reasons": reasons},
        }
    )
    return result


def agy_status(name, screen_id, viewport, pid):
    result = unavailable_status(name, screen_id, "agy_unrecognized_viewport")
    state, draft = agy_viewport(viewport)
    if not pid:
        state, draft = "unknown", ""
    reason = {
        "idle": "agy_empty_composer",
        "input_pending": "agy_nonempty_composer",
        "busy": "agy_generating",
        "unknown": "agy_unrecognized_viewport" if pid else "agy_process_not_found",
    }[state]
    result.update(
        lifecycle={"state": "running" if pid else "degraded"},
        state=state,
        confidence="low" if state == "unknown" else "high",
        attention_required=state in {"unknown", "input_pending"},
        work_active=state == "busy",
        input_safe=state == "idle",
        reason_codes=[reason],
        command_gate={
            "decision": {"idle": "accept", "busy": "defer"}.get(state, "refuse"),
            "reasons": [reason],
        },
        screen={
            "capture_ok": True,
            "rows": len(clean_lines(viewport)),
            "digest": hashlib.sha256(viewport.encode()).hexdigest()[:16],
        },
    )
    result["tui"]["input"] = {
        "state": {"idle": "empty", "input_pending": "draft"}.get(state, "unknown"),
        "preview": draft[:200],
        "characters": len(draft) if state in {"idle", "input_pending"} else None,
    }
    if state == "busy":
        result["tui"]["busy"] = {"active": True, "marker": "Generating...", "kind": "spinner"}
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Classify one wk screen viewport")
    parser.add_argument("--capture")
    parser.add_argument("--name")
    parser.add_argument("--screen-id")
    parser.add_argument("--claude-pid", type=int)
    parser.add_argument("--agent", choices=["claude", "agy"], default="claude")
    parser.add_argument("--agy-pid", type=int)
    parser.add_argument("--agy-state", action="store_true")
    parser.add_argument("--hook-state")
    parser.add_argument("--session-id")
    parser.add_argument("--launch-id")
    parser.add_argument("--dead", action="store_true")
    parser.add_argument("--capture-failed", action="store_true")
    parser.add_argument("--tui-busy", action="store_true")
    parser.add_argument("--tui-choice-text", action="store_true")
    parser.add_argument("--tui-input-state", action="store_true")
    parser.add_argument("--tui-input-preview", action="store_true")
    parser.add_argument("--tui-input-compare", action="store_true")
    parser.add_argument("--tui-focus", action="store_true")
    parser.add_argument("--tui-select", action="store_true")
    parser.add_argument("--tui-trust", action="store_true")
    parser.add_argument("--tui-onboarding", action="store_true")
    parser.add_argument("--pretty", action="store_true")
    args = parser.parse_args(argv)

    if args.agy_state:
        if not args.capture:
            parser.error("--capture is required for agy viewports")
        try:
            viewport = Path(args.capture).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return 2
        print(agy_viewport(viewport)[0])
        return 0
    if any(value for key, value in vars(args).items() if key.startswith("tui_")):
        if not args.capture:
            parser.error("--capture is required for TUI-only queries")
        try:
            viewport = Path(args.capture).read_text(encoding="utf-8", errors="replace")
        except OSError:
            # TUI-only callers use 0=matched, 1=clean, 2=observation error.
            # Keeping errors distinct prevents sc cmd/archive from failing open.
            return 2
        if args.tui_input_compare:
            print(compare_input(
                clean_lines(viewport),
                os.environ.get("WK_EXPECTED_INPUT", ""),
                os.environ.get("WK_OWN_PASTE", ""),
                bool(os.environ.get("WK_PASTE_RECORD")),
            ))
            return 0
        for wanted, judge in (
            (args.tui_focus, key_focus), (args.tui_select, select_state), (args.tui_trust, trust_state),
            (args.tui_onboarding, onboarding_state)
        ):
            if wanted:
                print(judge(clean_lines(viewport)))
                return 0
        ui = parse_viewport(viewport)
        if args.tui_busy:
            return 0 if ui["busy"]["active"] else 1
        if args.tui_input_state:
            print(ui["input"]["state"])
            return 0
        if args.tui_input_preview:
            # wk_confirm_draft_is_suggestion (bin/wk) needs the raw composer text,
            # not just its empty/draft/queued classification, to compare before/after
            # a one-character probe keystroke.
            print(ui["input"].get("preview", ""))
            return 0
        choice = ui["choice"]
        if not choice:
            return 1
        if choice.get("prompt"):
            print(choice["prompt"])
        for option in choice.get("options", []):
            checked = option.get("checked")
            mark = "[x] " if checked is True else "[ ] " if checked is False else ""
            print(f"{option.get('number')}. {mark}{option.get('label', '')}")
        if choice.get("footer"):
            print(choice["footer"])
        return 0
    if not args.name:
        parser.error("--name is required")
    if args.dead:
        result = dead_status(args.name)
    elif args.capture_failed:
        result = unavailable_status(
            args.name,
            args.screen_id or "",
            "screen_capture_failed",
        )
    else:
        if not args.capture or not args.screen_id:
            parser.error("--capture and --screen-id are required unless --dead is used")
        try:
            viewport = Path(args.capture).read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            print(f"sc status: capture read failed: {error}", file=sys.stderr)
            return 2
        if args.agent == "agy":
            result = agy_status(args.name, args.screen_id, viewport, args.agy_pid)
        else:
            result = classify_status(
                name=args.name,
                screen_id=args.screen_id,
                claude_pid=args.claude_pid,
                viewport=viewport,
                processes=process_signals(args.claude_pid),
                hook=read_hook_state(args.hook_state),
                expected_session_id=args.session_id,
                expected_launch_id=args.launch_id,
            )
    if args.agent == "agy":
        result.pop("claude")
        result.update(agent="agy", agy={"pid": args.agy_pid}, session_id=args.session_id)
    print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

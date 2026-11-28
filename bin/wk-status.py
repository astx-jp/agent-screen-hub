#!/usr/bin/env python3
"""Read-only screen state classifier for Claude Code and Antigravity CLI.

The parser intentionally consumes one *visible viewport* capture.  Scrollback is
useful for diagnostics, but it is unsafe as a state source because it contains
dialogs and spinners that have already been resolved.
"""

from __future__ import annotations

import argparse
import datetime as dt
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
    # Claude Code's empty composer begins with U+00A0 after `❯`.  Treat it as
    # ordinary spacing before every parser sees the viewport; screen versions
    # and Python's unicode whitespace handling must not change an empty prompt
    # into a draft.
    return [
        ANSI_CSI_RE.sub("", line).replace("\u00a0", " ").rstrip("\r")
        for line in text.splitlines()
    ]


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


def parse_choice(lines: list[str]) -> dict[str, Any] | None:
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

    numbered: list[tuple[int, re.Match[str]]] = []
    checkbox: list[tuple[int, re.Match[str]]] = []
    submit_indexes: list[int] = []
    for index, line in enumerate(lines):
        match = NUMBERED_OPTION_RE.match(line)
        if match:
            numbered.append((index, match))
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

    selected_rows = [(index, match) for index, match in numbered if match.group("cursor")]
    if not selected_rows:
        return None
    selected_index, selected_match = selected_rows[-1]
    local_numbered = [
        (index, match)
        for index, match in numbered
        if abs(selected_index - index) <= 16
    ]
    if len(local_numbered) < 2:
        return None
    first = local_numbered[0][0]
    footer_indexes, footer = _interaction_footer(lines, first)
    # A Markdown numbered list can occur in normal output.  Require the TUI cursor,
    # sibling options, and an interaction footer in the same visible region.
    if not footer_indexes or max(footer_indexes) < selected_rows[0][0]:
        return None
    if max(footer_indexes) - selected_index > 16:
        return None
    options = [
        {
            "number": int(match.group("number")),
            "label": match.group("label").strip(),
        }
        for _, match in local_numbered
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
        "selected": int(selected_match.group("number")),
        "footer": footer,
    }


def parse_input(lines: list[str]) -> dict[str, Any]:
    for index in range(len(lines) - 1, -1, -1):
        match = re.match(r"^\s*[❯>](.*)$", lines[index])
        if not match:
            continue
        content_after_cursor = match.group(1)
        if re.match(r"^\s*[0-9]{1,2}\.\s", content_after_cursor):
            continue
        if re.match(r"^\s*(?:Submit|送信|確定)\s*$", content_after_cursor, re.I):
            continue
        before = next(
            (pos for pos in range(index - 1, max(-1, index - 4), -1) if is_border(lines[pos])),
            None,
        )
        after = next(
            (
                pos
                for pos in range(index + 1, min(len(lines), index + 2 + COMPOSER_BODY_MAX_LINES))
                if is_border(lines[pos])
            ),
            None,
        )
        if before is None or after is None:
            continue
        first = re.sub(r"^\s*[❯>]\s?", "", lines[index], count=1).strip()
        parts = [first]
        parts.extend(
            line.strip()
            for line in lines[index + 1 : after]
            if not BORDER_DEBRIS_RE.match(line)
        )
        actual = " ".join(part for part in parts if part).strip()
        normalized = " ".join(actual.split())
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
    return {"state": "unknown", "preview": "", "characters": None}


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
    if args.tui_busy or args.tui_choice_text or args.tui_input_state or args.tui_input_preview:
        if not args.capture:
            parser.error("--capture is required for TUI-only queries")
        try:
            viewport = Path(args.capture).read_text(encoding="utf-8", errors="replace")
        except OSError:
            # TUI-only callers use 0=matched, 1=clean, 2=observation error.
            # Keeping errors distinct prevents sc cmd/archive from failing open.
            return 2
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

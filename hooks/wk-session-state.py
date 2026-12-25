#!/usr/bin/env python3
"""Persist a tiny, atomic Claude Code lifecycle snapshot for ``wk status``.

This hook is observational: it never approves a tool, changes hook output, or
blocks Claude Code.  Any malformed input is ignored with exit status zero so a
monitoring failure cannot stop the agent session itself.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
from typing import Any


SCHEMA_VERSION = 1
MAX_STRING = 4000
MAX_LIST = 50


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def bounded(value: Any, depth: int = 0) -> Any:
    if depth > 6:
        return "[truncated]"
    if isinstance(value, str):
        return value[:MAX_STRING]
    if isinstance(value, list):
        return [bounded(item, depth + 1) for item in value[:MAX_LIST]]
    if isinstance(value, dict):
        return {
            str(key)[:200]: bounded(item, depth + 1)
            for key, item in list(value.items())[:MAX_LIST]
        }
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:MAX_STRING]


def transition(payload: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any] | None:
    event = payload.get("hook_event_name")
    tool_name = payload.get("tool_name")
    phase: str | None = None
    interaction: dict[str, Any] | None = None

    if event == "SessionStart":
        phase = "starting"
    elif event in {"UserPromptSubmit", "PreCompact"}:
        phase = "busy"
    elif event == "PreToolUse":
        if tool_name == "AskUserQuestion":
            phase = "waiting_choice"
            interaction = {
                "type": "ask_user_question",
                "tool_use_id": payload.get("tool_use_id"),
                "questions": bounded((payload.get("tool_input") or {}).get("questions", [])),
            }
        elif tool_name == "ExitPlanMode":
            phase = "waiting_permission"
            interaction = {
                "type": "plan_approval",
                "tool_use_id": payload.get("tool_use_id"),
                "tool_input": bounded(payload.get("tool_input", {})),
            }
        else:
            phase = "busy"
    elif event in {"PostToolUse", "PostToolUseFailure"}:
        phase = "busy"
    elif event == "PermissionDenied":
        # Auto-mode denial returns control to the agent loop; it is no longer a
        # user-facing permission wait.
        phase = "busy"
    elif event == "PermissionRequest":
        phase = "waiting_permission"
        interaction = {
            "type": "permission",
            "tool_name": tool_name,
            "tool_use_id": payload.get("tool_use_id"),
            "tool_input": bounded(payload.get("tool_input", {})),
            "permission_suggestions": bounded(payload.get("permission_suggestions", [])),
        }
    elif event == "Elicitation":
        phase = "waiting_input"
        interaction = {
            "type": "elicitation",
            "mcp_server_name": payload.get("mcp_server_name"),
            "message": bounded(payload.get("message", "")),
            "requested_schema": bounded(payload.get("requested_schema", {})),
        }
    elif event == "ElicitationResult":
        phase = "busy"
    elif event == "Stop":
        tasks = payload.get("background_tasks")
        crons = payload.get("session_crons")
        if not isinstance(tasks, list) or not isinstance(crons, list):
            phase = "unknown"
        else:
            if tasks or crons:
                phase = "background"
            else:
                phase = "idle"
    elif event == "StopFailure":
        phase = "error"
    elif event == "SessionEnd":
        # /clear は同じプロセスのまま会話を空にする(直後に SessionStart source=clear が来る)。
        # プロセスは継続しているので ended にせず、状態を変えない。
        if payload.get("reason") == "clear":
            return None
        phase = "ended"
    elif event == "Notification":
        notification = payload.get("notification_type")
        if notification == "permission_prompt":
            phase = "waiting_permission"
            interaction = {"type": "permission_notification"}
        elif notification == "elicitation_dialog":
            phase = "waiting_input"
            interaction = {"type": "elicitation_notification"}
        elif notification == "idle_prompt":
            if previous.get("background_tasks") or previous.get("session_crons"):
                phase = "background"
            else:
                phase = "idle"
        else:
            return None
    else:
        return None

    state = dict(previous)
    state.update(
        {
            "schema_version": SCHEMA_VERSION,
            "wk_session_name": os.environ.get("WK_SESSION_NAME", ""),
            "launch_id": os.environ.get("WK_LAUNCH_ID", ""),
            "session_id": payload.get("session_id"),
            "phase": phase,
            "event": event,
            "observed_at": now_iso(),
            "cwd": bounded(payload.get("cwd", "")),
        }
    )
    if interaction is not None:
        state["interaction"] = interaction
    elif phase in {"busy", "idle", "background", "error", "ended"}:
        state.pop("interaction", None)
    if event == "Stop":
        state["background_tasks"] = bounded(payload.get("background_tasks"))
        state["session_crons"] = bounded(payload.get("session_crons"))
    elif event == "SessionStart":
        state.pop("background_tasks", None)
        state.pop("session_crons", None)
    if event == "StopFailure":
        state["error"] = bounded(payload.get("error", payload.get("last_assistant_message", "")))
    return state


def _verify_owned_fd(
    fd: int, *, kind: str, label: str, expected_mode: int | None = None
) -> os.stat_result:
    """Verify an already-open private directory or regular file by descriptor."""
    metadata = os.fstat(fd)
    is_expected_kind = stat.S_ISDIR(metadata.st_mode) if kind == "directory" else stat.S_ISREG(metadata.st_mode)
    if not is_expected_kind:
        raise PermissionError(f"{label} is not a {kind}")
    if metadata.st_uid != os.geteuid():
        raise PermissionError(f"{label} is not owned by the executing user")
    if expected_mode is not None and stat.S_IMODE(metadata.st_mode) != expected_mode:
        raise PermissionError(f"{label} has unexpected permissions")
    return metadata


def _require_safe_dir_fd_support() -> None:
    """Refuse collection rather than resolving an unsafe fallback pathname."""
    if (
        not getattr(os, "O_NOFOLLOW", 0)
        or os.open not in os.supports_dir_fd
        or os.mkdir not in os.supports_dir_fd
        or os.rename not in os.supports_dir_fd
    ):
        raise OSError("safe dir_fd operations are unavailable")


def _validate_component(component: str, *, label: str) -> None:
    if (
        not component
        or component in {".", ".."}
        or os.sep in component
        or (os.altsep is not None and os.altsep in component)
    ):
        raise ValueError(f"invalid {label} component")


def _open_private_state_base(state_dir: Path, *, create: bool) -> int:
    """Establish the configured state base once, then bind it to an FD.

    The configured base is the sole pathname trust boundary.  All session
    components below it are resolved with openat-style descriptor chaining.
    """
    _require_safe_dir_fd_support()
    if create:
        state_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory_fd = os.open(state_dir, flags)
    try:
        _verify_owned_fd(directory_fd, kind="directory", label=f"state base: {state_dir}")
        # mkdir's mode is filtered by umask and does not tighten an existing path.
        os.fchmod(directory_fd, 0o700)
        _verify_owned_fd(
            directory_fd,
            kind="directory",
            label=f"state base: {state_dir}",
            expected_mode=0o700,
        )
    except Exception:
        os.close(directory_fd)
        raise
    return directory_fd


def _open_private_child_dir(parent_fd: int, name: str, *, create: bool) -> int:
    """Open one session path component relative to a verified parent FD."""
    _validate_component(name, label="state directory")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        directory_fd = os.open(name, flags, dir_fd=parent_fd)
    except FileNotFoundError:
        if not create:
            raise
        try:
            os.mkdir(name, 0o700, dir_fd=parent_fd)
        except FileExistsError:
            # A concurrent creator is safe only if the subsequently opened
            # inode passes the descriptor checks below.
            pass
        directory_fd = os.open(name, flags, dir_fd=parent_fd)
    try:
        _verify_owned_fd(directory_fd, kind="directory", label=f"state directory: {name}")
        os.fchmod(directory_fd, 0o700)
        _verify_owned_fd(
            directory_fd,
            kind="directory",
            label=f"state directory: {name}",
            expected_mode=0o700,
        )
    except Exception:
        os.close(directory_fd)
        raise
    return directory_fd


def _open_private_state_dir(state_dir: Path) -> int:
    """Compatibility wrapper for opening the configured state base."""
    return _open_private_state_base(state_dir, create=True)


def _open_session_state_dir(state_file: Path, *, create: bool) -> int:
    """Open ``<state-base>/<session>/`` through a verified FD chain."""
    session_dir = state_file.parent
    state_base = session_dir.parent
    _validate_component(session_dir.name, label="session")
    _validate_component(state_file.name, label="state file")
    base_fd = _open_private_state_base(state_base, create=create)
    try:
        return _open_private_child_dir(base_fd, session_dir.name, create=create)
    finally:
        os.close(base_fd)


def ensure_private_state_dir(state_dir: Path) -> None:
    """Compatibility wrapper that checks the directory through an open FD."""
    directory_fd = _open_private_state_dir(state_dir)
    os.close(directory_fd)


def _open_private_file(directory_fd: int, name: str, flags: int) -> int:
    _validate_component(name, label="state file")
    file_fd = os.open(
        name,
        flags | os.O_NOFOLLOW,
        0o600,
        dir_fd=directory_fd,
    )
    try:
        _verify_owned_fd(
            file_fd,
            kind="file",
            label=f"state file: {name}",
        )
        # Tighten the exact opened inode, never a pathname which may be swapped.
        os.fchmod(file_fd, 0o600)
        _verify_owned_fd(file_fd, kind="file", label=f"state file: {name}")
    except Exception:
        os.close(file_fd)
        raise
    return file_fd


def _read_previous_state(directory_fd: int, name: str) -> dict[str, Any]:
    try:
        state_fd = _open_private_file(directory_fd, name, os.O_RDONLY)
    except FileNotFoundError:
        return {}
    try:
        with os.fdopen(state_fd, "r", encoding="utf-8") as state_handle:
            loaded = json.load(state_handle)
        if (
            isinstance(loaded, dict)
            and loaded.get("launch_id") == os.environ.get("WK_LAUNCH_ID", "")
        ):
            return loaded
    except (OSError, ValueError, TypeError):
        pass
    return {}


def _write_state_atomically(directory_fd: int, name: str, state: dict[str, Any]) -> None:
    temporary_name = f".{name}.{secrets.token_hex(16)}.tmp"
    temporary_fd = _open_private_file(
        directory_fd,
        temporary_name,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
    )
    try:
        with os.fdopen(temporary_fd, "w", encoding="utf-8") as temporary_handle:
            json.dump(state, temporary_handle, ensure_ascii=False, separators=(",", ":"))
            temporary_handle.write("\n")
            temporary_handle.flush()
            os.fsync(temporary_handle.fileno())
        os.rename(
            temporary_name,
            name,
            src_dir_fd=directory_fd,
            dst_dir_fd=directory_fd,
        )
    except Exception:
        try:
            os.unlink(temporary_name, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
        raise


def current_notification_name() -> str:
    """Resolve the live screen by its inherited PID, including after rename."""
    sty = os.environ.get("STY", "")
    if not sty:
        return ""
    match = re.fullmatch(r"([0-9]+)\..+", sty)
    if not match:
        return ""
    try:
        result = subprocess.run(
            [os.environ.get("WK_SCREEN") or "screen", "-ls"],
            capture_output=True, text=True, timeout=2, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    names = re.findall(r"(?m)^\s*" + re.escape(match.group(1)) + r"\.(?:wk-|rc-)([A-Za-z0-9._-]+)\s", result.stdout)
    return names[0] if len(names) == 1 else ""


def notify_wait(phase: str) -> None:
    name = current_notification_name()
    if name:
        subprocess.run(
            ["/bin/bash", str(Path(__file__).resolve().parent.parent / "bin/wk-notify-event.sh"),
             f"{name}: {phase} — sc attach {name}"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            check=False,
        )


def update_state(payload: dict[str, Any], state_file: Path) -> None:
    # Hooks for subagents share the project settings.  They must not overwrite the
    # main screen session's state.
    if payload.get("agent_id"):
        return
    directory_fd = _open_session_state_dir(state_file, create=True)
    try:
        lock_fd = _open_private_file(
            directory_fd,
            state_file.name + ".lock",
            os.O_RDWR | os.O_CREAT,
        )
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            previous = _read_previous_state(directory_fd, state_file.name)
            state = transition(payload, previous)
            if state is not None:
                _write_state_atomically(directory_fd, state_file.name, state)
                if (state.get("phase") in {"waiting_choice", "waiting_permission", "waiting_input"}
                        and state.get("phase") != previous.get("phase")
                        # AskUserQuestion also raises these events for the same wait.
                        and not (previous.get("phase") == "waiting_choice"
                                 and (payload.get("tool_name") == "AskUserQuestion"
                                      or payload.get("notification_type") == "permission_prompt"))
                        and state.get("wk_session_name")):
                    try:
                        subprocess.Popen([sys.executable, str(Path(__file__).resolve()),
                                          "--notify-wait", state["phase"]],
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, start_new_session=True)
                    except OSError:
                        pass
        finally:
            os.close(lock_fd)
    finally:
        os.close(directory_fd)


def record_lineage(payload: dict) -> None:
    """Record {this session: the wk caller} for rm_f_session_scope_guard.py.

    wk passes the caller's session id as WK_PARENT_SESSION_ID. The hook payload is the only
    place that knows this session's own id before wk's sid ledger is settled (the transcript
    file appears only at the first prompt), so the record is made here.
    """
    if payload.get("hook_event_name") not in ("SessionStart", "UserPromptSubmit"):
        return
    parent = os.environ.get("WK_PARENT_SESSION_ID", "")
    child = payload.get("session_id")
    root = os.environ.get("WK_INSTALL_ROOT") or os.environ.get("WK_ROOT")
    if not parent or not isinstance(child, str) or not root:
        return
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("wk_scratch", Path(root) / "bin" / "wk_scratch.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.lineage_record(child, parent)
    except Exception as error:
        print(f"wk-session-state: lineage record failed: {error}", file=sys.stderr)


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--notify-wait":
        try:
            notify_wait(sys.argv[2])
        except OSError:
            pass
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--ensure-state-file":
        try:
            directory_fd = _open_session_state_dir(Path(sys.argv[2]), create=True)
        except (OSError, PermissionError, ValueError) as error:
            print(f"wk-session-state: {error}", file=sys.stderr)
            return 1
        else:
            os.close(directory_fd)
            return 0
    state_path = os.environ.get("WK_STATE_FILE")
    if not state_path:
        return 0
    try:
        payload = json.load(__import__("sys").stdin)
        if isinstance(payload, dict):
            update_state(payload, Path(state_path))
            record_lineage(payload)
    except PermissionError as error:
        print(f"wk-session-state: {error}", file=sys.stderr)
        return 0
    except Exception:
        # State collection must never interfere with Claude Code itself.
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

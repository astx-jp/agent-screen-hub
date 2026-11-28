#!/usr/bin/env python3
"""Tests for the non-blocking Claude Code lifecycle state hook."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import importlib.util


ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "hooks" / "wk-session-state.py"
SPEC = importlib.util.spec_from_file_location("wk_session_state", HOOK)
assert SPEC and SPEC.loader
wk_session_state = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wk_session_state)


class StateHookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tempdir.name) / "status"
        self.session_dir = self.state_dir / "project-b-1"
        self.state_file = self.session_dir / "state.json"
        self.env = os.environ.copy()
        self.env.update(
            {
                "WK_SESSION_NAME": "project-b-1",
                "WK_LAUNCH_ID": "launch-one",
                "WK_STATE_FILE": str(self.state_file),
            }
        )

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def event(self, name: str, **fields):
        payload = {
            "hook_event_name": name,
            "session_id": "session-one",
            "cwd": "/tmp/project",
            **fields,
        }
        result = subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=self.env,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("", result.stdout)
        return json.loads(self.state_file.read_text(encoding="utf-8"))

    def test_lineage_recorded_on_session_start(self) -> None:
        parent = "33333333-3333-4333-8333-333333333333"
        child = "22222222-2222-4222-8222-222222222222"
        ledger = Path(self.tempdir.name) / "lineage.json"
        self.env.update({"WK_PARENT_SESSION_ID": parent, "WK_ROOT": str(ROOT),
                         "WK_LINEAGE_FILE": str(ledger)})
        self.event("PreToolUse", session_id=child, tool_name="Bash")
        self.assertFalse(ledger.exists())  # only SessionStart / UserPromptSubmit record
        self.event("SessionStart", session_id=child, source="startup")
        self.assertEqual({child: parent}, json.loads(ledger.read_text(encoding="utf-8")))

    def test_lineage_skipped_without_parent(self) -> None:
        ledger = Path(self.tempdir.name) / "lineage.json"
        self.env.pop("WK_PARENT_SESSION_ID", None)
        self.env.update({"WK_ROOT": str(ROOT), "WK_LINEAGE_FILE": str(ledger)})
        self.event("SessionStart", session_id="22222222-2222-4222-8222-222222222222", source="startup")
        self.assertFalse(ledger.exists())

    def test_turn_lifecycle(self) -> None:
        self.assertEqual("starting", self.event("SessionStart", source="startup")["phase"])
        self.assertEqual("busy", self.event("UserPromptSubmit", prompt="do work")["phase"])
        state = self.event("Stop", background_tasks=[], session_crons=[])
        self.assertEqual("idle", state["phase"])

    def test_session_end_clear_keeps_process_phase_then_restarts(self) -> None:
        self.event("SessionStart", source="startup")
        idle = self.event("Stop", background_tasks=[], session_crons=[])
        # /clear: プロセスは継続するので ended にならず、状態は変わらない。
        after_clear = self.event("SessionEnd", reason="clear")
        self.assertEqual(idle, after_clear)
        self.assertEqual("idle", after_clear["phase"])
        # 直後の SessionStart(source=clear) で starting に戻る。
        restarted = self.event("SessionStart", source="clear")
        self.assertEqual("starting", restarted["phase"])
        self.assertEqual("SessionStart", restarted["event"])

    def test_session_end_other_reasons_are_ended(self) -> None:
        for reason in ("resume", "logout", "prompt_input_exit", "other", None):
            with self.subTest(reason=reason):
                self.event("SessionStart", source="startup")
                fields = {} if reason is None else {"reason": reason}
                state = self.event("SessionEnd", **fields)
                self.assertEqual("ended", state["phase"])
                self.assertEqual("SessionEnd", state["event"])

    def test_ask_user_question_wait_is_structured(self) -> None:
        state = self.event(
            "PreToolUse",
            tool_name="AskUserQuestion",
            tool_use_id="tool-1",
            tool_input={
                "questions": [
                    {
                        "question": "Deploy where?",
                        "options": [
                            {"label": "Staging", "description": "Safe"},
                            {"label": "Production", "description": "Live"},
                        ],
                    }
                ]
            },
        )
        self.assertEqual("waiting_choice", state["phase"])
        self.assertEqual("Deploy where?", state["interaction"]["questions"][0]["question"])
        self.assertEqual(
            "busy",
            self.event("PostToolUse", tool_name="AskUserQuestion", tool_use_id="tool-1")["phase"],
        )

    def test_permission_request_wait(self) -> None:
        state = self.event(
            "PermissionRequest",
            tool_name="Bash",
            tool_use_id="tool-2",
            tool_input={"command": "ffmpeg -i input output"},
        )
        self.assertEqual("waiting_permission", state["phase"])
        self.assertEqual("Bash", state["interaction"]["tool_name"])
        resolved = self.event(
            "PostToolUseFailure",
            tool_name="Bash",
            tool_use_id="tool-2",
            error="denied",
        )
        self.assertEqual("busy", resolved["phase"])
        self.assertNotIn("interaction", resolved)
        denied = self.event(
            "PermissionDenied",
            tool_name="Bash",
            tool_use_id="tool-3",
        )
        self.assertEqual("busy", denied["phase"])

    def test_stop_distinguishes_registered_background_work(self) -> None:
        task = {
            "id": "task-1",
            "type": "shell",
            "status": "running",
            "description": "encode",
            "command": "ffmpeg -i input output",
        }
        state = self.event("Stop", background_tasks=[task], session_crons=[])
        self.assertEqual("background", state["phase"])
        self.assertEqual("task-1", state["background_tasks"][0]["id"])

        cron_state = self.event(
            "Stop",
            background_tasks=[],
            session_crons=[{"id": "cron-1", "status": "scheduled"}],
        )
        self.assertEqual("background", cron_state["phase"])
        self.assertEqual("cron-1", cron_state["session_crons"][0]["id"])

    def test_stop_without_background_fields_is_unknown(self) -> None:
        self.assertEqual("unknown", self.event("Stop")["phase"])
        self.assertEqual(
            "unknown",
            self.event("Stop", background_tasks={}, session_crons=[])["phase"],
        )

    def test_subagent_event_does_not_overwrite_parent_state(self) -> None:
        before = self.event("UserPromptSubmit", prompt="parent work")
        after = self.event(
            "PreToolUse",
            agent_id="subagent-1",
            tool_name="AskUserQuestion",
            tool_use_id="sub-tool",
            tool_input={"questions": []},
        )
        self.assertEqual(before, after)

    def test_state_identity_and_permissions(self) -> None:
        state = self.event("SessionStart", source="resume")
        self.assertEqual("project-b-1", state["wk_session_name"])
        self.assertEqual("launch-one", state["launch_id"])
        self.assertEqual("session-one", state["session_id"])
        self.assertEqual(0o600, self.state_file.stat().st_mode & 0o777)
        self.assertEqual(0o700, self.state_dir.stat().st_mode & 0o777)
        self.assertEqual(0o700, self.session_dir.stat().st_mode & 0o777)

    def test_foreign_owned_state_directory_is_rejected(self) -> None:
        self.state_dir.mkdir()
        foreign_uid = self.state_dir.stat().st_uid + 1
        with mock.patch.object(wk_session_state.os, "geteuid", return_value=foreign_uid):
            with self.assertRaises(PermissionError):
                wk_session_state.ensure_private_state_dir(self.state_dir)

    def test_directory_path_swap_after_fd_verification_cannot_redirect_state(self) -> None:
        """All lock, read, and replace operations stay bound to the session FD."""
        self.state_dir.mkdir()
        displaced = self.state_dir.with_name("verified-directory")
        attacker_dir = Path(self.tempdir.name) / "attacker-directory"
        attacker_dir.mkdir()
        original_flock = wk_session_state.fcntl.flock
        swapped = False

        def swap_path_after_directory_open(fd, operation):
            nonlocal swapped
            if not swapped:
                swapped = True
                self.state_dir.rename(displaced)
                self.state_dir.symlink_to(attacker_dir, target_is_directory=True)
            return original_flock(fd, operation)

        payload = {
            "hook_event_name": "SessionStart",
            "session_id": "session-one",
            "cwd": "/tmp/project",
        }
        with mock.patch.dict(os.environ, self.env), mock.patch.object(
            wk_session_state.fcntl, "flock", side_effect=swap_path_after_directory_open
        ):
            wk_session_state.update_state(payload, self.state_file)

        self.assertTrue(swapped)
        self.assertTrue((displaced / self.session_dir.name / self.state_file.name).is_file())
        self.assertFalse((attacker_dir / self.session_dir.name / self.state_file.name).exists())

    def test_replaced_session_component_is_rejected_before_write(self) -> None:
        """An attacker cannot replace a session directory below the trusted base."""
        self.state_dir.mkdir(mode=0o700)
        self.session_dir.mkdir(mode=0o700)
        attacker_dir = Path(self.tempdir.name) / "attacker-directory"
        attacker_dir.mkdir(mode=0o700)
        displaced = self.state_dir / "verified-session"
        self.session_dir.rename(displaced)
        self.session_dir.symlink_to(attacker_dir, target_is_directory=True)
        payload = {
            "hook_event_name": "SessionStart",
            "session_id": "session-one",
            "cwd": "/tmp/project",
        }

        with mock.patch.dict(os.environ, self.env):
            with self.assertRaises(OSError):
                wk_session_state.update_state(payload, self.state_file)

        self.assertFalse((attacker_dir / self.state_file.name).exists())

    def test_additional_settings_wires_every_supported_event(self) -> None:
        settings = json.loads(
            (ROOT / "config" / "wk-state-hooks.json").read_text(encoding="utf-8")
        )
        expected = {
            "SessionStart",
            "UserPromptSubmit",
            "PreToolUse",
            "PostToolUse",
            "PostToolUseFailure",
            "PermissionDenied",
            "PermissionRequest",
            "Elicitation",
            "ElicitationResult",
            "Stop",
            "StopFailure",
            "Notification",
            "PreCompact",
            "SessionEnd",
        }
        self.assertEqual(expected, set(settings["hooks"]))
        for groups in settings["hooks"].values():
            for group in groups:
                for hook in group["hooks"]:
                    self.assertEqual("command", hook["type"])
                    self.assertIn("wk-session-state.py", hook["command"])


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Fixture-based regression tests for the read-only wk status classifier."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import tempfile
import re
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "bin" / "wk-status.py"
SPEC = importlib.util.spec_from_file_location("wk_status", MODULE_PATH)
assert SPEC and SPEC.loader
wk_status = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wk_status)
FIXTURES = ROOT / "tests" / "fixtures" / "status"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class UiParsingTests(unittest.TestCase):
    def test_idle_requires_a_proven_empty_composer(self) -> None:
        ui = wk_status.parse_viewport(fixture("idle.txt"))
        self.assertEqual("empty", ui["input"]["state"])
        self.assertFalse(ui["busy"]["active"])
        self.assertIsNone(ui["choice"])

    def test_nonbreaking_space_after_composer_cursor_is_empty(self) -> None:
        ui = wk_status.parse_viewport("──── test ────\n❯\u00a0\n────────────────\n")
        self.assertEqual("empty", ui["input"]["state"])

    def test_draft_extracts_wrapped_input(self) -> None:
        ui = wk_status.parse_viewport(fixture("draft.txt"))
        self.assertEqual("draft", ui["input"]["state"])
        self.assertIn("remaining files", ui["input"]["preview"])
        self.assertIn("short report", ui["input"]["preview"])
        self.assertTrue(ui["input"]["possible_prompt_suggestion"])

    def test_two_stacked_empty_cursor_lines_resolve_to_empty(self) -> None:
        # 2026-10-02, captured live from this very session (session1's
        # false-busy-wk-1) mid heavy redraw corruption: the composer briefly
        # showed two consecutive bare "❯ " lines before its real closing
        # border, with no debris line between the second "❯" and that border.
        # The backward scan must resolve the bottommost "❯" against the real
        # border two rows down and read it as empty, not as a draft.
        ui = wk_status.parse_viewport(fixture("empty-with-duplicate-cursor-lines.txt"))
        self.assertEqual("empty", ui["input"]["state"])

    def test_stray_single_dash_debris_below_an_empty_composer_is_not_a_draft(self) -> None:
        # 2026-10-02, captured live from a real wkdev-* session: the composer had
        # just collapsed from a wrapped draft back to empty, and a stray single
        # "─" (too short to match the real closing border) was left on the row
        # below "❯ " for at least one hardcopy. `wk clear-draft` depends on this
        # resolving to "empty" to ever report success.
        ui = wk_status.parse_viewport(fixture("draft-stray-border-debris.txt"))
        self.assertEqual("empty", ui["input"]["state"])
        self.assertEqual("", ui["input"]["preview"])

    def test_unrecognized_border_far_below_the_composer_does_not_extend_the_draft(self) -> None:
        # A garbled/unrecognized box-drawing row right after the composer must not
        # let the closing-border search run away and swallow unrelated rows below.
        ui = wk_status.parse_viewport(fixture("draft-garbled-border.txt"))
        self.assertEqual("unknown", ui["input"]["state"])

    def test_draft_at_the_max_wrapped_line_bound_still_finds_its_border(self) -> None:
        # A draft with exactly COMPOSER_BODY_MAX_LINES continuation rows has its
        # closing border one row past that bound; the search must still reach it
        # instead of reporting "unknown" for a perfectly valid maximum-length draft.
        ui = wk_status.parse_viewport(fixture("draft-max-lines-boundary.txt"))
        self.assertEqual("draft", ui["input"]["state"])

    def test_permission_dialog_is_not_idle(self) -> None:
        ui = wk_status.parse_viewport(fixture("permission-choice.txt"))
        self.assertEqual("permission", ui["choice"]["kind"])
        self.assertEqual([1, 2], [item["number"] for item in ui["choice"]["options"]])
        self.assertEqual(1, ui["choice"]["selected"])

    def test_ask_user_question_dialog_is_detected(self) -> None:
        ui = wk_status.parse_viewport(fixture("ask-choice.txt"))
        self.assertEqual("choice", ui["choice"]["kind"])
        self.assertIn("deployment target", ui["choice"]["prompt"])

    def test_feedback_drafts_list_is_a_pending_dialog_not_unknown(self) -> None:
        # 2026-10-02, captured live from session-inv-6408: /exit left this list open
        # (its own footer: "Enter to review · d to discard · Esc to close").
        # It has no numbered/checkbox options for the existing detectors to
        # match, so it must be recognized by its own distinct footer/title
        # instead of silently falling through to "no dialog" (which read as
        # "unknown" with no dialog detected and command_gate wrongly open).
        # wk must never send "d" (discard) itself; this only needs to make the
        # dialog visible as a pending choice so a human decides.
        ui = wk_status.parse_viewport(fixture("feedback-drafts-list.txt"))
        self.assertIsNotNone(ui["choice"])
        self.assertEqual("feedback_drafts", ui["choice"]["kind"])
        self.assertIn("d to discard", ui["choice"]["footer"])

    def test_multiselect_submit_dialog_is_detected(self) -> None:
        ui = wk_status.parse_viewport(fixture("multi-select.txt"))
        self.assertEqual("multi_select", ui["choice"]["kind"])
        self.assertEqual(2, len(ui["choice"]["options"]))

    def test_current_and_legacy_spinners_are_busy(self) -> None:
        for name in ("busy-current.txt", "busy-legacy.txt"):
            with self.subTest(name=name):
                self.assertTrue(wk_status.parse_viewport(fixture(name))["busy"]["active"])

    def test_stale_spinner_above_a_done_marker_is_not_busy(self) -> None:
        # 2026-10-02, session-inv-873: a redraw left "✻ Calculating… (5m 39s · ↓ 21.
        # tokens)" one row above the turn's actual completion line "✻ Cooked for
        # 5m 40s · done 7:04". The completion line is the more recent of the two
        # (it sits lower in the viewport), so it must win.
        ui = wk_status.parse_viewport(fixture("busy-stale-spinner-above-done.txt"))
        self.assertFalse(ui["busy"]["active"])

    def test_spinner_overlaid_on_response_line_is_busy(self) -> None:
        # 2026-10-10 demo-3: the ad spinner text was drawn over the right edge of
        # a response row and clipped mid-paren ("...ons, and performance.… (11m").
        ui = wk_status.parse_viewport(fixture("busy-overlaid-spinner.txt"))
        self.assertTrue(ui["busy"]["active"])

    def test_spinner_below_a_done_marker_is_still_busy(self) -> None:
        # A genuinely new turn can start and show its own spinner after a prior
        # turn's completion line; that spinner is lower (more recent) and must
        # still read as busy.
        ui = wk_status.parse_viewport(fixture("busy-spinner-after-done.txt"))
        self.assertTrue(ui["busy"]["active"])

    def test_spinner_text_outside_the_viewport_tail_is_not_busy(self) -> None:
        ui = wk_status.parse_viewport(fixture("busy-scrollback.txt"))
        self.assertFalse(ui["busy"]["active"])
        self.assertEqual("empty", ui["input"]["state"])

    def test_live_background_agent_activity_is_detected_from_the_viewport_tail(self) -> None:
        ui = wk_status.parse_viewport(fixture("background-agent-active.txt"))
        self.assertTrue(ui["background"]["active"])
        self.assertEqual("agent_row", ui["background"]["kind"])

    def test_finished_background_agent_is_not_active(self) -> None:
        self.assertFalse(
            wk_status.parse_viewport(fixture("background-agent-finished.txt"))["background"]["active"]
        )

    def test_background_agent_text_outside_the_viewport_tail_is_not_active(self) -> None:
        self.assertFalse(
            wk_status.parse_viewport(fixture("background-agent-scrollback.txt"))["background"]["active"]
        )

    def test_queued_input_is_distinct_from_a_draft(self) -> None:
        ui = wk_status.parse_viewport(fixture("queued.txt"))
        self.assertEqual("queued", ui["input"]["state"])

    def test_missing_composer_is_unknown_not_idle(self) -> None:
        ui = wk_status.parse_viewport(fixture("unknown.txt"))
        self.assertEqual("unknown", ui["input"]["state"])


class RecordedScreenTests(unittest.TestCase):
    """Real Claude Code 2.1.358 screens (old-*: 2.1.258): who gets the next key, and what is selected."""

    # name: (key_focus, input state, select_state without the digest)
    EXPECTED = {
        "empty-auto": ("composer", "empty", "NONE"),
        "empty-manual": ("composer", "empty", "NONE"),
        "empty-plan": ("composer", "empty", "NONE"),
        "one-line": ("composer", "draft", "NONE"),
        "numbered-line": ("composer", "draft", "NONE"),
        "numbered-quoting-hints": ("composer", "draft", "NONE"),
        "numbered-manual-mode": ("composer", "draft", "NONE"),
        "old-numbered-draft": ("composer", "draft", "NONE"),
        "collapsed-paste": ("composer", "draft", "NONE"),
        "long-text-tail": ("composer", "unknown", "NONE"),
        "sent-numbered": ("composer", "empty", "NONE"),
        "slash-menu": ("composer", "draft", "NONE"),
        "shell-mode": ("composer", "unknown", "NONE"),
        "permission-below-numbered-message": ("dialog", "unknown", "1 4"),
        "permission-option-2": ("dialog", "unknown", "2 4"),
        "next-permission": ("dialog", "unknown", "1 4"),
        "question-below-numbered-message": ("dialog", "unknown", "1 4"),
        "question-option-2": ("dialog", "unknown", "2 4"),
        "old-permission": ("dialog", "unknown", "1 3"),
        "old-ask": ("dialog", "unknown", "1 4"),
        "permission-over-draft": ("dialog", "draft", "DRAFT"),
        "permission-over-numbered-draft": ("dialog", "draft", "DRAFT"),
        "question-over-draft": ("dialog", "draft", "DRAFT"),
        "trust": ("unknown", "unknown", "NONE"),
        "question-scrolled-2": ("dialog", "unknown", "2 2"),
        "question-scrolled-3": ("dialog", "unknown", "3 3"),
        "old-preview-1": ("dialog", "unknown", "1 3"),
        "old-preview-2": ("dialog", "unknown", "2 3"),
    }

    @staticmethod
    def lines(name):
        return wk_status.clean_lines((ROOT / "tests/fixtures/screens" / f"{name}.txt").read_text(encoding="utf-8"))

    def test_recorded_screens(self) -> None:
        for name, expected in self.EXPECTED.items():
            with self.subTest(name=name):
                lines = self.lines(name)
                selection = " ".join(wk_status.select_state(lines).split()[:2])
                self.assertEqual(
                    expected, (wk_status.key_focus(lines), wk_status.parse_input(lines)["state"], selection)
                )

    def test_every_recorded_screen_is_checked(self) -> None:
        self.assertEqual(set(self.EXPECTED), {p.stem for p in (ROOT / "tests/fixtures/screens").glob("*.txt")})

    def test_trust_prompt(self) -> None:
        for name in self.EXPECTED:
            with self.subTest(name=name):
                self.assertEqual("DOWN" if name == "trust" else "NONE", wk_status.trust_state(self.lines(name)))
        trust = self.lines("trust")
        yes = [line.replace("❯ No", "  No").replace("   Yes", " ❯ Yes") for line in trust]
        self.assertEqual("YES", wk_status.trust_state(yes))
        self.assertEqual("NONE", wk_status.trust_state([line.replace("❯", " ") for line in trust]))
        # A conversation that quotes the prompt, before the composer below it is drawn.
        quoted = [line for line in yes if "enter to confirm" not in line]
        self.assertEqual("NONE", wk_status.trust_state(quoted))
        for screen in ("empty-auto", "permission-below-numbered-message", "long-text-tail"):
            with self.subTest(quoted_above=screen):
                self.assertEqual("NONE", wk_status.trust_state([*yes, *self.lines(screen)]))

    def test_onboarding_question(self) -> None:
        question = [" Teach auto mode about your environment?", " Takes about a minute.", ""]
        footer = ["", " Enter to confirm · Esc to cancel"]
        for options, expected in (
            ([" ❯ 1. Yes", "   2. Not now", "   3. Don't show again"], "2"),
            (["   1. Yes", " ❯ 2. Not now", "   3. Don't show again"], "SELECTED"),
            ([" ❯ 1. Yes", "   2. No"], "NONE"),
        ):
            with self.subTest(options=options):
                dialog = [*question, *options, *footer]
                self.assertEqual(expected, wk_status.onboarding_state(dialog))
                self.assertEqual("NONE", wk_status.onboarding_state([*dialog, *self.lines("empty-auto")]))
        # While the composer holds a draft, a digit goes into the draft and not to the options.
        over = [line.replace("青", "Not now") for line in self.lines("question-over-draft")]
        first = next(i for i, line in enumerate(over) if re.match(r"\s*(❯\s*)?1\. ", line))
        over.insert(first, question[0])
        self.assertTrue(wk_status.parse_choice(over)["over_draft"])
        self.assertEqual("NONE", wk_status.onboarding_state(over))

    def test_earlier_trust_prompt(self) -> None:
        question = " Quick safety check: Is this a project you created or one you trust? (Like your"
        for options, expected in (
            ((" ❯ 1. Yes, I trust this folder", "   2. No, exit"), "YES"),
            (("   1. Yes, I trust this folder", " ❯ 2. No, exit"), "UP"),
            ((" ❯ Yes, I trust this folder", "   No, exit"), "YES"),
            ((" ❯ No, exit", "   Yes, I trust this folder"), "DOWN"),
        ):
            with self.subTest(expected=expected):
                lines = [question, " own code)", "", *options, "", " Enter to confirm · Esc to cancel"]
                self.assertEqual(expected, wk_status.trust_state(lines))

    def test_options_come_from_the_dialog_only(self) -> None:
        for name, labels in {
            "question-below-numbered-message": ["赤", "青", "緑", "Type something else"],
            "question-over-draft": ["赤", "青", "Type something else"],
            "old-ask": ["赤", "青", "Type something.", "Chat about this"],
        }.items():
            with self.subTest(name=name):
                choice = wk_status.parse_choice(self.lines(name))
                self.assertEqual(labels, [option["label"] for option in choice["options"]])

    def test_half_drawn_dialog_below_a_numbered_message_is_unreadable(self) -> None:
        for name in ("permission-below-numbered-message", "old-ask"):
            lines = self.lines(name)
            row = max(i for i, line in enumerate(lines) if "❯" in line)
            lines[row] = lines[row].replace("❯", " ")
            with self.subTest(name=name):
                self.assertEqual("UNREADABLE", wk_status.select_state(lines))
                self.assertEqual("unknown", wk_status.key_focus(lines))

    def test_digest_tells_the_next_dialog_from_the_same_one(self) -> None:
        def digest(name):
            return wk_status.select_state(self.lines(name)).split()[2]
        self.assertEqual(digest("question-below-numbered-message"), digest("question-option-2"))
        # Moving the selection scrolls the options or changes the preview beside them.
        self.assertEqual(digest("question-scrolled-3"), digest("question-scrolled-2"))
        self.assertEqual(digest("old-preview-1"), digest("old-preview-2"))
        self.assertNotEqual(digest("permission-below-numbered-message"), digest("next-permission"))

    def test_hint_above_the_composer_needs_a_draft_and_options(self) -> None:
        hint = "  Send or clear your message to answer · ctrl+s to stash"
        options = ["─" * 80, " Do you want to proceed?", "   1. Yes", "   2. No", ""]
        cases = {
            "hint, empty": ([hint], "empty-auto", False),
            "hint, draft": ([hint], "one-line", False),
            "options, empty": ([*options, hint], "empty-auto", False),
            "options, draft": ([*options, hint], "one-line", True),
            "options scrolled past the rule, draft": ([*options[2:], hint], "one-line", True),
        }
        for label, (above, screen, dialog) in cases.items():
            with self.subTest(label):
                lines = self.lines(screen)
                lines = ["⏺ It says:", *above, "", *lines[wk_status.find_composer(lines)[0]:]]
                self.assertEqual(dialog, wk_status.parse_choice(lines) is not None)
                self.assertEqual("dialog" if dialog else "composer", wk_status.key_focus(lines))

    def test_quoted_hint_of_a_dialog_over_a_draft_is_not_a_dialog(self) -> None:
        lines = ["⏺ It says:", "  Send or clear your message to answer · ctrl+s to stash", "  Then answer it."]
        self.assertEqual("composer", wk_status.key_focus(lines + self.lines("empty-auto")[8:]))


class HookStateReadTests(unittest.TestCase):
    def test_directory_path_swap_after_verification_cannot_redirect_state_read(self) -> None:
        """The state file is opened relative to the already-verified directory FD."""
        # Resolve macOS aliases (e.g. /var) before introducing the test symlink.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve(strict=True)
            state_dir = root / "status"
            session_dir = state_dir / "session"
            displaced = root / "verified-status"
            attacker_dir = root / "attacker-status"
            state_dir.mkdir(mode=0o700)
            attacker_dir.mkdir(mode=0o700)
            os.chmod(state_dir, 0o700)
            os.chmod(attacker_dir, 0o700)
            session_dir.mkdir(mode=0o700)
            os.chmod(session_dir, 0o700)
            state_file = session_dir / "state.json"
            state_file.write_text('{"phase":"busy"}\n', encoding="utf-8")
            os.chmod(state_file, 0o600)
            attacker_session = attacker_dir / session_dir.name
            attacker_session.mkdir(mode=0o700)
            attacker_file = attacker_session / state_file.name
            attacker_file.write_text('{"phase":"idle"}\n', encoding="utf-8")
            os.chmod(attacker_file, 0o600)

            original_verify = wk_status._verify_private_state_fd
            swapped = False

            def swap_after_directory_verification(fd, *, kind, label, expected_mode):
                nonlocal swapped
                result = original_verify(
                    fd, kind=kind, label=label, expected_mode=expected_mode
                )
                if kind == "directory" and not swapped:
                    swapped = True
                    state_dir.rename(displaced)
                    state_dir.symlink_to(attacker_dir, target_is_directory=True)
                return result

            with mock.patch.object(
                wk_status,
                "_verify_private_state_fd",
                side_effect=swap_after_directory_verification,
            ):
                state = wk_status.read_hook_state(str(state_file))

            self.assertTrue(swapped)
            self.assertEqual("busy", state["phase"])

    def test_replaced_session_component_is_refused(self) -> None:
        """A replaced directory below the verified base is never traversed."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve(strict=True)
            state_dir = root / "status"
            session_dir = state_dir / "session"
            attacker_dir = root / "attacker"
            state_dir.mkdir(mode=0o700)
            session_dir.mkdir(mode=0o700)
            attacker_dir.mkdir(mode=0o700)
            os.chmod(state_dir, 0o700)
            os.chmod(session_dir, 0o700)
            os.chmod(attacker_dir, 0o700)
            displaced = state_dir / "verified-session"
            session_dir.rename(displaced)
            session_dir.symlink_to(attacker_dir, target_is_directory=True)
            attacker_file = attacker_dir / "state.json"
            attacker_file.write_text('{"phase":"idle"}\n', encoding="utf-8")
            os.chmod(attacker_file, 0o600)

            self.assertIsNone(wk_status.read_hook_state(str(session_dir / "state.json")))


class StateReductionTests(unittest.TestCase):
    def classify(self, fixture_name: str, *, processes=None, hook=None):
        return wk_status.classify_status(
            name="test",
            screen_id="123.wk-test",
            claude_pid=456,
            viewport=fixture(fixture_name),
            processes=processes or {"foreground": [], "background": []},
            hook=hook,
        )

    def test_state_precedence(self) -> None:
        self.assertEqual("waiting_choice", self.classify("permission-choice.txt")["state"])
        self.assertEqual("input_pending", self.classify("draft.txt")["state"])
        self.assertEqual("queued_input", self.classify("queued.txt")["state"])
        self.assertEqual("busy", self.classify("busy-current.txt")["state"])
        self.assertEqual(
            "idle", self.classify("idle.txt", hook={"phase": "idle", "event": "Stop"})["state"]
        )
        self.assertEqual("unknown", self.classify("unknown.txt")["state"])

    def test_live_background_agent_is_work_even_without_hook_or_process_evidence(self) -> None:
        status = self.classify("background-agent-active.txt")
        self.assertEqual("background", status["state"])
        self.assertTrue(status["work_active"])
        self.assertIn("tui_active_background_agent", status["reason_codes"])

    def test_finished_background_agent_does_not_keep_work_active(self) -> None:
        status = self.classify("background-agent-finished.txt")
        self.assertEqual("unknown", status["state"])
        self.assertFalse(status["work_active"])

    def test_empty_composer_without_hook_or_process_evidence_is_unknown(self) -> None:
        # A double-forked process can be reparented outside Claude's process
        # tree and its hook state can disappear, so it must not become idle.
        status = self.classify("idle.txt")
        self.assertEqual("unknown", status["state"])
        self.assertEqual("refuse", status["command_gate"]["decision"])
        self.assertIn("hook_phase_untrusted", status["reason_codes"])

    def test_starting_or_unknown_hook_phase_refuses_even_with_process_evidence(self) -> None:
        processes = {
            "foreground": [{"pid": 900, "command": "ffmpeg", "elapsed": "00:10"}],
            "background": [{"pgid": 901, "pids": [901], "command": "node"}],
        }
        for phase in ("starting", "new_phase", None):
            with self.subTest(phase=phase):
                hook = {} if phase is None else {"phase": phase, "event": "SessionStart"}
                status = self.classify("idle.txt", processes=processes, hook=hook)
                self.assertEqual("unknown", status["state"])
                self.assertEqual("refuse", status["command_gate"]["decision"])
                self.assertIn("hook_phase_untrusted", status["reason_codes"])

    def test_background_process_with_untrusted_phase_is_unknown(self) -> None:
        processes = {
            "foreground": [],
            "background": [{"pgid": 900, "pids": [900, 901], "command": "ffmpeg"}],
        }
        status = self.classify("idle.txt", processes=processes)
        self.assertEqual("unknown", status["state"])
        self.assertEqual("refuse", status["command_gate"]["decision"])

    def test_unclassified_descendant_never_reduces_to_idle(self) -> None:
        processes = {
            "foreground": [],
            "background": [],
            "unclassified": [{"pid": 902, "command": "node"}],
        }
        self.assertEqual("unknown", self.classify("idle.txt", processes=processes)["state"])

    def test_hook_background_tasks_are_authoritative(self) -> None:
        hook = {
            "phase": "background",
            "event": "Stop",
            "background_tasks": [{"id": "b1", "type": "shell", "status": "running"}],
        }
        self.assertEqual("background", self.classify("idle.txt", hook=hook)["state"])

    def test_hook_session_crons_are_background_work(self) -> None:
        hook = {
            "phase": "background",
            "event": "Stop",
            "background_tasks": [],
            "session_crons": [{"id": "cron-1", "status": "scheduled"}],
        }
        self.assertEqual("background", self.classify("idle.txt", hook=hook)["state"])

    def test_stale_busy_hook_conflict_never_becomes_idle(self) -> None:
        hook = {"phase": "busy", "event": "UserPromptSubmit"}
        status = self.classify("idle.txt", hook=hook)
        self.assertEqual("unknown", status["state"])
        self.assertTrue(status["attention_required"])

    def test_visible_spinner_wins_over_stale_waiting_hook(self) -> None:
        hook = {"phase": "waiting_permission", "event": "PermissionRequest"}
        self.assertEqual("busy", self.classify("busy-current.txt", hook=hook)["state"])

    def test_foreground_tool_wins_after_permission_is_approved(self) -> None:
        hook = {"phase": "waiting_permission", "event": "PermissionRequest"}
        processes = {
            "foreground": [{"pid": 900, "command": "ffmpeg", "elapsed": "00:10"}],
            "background": [],
            "unclassified": [],
        }
        self.assertEqual(
            "busy",
            self.classify("idle.txt", processes=processes, hook=hook)["state"],
        )

    def test_busy_wins_over_feedback_or_composer_state(self) -> None:
        status = self.classify("busy-current.txt")
        self.assertEqual("busy", status["state"])
        self.assertTrue(status["work_active"])

    def test_permission_choice_remains_non_working(self) -> None:
        status = self.classify("permission-choice.txt")
        self.assertEqual("waiting_choice", status["state"])
        self.assertFalse(status["work_active"])

    def test_feedback_drafts_list_requires_attention_and_refuses_commands(self) -> None:
        status = self.classify("feedback-drafts-list.txt")
        self.assertEqual("waiting_choice", status["state"])
        self.assertTrue(status["attention_required"])
        self.assertEqual("refuse", status["command_gate"]["decision"])

    def test_permission_choice_overrides_visible_background_agent_activity(self) -> None:
        status = wk_status.classify_status(
            name="test",
            screen_id="123.wk-test",
            claude_pid=456,
            viewport=fixture("background-agent-active.txt") + fixture("permission-choice.txt"),
            processes={"foreground": [], "background": []},
        )
        self.assertEqual("waiting_choice", status["state"])
        self.assertFalse(status["work_active"])

    def test_json_contract_contains_an_explicit_command_gate(self) -> None:
        status = self.classify("idle.txt", hook={"phase": "idle", "event": "Stop"})
        payload = json.loads(json.dumps(status))
        self.assertEqual(1, payload["schema_version"])
        self.assertEqual("accept", payload["command_gate"]["decision"])
        self.assertTrue(payload["input_safe"])

    def test_process_collector_finds_stable_detached_group(self) -> None:
        claude = {
            "pid": 456,
            "ppid": 123,
            "pgid": 456,
            "tpgid": 456,
            "tty": "ttys001",
            "stat": "Ss+",
            "elapsed": "01:00",
            "command_line": "/usr/local/bin/claude",
        }
        shell = {
            "pid": 900,
            "ppid": 456,
            "pgid": 900,
            "tpgid": 0,
            "tty": "??",
            "stat": "Ss",
            "elapsed": "00:30",
            "command_line": "/bin/zsh -lc ffmpeg",
        }
        ffmpeg = {
            "pid": 901,
            "ppid": 900,
            "pgid": 900,
            "tpgid": 0,
            "tty": "??",
            "stat": "R",
            "elapsed": "00:29",
            "command_line": "/opt/homebrew/bin/ffmpeg -i in out",
        }
        rows = {456: claude, 900: shell, 901: ffmpeg}
        signals = wk_status.process_signals(456, first=rows, second=rows)
        self.assertTrue(signals["ok"])
        self.assertEqual([900, 901], signals["background"][0]["pids"])

    def test_resident_mcp_server_sidecar_is_not_foreground_work(self) -> None:
        # 2026-10-02, session-inv-6408: a pencil MCP server (spawned once at
        # session start, idle on stdio the whole time) shares Claude's
        # foreground process group/tty and was misread as active work.
        claude = {
            "pid": 456,
            "ppid": 123,
            "pgid": 456,
            "tpgid": 456,
            "tty": "ttys001",
            "stat": "Ss+",
            "elapsed": "17:46:30",
            "command_line": "/usr/local/bin/claude",
        }
        mcp_server = {
            "pid": 900,
            "ppid": 456,
            "pgid": 456,
            "tpgid": 456,
            "tty": "ttys001",
            "stat": "S+",
            "elapsed": "17:37:53",
            "command_line": (
                "/Users/x/.pencil/mcp/cursor/out/mcp-server-darwin-arm64"
                " --app cursor --agent claudeCodeCLI"
            ),
        }
        rows = {456: claude, 900: mcp_server}
        signals = wk_status.process_signals(456, first=rows, second=rows)
        self.assertTrue(signals["ok"])
        self.assertEqual([], signals["foreground"])
        self.assertEqual([], signals["background"])
        self.assertEqual([], signals["unclassified"])

    def test_process_that_disappears_between_samples_is_not_active(self) -> None:
        claude = {
            "pid": 456,
            "ppid": 123,
            "pgid": 456,
            "tpgid": 456,
            "tty": "ttys001",
            "stat": "Ss+",
            "elapsed": "01:00",
            "command_line": "/usr/local/bin/claude",
        }
        transient = {
            "pid": 900,
            "ppid": 456,
            "pgid": 900,
            "tpgid": 0,
            "tty": "??",
            "stat": "R",
            "elapsed": "00:00",
            "command_line": "/bin/zsh",
        }
        signals = wk_status.process_signals(
            456,
            first={456: claude, 900: transient},
            second={456: claude},
        )
        self.assertEqual([], signals["background"])


class PsSnapshotDecodeTests(unittest.TestCase):
    def test_invalid_utf8_in_ps_output_does_not_crash(self) -> None:
        real_run = wk_status.subprocess.run
        line = b"  123     1   123   123 ttys001 Ss+    01:00 cmd \xff\xfe bad\n"

        def fake_run(argv, **kwargs):
            # Run a real child process that emits invalid UTF-8, so the
            # decoding path of subprocess itself is exercised.
            return real_run(["/usr/bin/printf", "%b", line.decode("latin-1").replace("\n", "\\n")
                             .replace("\xff", "\\377").replace("\xfe", "\\376")], **kwargs)

        with mock.patch.object(wk_status.subprocess, "run", fake_run):
            rows = wk_status.ps_snapshot()
        self.assertIn(123, rows)
        self.assertIn("bad", rows[123]["command_line"])


if __name__ == "__main__":
    unittest.main()

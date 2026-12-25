#!/usr/bin/env python3
"""CLI contract checks for the read-only ``wk status`` entry point."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
import uuid


ROOT = Path(__file__).resolve().parents[1]
WK = ROOT / "bin" / "wk"


class StatusCliTests(unittest.TestCase):
    def setUp(self) -> None:
        # 本物の HOME (~/.claude, ~/.local/share/wk-spawn) を読ませない。
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # 呼び出し元の WK_* 設定(WK_CONF_DIR 等)も引き継がない。
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("WK_", "SC_CONF_FILE"))}
        self.env["HOME"] = tmp.name
        self.env["WK_TMP_DIR"] = str(Path(tmp.name) / "wk")

    def test_status_help_defines_every_status_column_and_monitoring_caveat(self) -> None:
        for command in ([str(WK), "--help"], [str(WK), "status", "--help"]):
            with self.subTest(command=command):
                result = subprocess.run(command, env=self.env, text=True, capture_output=True, check=False)
                self.assertEqual(0, result.returncode, result.stderr)
                for column in (
                    "STATE",
                    "CONFIDENCE",
                    "ATTENTION",
                    "WORK",
                    "COMMAND_GATE",
                    "DETAIL",
                ):
                    self.assertIn(column, result.stdout)
                self.assertIn("成果物の出現を使い、WORKだけに頼らない", result.stdout)

    def test_missing_explicit_session_is_structured_dead_state(self) -> None:
        name = f"test-missing-{uuid.uuid4()}"
        result = subprocess.run(
            [str(WK), "status", "--json", name],
            text=True,
            env=self.env,
            capture_output=True,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(1, payload["schema_version"])
        self.assertEqual(name, payload["sessions"][0]["name"])
        self.assertEqual("dead", payload["sessions"][0]["state"])
        self.assertEqual("refuse", payload["sessions"][0]["command_gate"]["decision"])

    def test_empty_cmd_is_rejected_before_session_lookup(self) -> None:
        result = subprocess.run(
            [str(WK), "cmd", "test-does-not-exist", "   ", "--wait", "1"],
            text=True,
            env=self.env,
            capture_output=True,
            check=False,
        )
        self.assertEqual(2, result.returncode)
        self.assertIn("not a status probe", result.stderr)
        self.assertIn("sc status", result.stderr)

    def test_match_and_explicit_name_are_mutually_exclusive(self) -> None:
        result = subprocess.run(
            [str(WK), "status", "--match", "project-b-*", "project-b-1"],
            text=True,
            env=self.env,
            capture_output=True,
            check=False,
        )
        self.assertEqual(2, result.returncode)
        self.assertIn("cannot be combined", result.stderr)

    def test_tui_only_capture_error_is_not_a_clean_nonmatch(self) -> None:
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "bin" / "wk-status.py"),
                "--capture",
                "/definitely/missing/wk-capture",
                "--tui-busy",
            ],
            text=True,
            env=self.env,
            capture_output=True,
            check=False,
        )
        self.assertEqual(2, result.returncode)

    def test_legacy_config_root_is_selected_only_by_exact_session_id(self) -> None:
        cases = (
            ("legacy-alt", False, True, None, 0, "ALT_ROOT"),
            ("legacy-main", True, False, None, 0, "MAIN_ROOT"),
            ("legacy-ambiguous", True, True, None, 1, "一意に特定できません"),
            ("recorded-main", True, True, "-", 0, "MAIN_ROOT"),
            ("recorded-alt", True, True, "alt", 0, "ALT_ROOT"),
        )
        for label, main_exists, alt_exists, recorded, expected_rc, expected in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                home = root / "home"
                project = root / "project"
                alternate = root / "account-b"
                config = root / "projects.conf"
                name = "account-b-1"
                session_id = f"session-{label}"
                project.mkdir(parents=True)
                config.write_text(
                    f"account-b|{project}|claude|{alternate}\n",
                    encoding="utf-8",
                )
                sid_dir = home / ".local" / "share" / "wk-spawn" / "sid"
                sid_dir.mkdir(parents=True)
                state = f"{session_id}\t{project}"
                if recorded is not None:
                    recorded_value = str(alternate) if recorded == "alt" else recorded
                    state += f"\t{recorded_value}\tlaunch-test"
                (sid_dir / f"{name}.sid").write_text(state + "\n", encoding="utf-8")

                # Claude Codeは絶対pathの英数字以外を1文字ごとに'-'へ置換してproject-dir名
                # を作る('/'だけでなく'.'や'_'も'-'になる。2026-10-05実機確認、
                # wk_encode_project_key()@wk-common.shと対応させること)。システムの一時
                # dir名自体に'_'を含む環境(macOSの/var/folders/.../T/...)があるため、
                # 単純な"/"だけの置換では実際のproject-dir名と一致しない。
                encoded = re.sub(r"[^A-Za-z0-9]", "-", str(project))
                roots = []
                if main_exists:
                    roots.append((home / ".claude", "MAIN_ROOT"))
                if alt_exists:
                    roots.append((alternate, "ALT_ROOT"))
                for transcript_root, marker in roots:
                    transcript_dir = transcript_root / "projects" / encoded
                    transcript_dir.mkdir(parents=True)
                    (transcript_dir / f"{session_id}.jsonl").write_text(
                        json.dumps(
                            {
                                "type": "user",
                                "message": {"content": marker},
                            }
                        )
                        + "\n",
                        encoding="utf-8",
                    )

                env = {k: v for k, v in os.environ.items() if k != "SC_CONF_FILE"}
                env.update(
                    {
                        "HOME": str(home),
                        "WK_CONF_DIR": str(root / "empty-conf"),
                        "WK_PROJECTS_CONF": str(config),
                        "WK_SCREEN": "/usr/bin/true",
                    }
                )
                result = subprocess.run(
                    [str(WK), "sessions", name, "--all"],
                    text=True,
                    capture_output=True,
                    env=env,
                    check=False,
                )
                self.assertEqual(expected_rc, result.returncode, result.stderr)
                self.assertIn(expected, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()

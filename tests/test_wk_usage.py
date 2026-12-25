#!/usr/bin/env python3
"""Usage ranking includes the account roots recorded by wk new."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
USAGE = ROOT / "bin" / "wk-usage.py"
SPEC = importlib.util.spec_from_file_location("wk_usage", USAGE)
wk_usage = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wk_usage)


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.main = self.home / ".claude"
        self.account = self.home / "account B [work]"
        self.sid_dir = self.home / ".local/share/wk-spawn/sid"
        self.sid_dir.mkdir(parents=True)
        self.now = datetime.now(timezone.utc)
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith("WK_") and key not in ("CLAUDE_CONFIG_DIR", "SC_CONF_FILE")}
        self.env["HOME"] = str(self.home)

    def record(self, name, config, *, binding=False):
        fields = [name, str(self.home / "project"), str(config), "launch-test"]
        if binding:
            fields.append("binding-test")
        (self.sid_dir / (name + ".sid")).write_text("\t".join(fields) + "\n", encoding="utf-8")

    def transcript(self, root, project, sid, usage, *, minutes=0, title=None, compact=None):
        path = root / "projects" / project / (sid + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = (self.now - timedelta(minutes=minutes)).isoformat()
        events = [{"type": "assistant", "timestamp": stamp,
                   "message": {"usage": {"input_tokens": usage - 30,
                                          "cache_creation_input_tokens": 10,
                                          "cache_read_input_tokens": 20}}}]
        if title:
            events.append({"customTitle": title})
        if compact is not None:
            events.append({"type": "system", "subtype": "compact_boundary", "timestamp": stamp,
                           "compactMetadata": {"postTokens": compact}})
        path.write_text("\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8")
        return path

    def run_usage(self, *args, shell=False):
        command = [sys.executable, str(USAGE)]
        if shell:
            command = [str(ROOT / "bin/wk"), "usage"]
        result = subprocess.run(command + list(args), env={**self.env, "WK_SCREEN": "/usr/bin/true"},
                                text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_default_root_still_works_without_a_ledger(self):
        self.sid_dir.rmdir()
        self.transcript(self.main, "main-project", "main-session", 12000)
        self.assertIn("|1|main-project|約12k|", self.run_usage())

    def test_four_and_five_column_records_add_account_roots(self):
        self.record("account-b-1", self.account)
        other = self.home / "account-c"
        self.record("account-c-1", other, binding=True)
        self.transcript(self.main, "main-project", "main-session", 1000)
        self.transcript(self.account, "b-project", "b-session", 3000)
        self.transcript(other, "c-project", "c-session", 2000)
        output = self.run_usage(shell=True)
        self.assertIn("|1|b-project|約3k|", output)
        self.assertIn("|2|c-project|約2k|", output)
        self.assertIn("|3|main-project|約1k|", output)

    def test_explicit_config_record_wins_over_changed_projects_conf(self):
        self.record("custom-1", self.account)
        config = self.home / ".config/sc/projects.conf"
        config.parent.mkdir(parents=True)
        config.write_text(f"custom|{self.home}/project|claude|{self.home}/different\n")
        self.transcript(self.account, "recorded-account", "session", 2000)
        self.transcript(self.home / "different", "unrecorded-account", "session", 9000)
        output = self.run_usage()
        self.assertIn("recorded-account", output)
        self.assertNotIn("unrecorded-account", output)

    def test_repeated_and_symlinked_roots_are_counted_once(self):
        alias = self.home / "alias"
        self.account.mkdir()
        alias.symlink_to(self.account, target_is_directory=True)
        main_alias = self.home / "main-alias"
        self.main.mkdir()
        main_alias.symlink_to(self.main, target_is_directory=True)
        for name, config in [("one", self.account), ("two", self.account), ("three", alias),
                             ("main", self.main), ("main-alias", main_alias), ("default", "-")]:
            self.record(name, config)
        self.transcript(self.main, "main-project", "main-session", 1000)
        self.transcript(self.account, "b-project", "b-session", 2000)
        output = self.run_usage()
        self.assertEqual(output.count("main-project"), 1)
        self.assertEqual(output.count("b-project"), 1)

    def test_missing_and_invalid_records_do_not_hide_valid_usage(self):
        self.record("missing", self.home / "missing-account")
        self.record("relative", "relative-account")
        self.record("null-byte", "/invalid\x00path")
        self.record("valid", self.account)
        for name, content in [("legacy", "session\t/project\n"), ("empty", ""),
                              ("malformed", f"session\t/project\t{self.home}/invalid\n"),
                              ("multiline", f"session\t/project\t{self.home}/invalid\tlaunch\nextra\n")]:
            (self.sid_dir / (name + ".sid")).write_text(content)
        (self.sid_dir / "invalid-utf8.sid").write_bytes(b"\xff\n")
        (self.sid_dir / "directory.sid").mkdir()
        (self.sid_dir / "dangling.sid").symlink_to(self.home / "missing-record")
        self.transcript(self.home / "invalid", "invalid-project", "session", 9000)
        self.transcript(self.account, "valid-project", "session", 2000)
        output = self.run_usage()
        self.assertIn("valid-project", output)
        self.assertNotIn("invalid-project", output)

    def test_unreadable_record_is_skipped(self):
        self.record("valid", self.account)
        with patch.object(wk_usage, "SID_DIR", str(self.sid_dir)), \
             patch.object(wk_usage, "PROJ_ROOT", str(self.main / "projects")), \
             patch.object(Path, "read_text", side_effect=PermissionError("unreadable")):
            self.assertEqual(wk_usage.project_roots(), [self.main / "projects"])

    def test_window_top_and_compaction_apply_across_accounts(self):
        self.record("account-b-1", self.account)
        self.transcript(self.main, "main-project", "main-session", 3000, minutes=3)
        self.transcript(self.account, "compacted", "b-session", 9000, compact=4000)
        self.transcript(self.account, "too-old", "old-session", 10000, minutes=10)
        output = self.run_usage("--minutes", "5", "--top", "1")
        self.assertIn("|1|compacted|約4k|", output)
        self.assertNotIn("main-project", output)
        self.assertNotIn("too-old", output)

    def test_same_project_in_distinct_accounts_keeps_both_sessions(self):
        self.record("account-b-1", self.account)
        self.transcript(self.main, "shared-project", "main-session", 3000, title="main title")
        self.transcript(self.account, "shared-project", "b-session", 2000, title="account title")
        output = self.run_usage()
        self.assertIn("shared-project［main title］", output)
        self.assertIn("shared-project［account title］", output)

    def test_no_recent_sessions_message_is_unchanged(self):
        self.record("account-b-1", self.account)
        self.transcript(self.account, "old-project", "old-session", 1000, minutes=30)
        self.assertEqual(self.run_usage("-m", "5"), "直近5分に活動したセッションなし\n")

    def test_tied_rows_with_and_without_titles_do_not_crash(self):
        self.record("account-b-1", self.account)
        self.transcript(self.main, "shared-project", "main-session", 2000)
        self.transcript(self.account, "shared-project", "b-session", 2000, title="account title")
        output = self.run_usage()
        self.assertIn("shared-project［main-ses］", output)
        self.assertIn("shared-project［account title］", output)


if __name__ == "__main__":
    unittest.main()

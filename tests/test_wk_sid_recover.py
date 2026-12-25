#!/usr/bin/env python3
"""Exercise the real recovery CLI/ledger with mock screen and process probes.

No screen or Claude process is launched. HOME, configuration, transcripts and
ledger are private fixtures. Destructive shell signals are recorded and blocked.
"""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
NAME = "recover-1"
SID = "11111111-1111-4111-8111-111111111111"
OTHER_SID = "22222222-2222-4222-8222-222222222222"
# This mocked cwd need not exist. The transcript key is a fixed external fixture,
# never calculated by the encoder under test (dot/underscore, without collapsing).
CWD = "/Users/example.user/projects/a..b__c"
PROJECT_KEY = "-Users-example-user-projects-a--b--c"


class SidRecoverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="wk-sid-recover-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.home = self.base / "home"
        self.conf = self.home / ".config/sc"
        self.conf.mkdir(parents=True)
        self.sid_dir = self.home / ".local/share/wk-spawn/sid"
        self.sid_dir.mkdir(parents=True)
        self.pointer = self.sid_dir / (NAME + ".sid")
        self.name = NAME
        self.project = self.home / ".claude/projects" / PROJECT_KEY
        self.project.mkdir(parents=True)
        self.alive = self.base / "alive"
        self.alive.write_text("1\n")
        self.screen_log = self.base / "screen.log"
        self.signal_log = self.base / "signals.log"
        self.probe_log = self.base / "probes.log"
        for log in (self.screen_log, self.signal_log, self.probe_log):
            log.touch()
        self.screen = self.base / "screen"
        self.screen.write_text('''#!/bin/bash
printf '%s\\n' "$*" >> "$TEST_SCREEN_LOG"
if [ "$#" = 1 ] && [ "$1" = -ls ]; then
  if [ "$(cat "$TEST_ALIVE")" = 1 ]; then
    printf 'There is a screen on:\\n\\t4242.wk-%s\\t(Detached)\\n1 Socket in /run.\\n' "$TEST_SCREEN_NAME"
  else
    printf 'No Sockets found.\\n'
  fi
  exit 0
fi
# Model the effects of quit and /exit, so a recovery accidentally wired to a
# termination path both changes the live state and leaves observable evidence.
printf '0\\n' > "$TEST_ALIVE"
exit 1
''')
        self.screen.chmod(0o700)
        # sc.conf is sourced after wk-common.sh. Override only OS probes;
        # transcript identity, locks, validation and publication remain real.
        (self.conf / "sc.conf").write_text('''
wk_find_claude_pid() {
  printf 'pid %s %s\\n' "$1" "$2" >> "$TEST_PROBE_LOG"
  [ "$1" = 4242 ] && [ "$2" = "$WK_CLAUDE_BIN" ] || return 1
  printf '4343\\n'
}
wk_pid_cwd() {
  printf 'cwd %s\\n' "$1" >> "$TEST_PROBE_LOG"
  [ "$1" = 4343 ] || return 1
  printf '%s\\n' "$TEST_CWD"
}
kill() {
  printf '%s\\n' "$*" >> "$TEST_SIGNAL_LOG"
  # Lock liveness checks may use signal 0. Never deliver a real signal.
  if [ "${1:-}" = -0 ]; then builtin kill "$@"; return $?; fi
  printf '0\\n' > "$TEST_ALIVE"
  return 1
}
pkill() {
  printf 'pkill %s\\n' "$*" >> "$TEST_SIGNAL_LOG"
  printf '0\\n' > "$TEST_ALIVE"
  return 1
}
''')
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(("WK_", "CLAUDE_", "TEST_"))
                    and key not in ("BASH_ENV", "SCREENDIR", "SC_CONF_FILE")}
        self.env.update({
            "HOME": str(self.home), "WK_SCREEN": str(self.screen),
            "WK_CONF_DIR": str(self.conf),
            "WK_CLAUDE_BIN": str(self.base / "mock-claude"),
            "WK_TMP_DIR": str(self.base / "tmp"),
            "WK_CODEX_SOCKET": str(self.base / "no-daemon.sock"),
            "TEST_ALIVE": str(self.alive), "TEST_CWD": CWD,
            "TEST_SCREEN_NAME": self.name,
            "TEST_SCREEN_LOG": str(self.screen_log),
            "TEST_SIGNAL_LOG": str(self.signal_log),
            "TEST_PROBE_LOG": str(self.probe_log),
        })
        self.transcript(SID)

    def transcript(self, sid):
        path = self.project / (sid + ".jsonl")
        path.write_text(json.dumps({"type": "agent-name", "agentName": self.name,
                                    "sessionId": sid}) + "\n")
        return path

    def run_recover(self, success=True):
        before = {path.name: path.read_bytes() for path in self.project.iterdir()}
        result = subprocess.run([str(ROOT / "bin/wk"), "sid", "recover", self.name],
                                env=self.env, text=True, capture_output=True, timeout=15)
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("sid回収失敗", result.stdout)
        self.assertEqual(self.alive.read_text(), "1\n", "recovery terminated the session")
        commands = self.screen_log.read_text().splitlines()
        self.assertTrue(commands, "CLI did not check screen identity")
        self.assertTrue(all(command == "-ls" for command in commands), commands)
        signals = self.signal_log.read_text().splitlines()
        self.assertTrue(all(signal.startswith("-0 ") for signal in signals), signals)
        self.assertEqual({path.name: path.read_bytes() for path in self.project.iterdir()}, before)
        # Success and every refusal must release locks and recovery snapshots.
        self.assertEqual(list((self.sid_dir / ".locks").glob("*.lock")), [])
        self.assertEqual(list(self.sid_dir.glob(".*.sid.recovery.*")), [])
        return result

    def assert_binding(self):
        fields = self.pointer.read_text().rstrip("\n").split("\t")
        self.assertEqual(len(fields), 5)
        self.assertEqual(fields[:3], [SID, CWD, "-"])
        self.assertTrue(fields[3].startswith("recovered-"), fields)
        self.assertTrue(fields[4], fields)
        binding = self.sid_dir / "generations" / (fields[4] + ".sid")
        self.assertEqual(binding.read_text(), "\t".join(fields + [self.name]) + "\n")
        self.assertEqual(self.pointer.stat().st_mode & 0o777, 0o600)
        return fields

    def test_missing_record_recovers_without_terminating_session(self):
        result = self.run_recover()
        self.assertIn("sid回収成功: " + SID, result.stdout)
        self.assert_binding()
        self.assertIn("cwd 4343\n", self.probe_log.read_text())

    def test_repeated_recovery_keeps_pointer_and_generation_unchanged(self):
        self.run_recover()
        self.assert_binding()
        before = {str(path.relative_to(self.sid_dir)): path.read_bytes()
                  for path in self.sid_dir.rglob("*.sid")}
        self.probe_log.write_text("")
        result = self.run_recover()
        self.assertIn("sid回収不要", result.stdout)
        self.assertEqual({str(path.relative_to(self.sid_dir)): path.read_bytes()
                          for path in self.sid_dir.rglob("*.sid")}, before)
        self.assertEqual(self.probe_log.read_text(), "")

    def test_stale_record_is_preserved_before_successful_recovery(self):
        old = "\t".join([OTHER_SID, CWD, "-", "old-launch"]) + "\n"
        self.pointer.write_text(old)
        self.run_recover()
        self.assert_binding()
        backups = list(self.sid_dir.glob(NAME + ".sid.conflict-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), old)
        archived = list((self.sid_dir / "generations").glob(NAME + ".record-*.sid"))
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0].read_text(), old)

    def test_ambiguous_transcripts_refuse_without_terminating_or_publishing(self):
        self.transcript(OTHER_SID)
        result = self.run_recover(success=False)
        self.assertIn("transcriptが複数", result.stdout)
        self.assertFalse(self.pointer.exists())
        self.assertFalse((self.sid_dir / "generations").exists())

    def test_sid_bound_to_another_name_refuses_and_preserves_owner(self):
        owner = self.sid_dir / "other-1.sid"
        old = "\t".join([SID, CWD, "-", "owner-launch"]) + "\n"
        owner.write_text(old)
        result = self.run_recover(success=False)
        self.assertIn("他名に登録済み: other-1", result.stdout)
        self.assertFalse(self.pointer.exists())
        self.assertEqual(owner.read_text(), old)

    def live_state(self, sid, launch="100-1-1", running="100-1-1", **fields):
        path = self.home / ".local/share/wk-spawn/status" / self.name / "state.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"session_id": sid, "launch_id": launch, **fields}))
        # The screen server keeps the launch command line, as sc new passed it.
        ps = self.base / "ps"
        assignment = f"WK_LAUNCH_ID={running} " if running else ""
        ps.write_text('#!/bin/bash\n[ "$*" = "-ww -p 4242 -o command=" ] || exit 1\n'
                      f"echo \"SCREEN -U -dmS wk-{self.name} bash -lc cd '/x' && exec env -u A "
                      f"{assignment}'claude' --name '{self.name}'\"\n")
        ps.chmod(0o700)
        self.env["WK_VERIFY_PS"] = str(ps)

    def test_title_match_differs_from_live_conversation_refuses(self):
        self.live_state(OTHER_SID)
        result = self.run_recover(success=False)
        self.assertIn(OTHER_SID, result.stdout)
        self.assertFalse(self.pointer.exists())
        self.assertFalse((self.sid_dir / "generations").exists())

    def test_snapshot_of_an_earlier_launch_does_not_stop_recovery(self):
        self.live_state(OTHER_SID, launch="90-1-1", phase="ended", cwd="/elsewhere")
        self.run_recover()
        self.assert_binding()

    def test_snapshot_does_not_stop_recovery_of_a_launch_without_hooks(self):
        self.live_state(OTHER_SID, running="", phase="ended")
        self.run_recover()
        self.assert_binding()

    def test_title_match_same_as_live_conversation_recovers(self):
        self.live_state(SID)
        self.run_recover()
        self.assert_binding()

    def test_legacy_record_refuses_and_stays_byte_identical(self):
        old = SID + "\t" + CWD + "\n"
        self.pointer.write_text(old)
        self.run_recover(success=False)
        self.assertEqual(self.pointer.read_text(), old)
        self.assertFalse((self.sid_dir / "generations").exists())

    def codex_binding(self, name):
        directory = self.home / ".local/share/wk-spawn/codex"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / (name + ".json")
        path.write_text(json.dumps({"agent": "codex", "name": name,
                                    "thread_id": "never-contact-this-thread",
                                    "cwd": CWD, "sandbox": "workspace-write",
                                    "stopped": False}) + "\n")
        return path

    def test_codex_named_recover_does_not_intercept_claude_recovery(self):
        binding = self.codex_binding("recover")
        before = binding.read_bytes()
        result = self.run_recover()
        self.assertIn("sid回収成功: " + SID, result.stdout)
        self.assert_binding()
        self.assertEqual(binding.read_bytes(), before)

    def test_codex_named_recover_does_not_intercept_recovery_refusal(self):
        binding = self.codex_binding("recover")
        before = binding.read_bytes()
        self.transcript(OTHER_SID)
        result = self.run_recover(success=False)
        self.assertIn("transcriptが複数", result.stdout)
        self.assertFalse(self.pointer.exists())
        self.assertEqual(binding.read_bytes(), before)

    def test_sid_recover_codex_target_refuses_before_daemon_access(self):
        binding = self.codex_binding(NAME)
        before = binding.read_bytes()
        result = subprocess.run([str(ROOT / "bin/wk"), "sid", "recover", NAME],
                                env=self.env, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 1)
        self.assertIn("sc sid recover is Claude-only", result.stderr)
        self.assertNotIn("unsupported Codex operation", result.stderr)
        self.assertEqual(binding.read_bytes(), before)
        self.assertFalse(self.pointer.exists())
        self.assertEqual(self.alive.read_text(), "1\n")
        self.assertEqual(self.screen_log.read_text(), "")
        self.assertEqual(self.signal_log.read_text(), "")

    def test_existing_claude_named_recover_can_rebuild_its_ledger(self):
        self.name = "recover"
        self.env["TEST_SCREEN_NAME"] = "recover"
        self.pointer = self.sid_dir / "recover.sid"
        self.transcript(SID)
        result = self.run_recover()
        self.assertIn("sid回収成功: " + SID, result.stdout)
        self.assert_binding()


if __name__ == "__main__":
    unittest.main()

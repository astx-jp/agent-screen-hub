#!/usr/bin/env python3
"""Keep ordinary exact-name, allocation, resume, restart and fork semantics."""

import base64
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import unittest


ROOT = Path(__file__).resolve().parents[1]
SID = "11111111-1111-4111-8111-111111111111"


class NameCompatibilityTests(unittest.TestCase):
    def test_reuse_request_is_not_blocked_by_preflight(self):
        project, _ = self.prepare_synthetic_resume()
        self.env.update(WK_SESSION_NAME='parent', WK_AGENT='claude', WK_DEPTH='99', WK_MAX_DEPTH='1')
        result, observed = self.synthetic_request(['recover', '--exact-name', str(project)])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(observed)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="wk-name-compat-")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.ledger = self.home / ".local/share/wk-spawn/sid"
        self.ledger.mkdir(parents=True)
        self.pointer = self.ledger / "recover.sid"
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(("WK_", "CLAUDE_"))
                    and key not in ("BASH_ENV", "SCREENDIR", "SC_CONF_FILE")}
        # WK_* を上で落とすため、run-all.sh の WK_SCRATCH_CLEANUP=0 もここで明示し直す。
        # wk new は scratch 掃除を切り離して起動し、親の終了後も一時 HOME 配下へ書き得る
        # (ロック・完了印・python の pyc キャッシュ)。全件実行で後片付けが
        # "Directory not empty" になったのはこの競合の可能性が高い(書き込み元は未特定)。
        self.env.update(HOME=str(self.home), WK_SKIP_CODEX="1", WK_SCRATCH_CLEANUP="0",
                        WK_SCREEN="/usr/bin/false", WK_TMP_DIR=str(self.home / "tmp"),
                        WK_CLAUDE_TMP_ROOT=str(self.home / "claude-tmp"))

    def prepare_synthetic_resume(self):
        """Real ledger/CLI, with a screen stand-in that never starts a process."""
        project = self.home / "project.a_b"
        project.mkdir()
        project = project.resolve()
        # Dynamic temp path fixture uses the external ASCII rule independently;
        # fixed key examples are tested in test_wk_project_key.py. Never ask the
        # production encoder to calculate an expected directory or identity.
        key = re.sub(r"[^A-Za-z0-9]", "-", str(project))
        pdir = self.home / ".claude/projects" / key
        pdir.mkdir(parents=True)
        (pdir / (SID + ".jsonl")).write_text(json.dumps(
            {"type": "agent-name", "agentName": "recover", "sessionId": SID}) + "\n")
        fields = [SID, str(project), "-", "old-launch", "old-binding"]
        self.pointer.write_text("\t".join(fields) + "\n")
        generations = self.ledger / "generations"
        generations.mkdir()
        binding = generations / "old-binding.sid"
        binding.write_text("\t".join(fields + ["recover"]) + "\n")
        conf = self.home / ".config/sc"
        conf.mkdir(parents=True)
        (conf / "sc.conf").write_text('''
wk_session_lifecycle_state() { printf 'absent\\n'; }
wk_wait_for_launch() { WK_LAUNCH_PID=4343; return 0; }
wk_check_known_dialog() { return 1; }
wk_pending_choice_dialog() { return 1; }
kill() { printf 'SIGNAL %s\\n' "$*" >> "$TEST_SCREEN_LOG"; return 1; }
''')
        self.screen_log = self.home / "screen.log"
        self.screen_log.touch()
        screen = self.home / "screen"
        screen.write_text('''#!/bin/bash
printf '%s\\n' "$*" >> "$TEST_SCREEN_LOG"
if [ "${1:-}" = -ls ]; then exit 0; fi
if [ "${2:-}" = -dmS ]; then
  TEST_LAUNCH_NAME="${3#wk-}" python3 - <<'PY'
import json, os
from pathlib import Path
sid = os.environ['TEST_LAUNCH_SID']
path = Path(os.environ['TEST_PROJECT_DIR']) / (sid + '.jsonl')
if not path.exists():
    path.write_text(json.dumps({'type': 'agent-name', 'agentName': os.environ['TEST_LAUNCH_NAME'],
                                'sessionId': sid}) + '\\n')
PY
  exit $?
fi
exit 91
''')
        screen.chmod(0o700)
        self.env.update(WK_SCREEN=str(screen), WK_CONF_DIR=str(conf), WK_STATE_HOOKS="0",
                        WK_SID_DETECT_TIMEOUT_SEC="0", WK_REQUEST_TIMEOUT_SEC="3",
                        WK_REQUEST_POLL_INTERVAL_SEC="0.02", TEST_SCREEN_LOG=str(self.screen_log),
                        TEST_PROJECT_DIR=str(pdir), TEST_LAUNCH_SID=SID)
        return project, binding

    def synthetic_request(self, args, executable="wk-req"):
        stop = threading.Event()
        observed = []
        spawn = self.home / ".local/share/wk-spawn"

        def respond():
            while not stop.is_set():
                for request in (spawn / "requests").glob("*.req"):
                    name, payload = request.read_text().strip().split("\t", 1)
                    self.assertTrue(payload.startswith("@argv-v1 "))
                    argv = base64.b64decode(payload.split(" ", 1)[1]).decode().split("\0")[:-1]
                    observed.append((name, argv))
                    (spawn / "results" / (request.stem + ".result")).write_text("OK synthetic\n")
                    request.unlink()
                stop.wait(0.01)

        thread = threading.Thread(target=respond, daemon=True)
        thread.start()
        try:
            result = subprocess.run([str(ROOT / "bin" / executable), *args], env=self.env,
                                    text=True, capture_output=True, timeout=15)
        finally:
            stop.set()
            thread.join(2)
        return result, observed

    def test_same_sid_resume_succeeds_and_keeps_immutable_binding(self):
        project, binding = self.prepare_synthetic_resume()
        binding_before = binding.read_bytes()
        result = subprocess.run(
            [str(ROOT / "bin/wk"), "new", "recover", "--exact-name", "--resume", SID, str(project)],
            env=self.env, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, f"OK recover {project} pid=4343\n")
        fields = self.pointer.read_text().strip().split("\t")
        self.assertEqual(fields[0], SID)
        self.assertEqual(fields[4], "old-binding")
        self.assertEqual(binding.read_bytes(), binding_before)

    def test_same_sid_resume_request_succeeds_with_unchanged_pointer(self):
        project, binding = self.prepare_synthetic_resume()
        pointer_before, binding_before = self.pointer.read_bytes(), binding.read_bytes()
        result, observed = self.synthetic_request(
            ["recover", "--exact-name", "--resume", SID, str(project)])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, f"OK recover {project} pid=4343\n")
        self.assertEqual(observed, [("recover", ["--exact-name", "--resume", SID, str(project)])])
        self.assertEqual(self.pointer.read_bytes(), pointer_before)
        self.assertEqual(binding.read_bytes(), binding_before)

    def test_new_exact_recover_can_create_an_ordinary_binding(self):
        project, binding = self.prepare_synthetic_resume()
        self.pointer.unlink()
        binding.unlink()
        self.env["TEST_LAUNCH_SID"] = "22222222-2222-4222-8222-222222222222"
        result = subprocess.run(
            [str(ROOT / "bin/wk"), "new", "recover", "--exact-name", str(project)],
            env=self.env, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, f"OK recover {project} pid=4343\n")
        self.assertEqual(self.pointer.read_text().split("\t")[0],
                         "22222222-2222-4222-8222-222222222222")

    def test_recover_base_uses_existing_automatic_numbering(self):
        project, binding = self.prepare_synthetic_resume()
        before = self.pointer.read_bytes(), binding.read_bytes()
        self.env["TEST_LAUNCH_SID"] = "22222222-2222-4222-8222-222222222222"
        result = subprocess.run([str(ROOT / "bin/wk"), "new", "recover", str(project)],
                                env=self.env, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, f"OK recover-1 {project} pid=4343\n")
        self.assertEqual((self.ledger / "recover-1.sid").read_text().split("\t")[0],
                         "22222222-2222-4222-8222-222222222222")
        self.assertEqual((self.pointer.read_bytes(), binding.read_bytes()), before)

    def test_fork_still_requires_normal_explicit_sid_replacement(self):
        project, binding = self.prepare_synthetic_resume()
        before = self.pointer.read_bytes(), binding.read_bytes()
        result = subprocess.run(
            [str(ROOT / "bin/wk"), "new", "recover", "--exact-name", "--resume", SID,
             "--fork", str(project)], env=self.env, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("would be replaced", result.stderr)
        self.assertIn("--replace-sid", result.stderr)
        self.assertEqual((self.pointer.read_bytes(), binding.read_bytes()), before)
        self.assertTrue(all(line == "-ls" for line in self.screen_log.read_text().splitlines()))

    def assert_normal_fork_replacement(self, flag):
        project, binding = self.prepare_synthetic_resume()
        binding_before = binding.read_bytes()
        self.env["TEST_LAUNCH_SID"] = "22222222-2222-4222-8222-222222222222"
        result = subprocess.run(
            [str(ROOT / "bin/wk"), "new", "recover", "--exact-name", "--resume", SID,
             flag, "--replace-sid", str(project)],
            env=self.env, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        fields = self.pointer.read_text().strip().split("\t")
        self.assertEqual(fields[0], "22222222-2222-4222-8222-222222222222")
        self.assertNotEqual(fields[4], "old-binding")
        self.assertIn("SID-REPLACED recover:", result.stderr)
        self.assertEqual(binding.read_bytes(), binding_before)
        self.assertTrue(list(self.ledger.glob("recover.sid.conflict-*")))

    def test_fork_can_replace_sid_using_ordinary_explicit_policy(self):
        self.assert_normal_fork_replacement("--fork")

    def test_fork_session_alias_uses_the_same_ordinary_policy(self):
        self.assert_normal_fork_replacement("--fork-session")

    def test_fork_request_preserves_existing_argument_forwarding(self):
        project, binding = self.prepare_synthetic_resume()
        before = self.pointer.read_bytes(), binding.read_bytes()
        for flag in ("--fork", "--fork-session"):
            with self.subTest(flag=flag):
                result, observed = self.synthetic_request(
                    ["recover", "--exact-name", "--resume", SID, flag, "--replace-sid", str(project)])
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(observed,
                                 [("recover", ["--exact-name", "--resume", SID, flag, "--replace-sid", str(project)])])
                self.assertEqual((self.pointer.read_bytes(), binding.read_bytes()), before)
                self.assertTrue(all(line == "-ls" for line in self.screen_log.read_text().splitlines()))

    def test_existing_claude_recover_restart_preserves_its_binding(self):
        project, binding = self.prepare_synthetic_resume()
        before = self.pointer.read_bytes(), binding.read_bytes()
        self.env["PATH"] = str(ROOT / "bin") + os.pathsep + self.env["PATH"]
        result, observed = self.synthetic_request(["restart", "recover"], executable="wk")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0][0], "recover")
        self.assertEqual(observed[0][1][:3], ["--exact-name", "--resume", SID])
        self.assertIn("--lifecycle-lock-held", observed[0][1])
        self.assertEqual((self.pointer.read_bytes(), binding.read_bytes()), before)
        self.assertTrue(all(line == "-ls" for line in self.screen_log.read_text().splitlines()))


if __name__ == "__main__":
    unittest.main()

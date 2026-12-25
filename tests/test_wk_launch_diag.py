#!/usr/bin/env python3
"""Launch diagnostics: wk new / wk-spawner / wk-req leave evidence on failure.

Hermetic: HOME is a temp dir, screen and claude are stand-ins.  Nothing here
starts a real screen session or a real Claude process.
"""

import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
SID = "11111111-1111-4111-8111-111111111111"
SECRET_PATH_TOKEN = "cfgdir-should-not-appear"


def wait_until(predicate, timeout=15.0, interval=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class LaunchDiagBase(unittest.TestCase):
    def setUp(self):
        # Keep screen's Unix socket path below macOS's path-length limit.
        self.temp = tempfile.TemporaryDirectory(prefix="d-")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.spawn = self.home / ".local/share/wk-spawn"
        self.ledger = self.spawn / "sid"
        self.ledger.mkdir(parents=True)
        self.launch_root = self.spawn / "launch"
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(("WK_", "CLAUDE_"))
                    and key not in ("BASH_ENV", "SCREENDIR", "SC_CONF_FILE")}
        # WK_* を上で落とすため run-all.sh の WK_SCRATCH_CLEANUP=0 も明示し直す。wk new が
        # 切り離して起動する scratch 掃除が、後片付け中の一時 HOME へ書き込む競合を避ける。
        self.env.update(HOME=str(self.home), WK_SKIP_CODEX="1", WK_SCRATCH_CLEANUP="0",
                        WK_TMP_DIR=str(self.home / "tmp"),
                        WK_CLAUDE_TMP_ROOT=str(self.home / "claude-tmp"))

    def prepare(self, wait_override=False):
        project = self.home / "project"
        project.mkdir()
        project = project.resolve()
        key = re.sub(r"[^A-Za-z0-9]", "-", str(project))
        pdir = self.home / ".claude/projects" / key
        pdir.mkdir(parents=True)
        (pdir / (SID + ".jsonl")).write_text(json.dumps(
            {"type": "agent-name", "agentName": "recover", "sessionId": SID}) + "\n")
        fields = [SID, str(project), "-", "old-launch", "old-binding"]
        (self.ledger / "recover.sid").write_text("\t".join(fields) + "\n")
        generations = self.ledger / "generations"
        generations.mkdir()
        (generations / "old-binding.sid").write_text("\t".join(fields + ["recover"]) + "\n")
        conf = self.home / ".config/sc"
        conf.mkdir(parents=True)
        overrides = [
            "wk_session_lifecycle_state() { printf 'absent\\n'; }",
            "wk_check_known_dialog() { return 1; }",
            "wk_pending_choice_dialog() { return 1; }",
        ]
        if wait_override:
            overrides.append("wk_wait_for_launch() { WK_LAUNCH_PID=4343; return 0; }")
        (conf / "sc.conf").write_text("\n".join(overrides) + "\n")
        self.screen_log = self.home / "screen.log"
        self.screen_log.touch()
        self.tty_out = self.home / "tty.out"
        screen = self.home / "screen"
        # -dmS: emit a marker on stderr and really run the bash -lc command
        # (detached, like screen) so the stderr capture wiring is exercised.
        screen.write_text('''#!/bin/bash
printf '%s\\n' "$*" >> "$TEST_SCREEN_LOG"
if [ "${1:-}" = -ls ]; then exit 0; fi
if [ "${2:-}" = -dmS ]; then
  echo "screen-stderr-marker" >&2
  ( "$4" -c "$6" < /dev/null >> "$TEST_TTY_OUT" 2>&1 & )
  exit 0
fi
exit 0
''')
        screen.chmod(0o700)
        claude = self.home / "fake-claude"
        claude.write_text('''#!/bin/bash
echo "claude-stderr-marker" >&2
exit 3
''')
        claude.chmod(0o700)
        cfg = self.home / SECRET_PATH_TOKEN
        cfg.mkdir()
        self.env.update(WK_SCREEN=str(screen), WK_CONF_DIR=str(conf), WK_STATE_HOOKS="0",
                        WK_CLAUDE_BIN=str(claude),
                        WK_SID_DETECT_TIMEOUT_SEC="0", WK_LAUNCH_TIMEOUT_SEC="1",
                        WK_LAUNCH_POLL_INTERVAL_SEC="0.1",
                        WK_RESUME_DIALOG_WATCH_SEC="0", WK_RESUME_SETTLE_SEC="0",
                        TEST_SCREEN_LOG=str(self.screen_log), TEST_TTY_OUT=str(self.tty_out))
        return project, cfg

    def run_wk(self, *args, timeout=30):
        return subprocess.run([str(ROOT / "bin/wk"), *args], env=self.env, text=True,
                              capture_output=True, timeout=timeout)

    def diag_dirs(self, name="recover"):
        base = self.launch_root / name
        if not base.is_dir():
            return []
        return sorted(p for p in base.iterdir() if p.is_dir())


class WkNewDiagTests(LaunchDiagBase):
    def test_launch_clears_inherited_config_before_applying_explicit_account(self):
        project, cfg = self.prepare()
        self.env['CLAUDE_CONFIG_DIR'] = str(self.home / 'inherited')
        self.run_wk('new', 'recover', '--exact-name', '--resume', SID,
                    '--config-dir', str(cfg), str(project))
        command = (self.diag_dirs()[0] / 'cmd.txt').read_text()
        self.assertIn('env_unset: CLAUDE_CONFIG_DIR ', command)
        self.assertIn('WK_ROOT CLAUDE_CONFIG_DIR ', command)
        self.assertNotIn('inherited', command)

    def test_failed_launch_preserves_both_same_named_screens(self):
        self.check_same_name_cleanup(False)

    def test_failed_launch_preserves_screens_with_unavailable_socket(self):
        self.check_same_name_cleanup(True)

    def check_same_name_cleanup(self, hide_socket):
        project, cfg = self.prepare()
        real = subprocess.check_output(['which', 'screen'], text=True).strip()
        screens = self.home / 's'; screens.mkdir(mode=0o700)
        self.env['SCREENDIR'] = str(screens)
        screen = Path(self.env['WK_SCREEN'])
        screen.write_text('''#!/bin/bash
if [ "${1:-}" = -S ] && [ "${HIDE_SOCKET:-0}" = 1 ]; then exit 1; fi
if [ "${2:-}" = -dmS ]; then
  "$REAL_SCREEN" -dmS "$3" /bin/sleep 120
  "$REAL_SCREEN" -ls > "$HOME/before" || :
  "$REAL_SCREEN" "$@"
  exit $?
fi
if [ "${1:-}" = -ls ] && [ -s "$HOME/before" ]; then
  cat "$HOME/before"
  sibling=$(/usr/bin/awk '/[0-9]+[.]wk-recover/ {print $1; exit}' "$HOME/before")
  "$REAL_SCREEN" -ls | /usr/bin/awk -v sibling="$sibling" '$1 != sibling' || :
  exit 0
fi
exec "$REAL_SCREEN" "$@"
''')
        self.env['REAL_SCREEN'] = real
        self.env['HIDE_SOCKET'] = str(int(hide_socket))
        fake = Path(self.env['WK_CLAUDE_BIN']); fake.write_text('#!/bin/sh\nexec /bin/sleep 120\n'); fake.chmod(0o700)
        conf = Path(self.env['WK_CONF_DIR']) / 'sc.conf'
        with conf.open('a') as f:
            f.write('\nwk_wait_for_launch() { WK_LAUNCH_VERIFY_REASON=forced; return 1; }\n')
        def cleanup():
            listing = subprocess.run([real, '-ls'], env=self.env, capture_output=True, text=True).stdout
            for pid in re.findall(r'(\d+\.wk-recover)\s', listing):
                subprocess.run([real, '-S', pid, '-X', 'quit'], env=self.env, capture_output=True)
        self.addCleanup(cleanup)
        result = self.run_wk('new', 'recover', '--exact-name', '--resume', SID, '--config-dir', str(cfg), str(project))
        self.assertNotEqual(result.returncode, 0)
        sibling = re.search(r'(\d+\.wk-recover)\s', (self.home / 'before').read_text()).group(1)
        listing = subprocess.run([real, '-ls'], env=self.env, capture_output=True, text=True).stdout
        self.assertIn(sibling, listing)
        self.assertEqual(len(re.findall(r'\d+\.wk-recover\s', listing)), 2, listing)
        record = json.loads((self.spawn / 'tree.json').read_text())['recover']
        self.assertTrue(record['unverified'])

    def test_failed_admission_commit_records_unverified_without_quit(self):
        project, cfg = self.prepare(wait_override=True)
        conf = Path(self.env['WK_CONF_DIR']) / 'sc.conf'
        with conf.open('a') as f:
            f.write('\nwk_admission() { if [ "$1" = commit ]; then return 1; fi; python3 "$WK_SCRIPT_DIR/sc-admission.py" "$@"; }\n')
        result = self.run_wk('new', 'recover', '--exact-name', '--resume', SID, '--config-dir', str(cfg), str(project))
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('-X quit', self.screen_log.read_text(errors='replace'))
        self.assertTrue(json.loads((self.spawn / 'tree.json').read_text())['recover']['unverified'])

    def test_final_verification_failure_marks_record_unverified(self):
        project, cfg = self.prepare(wait_override=True)
        conf = Path(self.env['WK_CONF_DIR']) / 'sc.conf'
        with conf.open('a') as f:
            f.write('\nWK_WAIT_COUNT=0\nwk_wait_for_launch() { WK_WAIT_COUNT=$((WK_WAIT_COUNT+1)); '
                    'WK_LAUNCH_PID=4343; WK_LAUNCH_VERIFY_REASON=forced; [ "$WK_WAIT_COUNT" -eq 1 ]; }\n')
        result = self.run_wk('new', 'recover', '--exact-name', '--resume', SID,
                             '--config-dir', str(cfg), str(project))
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(json.loads((self.spawn / 'tree.json').read_text())['recover']['unverified'])
        self.assertNotIn('-X quit', self.screen_log.read_text(errors='replace'))

    def test_timeout_leaves_diagnostics_and_names_the_folder(self):
        project, cfg = self.prepare()
        # 待機の記録が繰り返されること(2 回以上)を見るので、負荷下でも 1 回で終わらない長さにする。
        self.env["WK_LAUNCH_TIMEOUT_SEC"] = "3"
        result = self.run_wk("new", "recover", "--exact-name", "--resume", SID,
                             "--config-dir", str(cfg), str(project))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        first = result.stderr.splitlines()[0]
        self.assertTrue(first.startswith(f"FAIL recover {project} タイムアウト: screen窓なし"), first)
        dirs = self.diag_dirs()
        self.assertEqual(len(dirs), 1)
        diag = dirs[0]
        self.assertRegex(diag.name, r"^\d{8}T\d{6}Z-")
        self.assertIn(str(diag), first)

        cmd = (diag / "cmd.txt").read_text()
        self.assertIn("CLAUDE_CONFIG_DIR", cmd)
        self.assertIn("CLAUDE_CODE_SESSION_ID", cmd)  # unset list, names only
        self.assertNotIn(SECRET_PATH_TOKEN, cmd)
        self.assertIn("--resume", cmd)
        self.assertIn(str(project), cmd)

        self.assertIn("screen-stderr-marker", (diag / "screen.stderr").read_text())
        self.assertTrue(wait_until(lambda: "claude-stderr-marker" in
                                   (diag / "claude.stderr").read_text()))
        # stderr is still forwarded to the terminal (screen pty stand-in).
        self.assertTrue(wait_until(lambda: "claude-stderr-marker" in self.tty_out.read_text()))

        timeline = (diag / "timeline.log").read_text().splitlines()
        waits = [line for line in timeline if "\twait\t" in line]
        self.assertGreaterEqual(len(waits), 2, timeline)
        self.assertTrue(all("screen窓なし" in line for line in waits), waits)
        self.assertRegex(waits[0], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\t")

        for snapshot in ("screen-ls.txt", "ps.txt", "state.txt", "claude-stderr-tail.txt"):
            self.assertTrue((diag / snapshot).is_file(), snapshot)
        self.assertNotIn(SECRET_PATH_TOKEN, (diag / "ps.txt").read_text())
        self.assertIn("FAIL", (diag / "result").read_text())

        launched = self.screen_log.read_bytes().decode("utf-8", "replace")
        self.assertIn("claude.stderr", launched)
        self.assertNotIn(" 2>/dev/null", launched)

    def test_success_keeps_output_format_and_records_result(self):
        project, _ = self.prepare(wait_override=True)
        result = self.run_wk("new", "recover", "--exact-name", "--resume", SID, str(project))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, f"OK recover {project} pid=4343\n")
        dirs = self.diag_dirs()
        self.assertEqual(len(dirs), 1)
        self.assertTrue((dirs[0] / "result").read_text().startswith("OK pid=4343"))

    def test_success_clears_stale_suspended_marker(self):
        # restart / wk-req --resume で戻した窓に古い停止の印が残ると、wk ls が窓を
        # suspended と表示し続ける(demo-14)。起動確認に成功したら経路を問わず消す。
        project, _ = self.prepare(wait_override=True)
        sid_dir = self.home / ".local/share/wk-spawn/sid"
        sid_dir.mkdir(parents=True, exist_ok=True)
        marker = sid_dir / "recover.suspended"
        marker.write_text("2026-11-02T11:27:00Z\n")
        other = sid_dir / "other.suspended"
        other.write_text("2026-11-02T11:27:00Z\n")
        result = self.run_wk("new", "recover", "--exact-name", "--resume", SID, str(project))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, f"OK recover {project} pid=4343\n")
        self.assertFalse(marker.exists())
        self.assertTrue(other.exists())  # 他の窓の印には触れない
        self.assertIn("停止の印(.suspended)を外しました", result.stderr)

    def test_failed_launch_keeps_suspended_marker(self):
        project, cfg = self.prepare()
        sid_dir = self.home / ".local/share/wk-spawn/sid"
        sid_dir.mkdir(parents=True, exist_ok=True)
        marker = sid_dir / "recover.suspended"
        marker.write_text("2026-11-02T11:27:00Z\n")
        result = self.run_wk("new", "recover", "--exact-name", "--resume", SID,
                             "--config-dir", str(cfg), str(project))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertTrue(marker.exists())

    def test_request_id_from_spawner_is_recorded(self):
        project, _ = self.prepare(wait_override=True)
        self.env["WK_SPAWN_REQUEST_ID"] = "req-123-456"
        requests = self.spawn / 'requests'
        requests.mkdir(parents=True, exist_ok=True)
        (requests / 'req-123-456.ctx').write_text(json.dumps(dict(parent='', depth=0, root='', parent_session_id='')))
        result = self.run_wk("new", "recover", "--exact-name", "--resume", SID, str(project))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.diag_dirs()[0] / "request_id").read_text().strip(), "req-123-456")

    def test_diag_can_be_disabled(self):
        project, _ = self.prepare(wait_override=True)
        self.env["WK_LAUNCH_DIAG"] = "0"
        result = self.run_wk("new", "recover", "--exact-name", "--resume", SID, str(project))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.diag_dirs(), [])

    def test_old_and_excess_folders_are_pruned(self):
        project, _ = self.prepare(wait_override=True)
        base = self.launch_root / "recover"
        old = base / "20200101T000000Z-old"
        old.mkdir(parents=True)
        stamp = time.time() - 20 * 86400
        os.utime(old, (stamp, stamp))
        for index in range(4):
            (base / f"20000101T00000{index}Z-keep{index}").mkdir()
        (base / "not-a-diag-folder").mkdir()
        self.env["WK_LAUNCH_DIAG_KEEP_PER_NAME"] = "3"
        result = self.run_wk("new", "recover", "--exact-name", "--resume", SID, str(project))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        names = sorted(p.name for p in base.iterdir())
        self.assertNotIn(old.name, names)
        self.assertIn("not-a-diag-folder", names)  # foreign entries untouched
        diag_names = [n for n in names if n != "not-a-diag-folder"]
        self.assertEqual(len(diag_names), 3, names)
        self.assertTrue(any(not n.startswith("2000") for n in diag_names), names)  # current kept


class LaunchLogCommandTests(LaunchDiagBase):
    def test_launch_log_shows_latest_and_all(self):
        project, _ = self.prepare()
        for attempt in range(2):
            if attempt:
                # The stand-in exits immediately; reset its unverified ledger
                # so this diagnostic test can simulate a separate launch.
                (self.spawn / 'tree.json').unlink()
            self.run_wk("new", "recover", "--exact-name", "--resume", SID, str(project))
            time.sleep(1.1)
        dirs = self.diag_dirs()
        self.assertEqual(len(dirs), 2)
        latest = self.run_wk("launch-log", "recover")
        self.assertEqual(latest.returncode, 0, latest.stdout + latest.stderr)
        self.assertIn(str(dirs[-1]), latest.stdout)
        self.assertNotIn(str(dirs[0]), latest.stdout)
        self.assertIn("screen窓なし", latest.stdout)
        self.assertIn("claude-stderr-marker", latest.stdout)
        every = self.run_wk("launch-log", "recover", "--all")
        self.assertEqual(every.returncode, 0, every.stdout + every.stderr)
        self.assertIn(str(dirs[0]), every.stdout)
        self.assertIn(str(dirs[1]), every.stdout)

    def test_launch_log_rejects_bad_name_and_reports_missing(self):
        self.prepare()
        bad = self.run_wk("launch-log", "../etc")
        self.assertNotEqual(bad.returncode, 0)
        missing = self.run_wk("launch-log", "nothing-here")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("nothing-here", missing.stdout + missing.stderr)

    def test_usage_mentions_launch_log(self):
        self.prepare()
        result = self.run_wk("help")
        self.assertIn("sc launch-log", result.stdout + result.stderr)


class SpawnerDiagTests(LaunchDiagBase):
    def test_orphan_context_cleanup_preserves_active_request(self):
        self.start_spawner()
        req = self.spawn / 'requests'
        orphan = req / 'orphan.ctx'; orphan.write_text('{}')
        old = time.time() - 1200; os.utime(orphan, (old, old))
        active = req / 'req-1-1.ctx'; active.write_text('{}'); os.utime(active, (old, old))
        self.put_request('req-1-1', 'alpha')
        self.assertTrue(wait_until(lambda: (self.spawn / 'spawner.current').exists()))
        self.assertTrue(active.exists())
        self.assertTrue(wait_until(lambda: not orphan.exists(), timeout=15))

    def start_spawner(self):
        bindir = self.home / ".local/bin"
        bindir.mkdir(parents=True, exist_ok=True)
        fake_wk = bindir / "sc"
        fake_wk.write_text('''#!/bin/bash
printf '%s\\n' "${WK_SPAWN_REQUEST_ID:-}" >> "$HOME/wk-request-ids"
echo "fake wk new $* line1"
echo "fake wk stderr line2" >&2
sleep "${TEST_WK_SLEEP:-0}"
echo "OK $2 /nowhere pid=1"
''')
        fake_wk.chmod(0o700)
        fake_screen = bindir / "screen"
        fake_screen.write_text("#!/bin/bash\nexit 0\n")
        fake_screen.chmod(0o700)
        env = dict(self.env, WK_SPAWN_CANCEL_GRACE_SEC="0", WK_SPAWN_WAIT_POLL_SEC="0.1",
                   WK_SPAWN_PROGRESS_SEC="1", TEST_WK_SLEEP="2",
                   SCREENDIR=str(self.home / "screens"))
        (self.home / "screens").mkdir(mode=0o700)
        shutil.copy2(ROOT / "bin/sc-spawner.sh", bindir / "sc-spawner.sh")
        shutil.copy2(ROOT / "bin/wk-common.sh", bindir / "wk-common.sh")
        proc = subprocess.Popen(["/bin/bash", str(bindir / "sc-spawner.sh")], env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def stop():
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(5)
        self.addCleanup(stop)
        self.assertTrue(wait_until(lambda: (self.spawn / "requests").is_dir()))
        return proc, stop

    def put_request(self, request_id, name):
        req = self.spawn / "requests"
        tmp = req / (request_id + ".req.tmp")
        tmp.write_text(f"{name}\t\n")
        tmp.rename(req / (request_id + ".req"))

    def test_spawner_logs_timing_queue_and_keeps_full_output(self):
        proc, stop = self.start_spawner()
        log = self.spawn / "spawner.log"
        self.assertTrue(wait_until(lambda: (self.spawn / "spawner.pid").is_file()))
        self.assertEqual((self.spawn / "spawner.pid").read_text().split()[0], str(proc.pid))
        self.put_request("req-1-1", "alpha")
        self.assertTrue(wait_until(lambda: (self.spawn / "spawner.current").is_file()))
        self.assertIn("req-1-1", (self.spawn / "spawner.current").read_text())
        self.put_request("req-2-2", "beta")
        self.assertTrue(wait_until(
            lambda: (self.spawn / "results/req-2-2.result").is_file(), timeout=30))
        stop()
        text = log.read_text()
        self.assertIn("id=req-1-1 claimed", text)
        self.assertRegex(text, r"id=req-2-2 queued: waiting for id=req-1-1")
        self.assertRegex(text, r"id=req-1-1 still running sc new alpha elapsed=\d+s queued=1")
        self.assertRegex(text, r"id=req-1-1 finished rc=0 elapsed=\d+s start=\S+ end=\S+")
        self.assertRegex(text, r"id=req-2-2 claimed queued_sec=\d+")
        out = (self.spawn / "spawner-out/req-1-1.out").read_text()
        self.assertIn("fake wk new new alpha", out)
        self.assertIn("fake wk stderr line2", out)
        self.assertIn("OK alpha /nowhere pid=1", out)
        ids = (self.home / "wk-request-ids").read_text().split()
        self.assertEqual(ids, ["req-1-1", "req-2-2"])
        self.assertFalse((self.spawn / "spawner.current").exists())
        self.assertFalse((self.spawn / "spawner.pid").exists())


class WkReqTimeoutTests(LaunchDiagBase):
    def run_req(self, project):
        return subprocess.run(
            [str(ROOT / "bin/wk-req"), "recover", "--exact-name", "--resume", SID, str(project)],
            env=self.env, text=True, capture_output=True, timeout=30)

    def test_unclaimed_request_reports_claim_state_and_spawner(self):
        project, _ = self.prepare()
        self.env.update(WK_REQUEST_TIMEOUT_SEC="1", WK_REQUEST_POLL_INTERVAL_SEC="0.05")
        result = self.run_req(project)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        lines = result.stderr.splitlines()
        self.assertTrue(lines[0].startswith(f"FAIL recover {project} "), lines)
        detail = "\n".join(lines[1:])
        self.assertIn("未claim", detail)
        self.assertIn("spawner=", detail)

    def test_claimed_request_reports_busy_spawner_and_diag_folder(self):
        project, _ = self.prepare()
        self.env.update(WK_REQUEST_TIMEOUT_SEC="2", WK_REQUEST_POLL_INTERVAL_SEC="0.05")
        (self.spawn / "requests").mkdir(parents=True, exist_ok=True)
        (self.spawn / "spawner.pid").write_text(f"{os.getpid()}\n")
        (self.spawn / "spawner.current").write_text(
            f"req-other-1\tother\t{int(time.time()) - 30}\n")
        proc = subprocess.Popen(
            [str(ROOT / "bin/wk-req"), "recover", "--exact-name", "--resume", SID, str(project)],
            env=self.env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        req_dir = self.spawn / "requests"
        self.assertTrue(wait_until(lambda: list(req_dir.glob("*.req"))))
        request = list(req_dir.glob("*.req"))[0]
        request_id = request.stem
        request.unlink()  # claimed, never answered
        diag = self.launch_root / "recover" / "20990101T000000Z-x"
        diag.mkdir(parents=True)
        (diag / "request_id").write_text(request_id + "\n")
        stdout, stderr = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 1, stdout + stderr)
        lines = stderr.splitlines()
        self.assertTrue(lines[0].startswith(f"FAIL recover {project} "), lines)
        detail = "\n".join(lines[1:])
        self.assertIn("claim済み", detail)
        self.assertIn(f"spawner=alive pid={os.getpid()}", detail)
        self.assertIn("req-other-1", detail)
        self.assertIn(str(diag), detail)


if __name__ == "__main__":
    unittest.main()

"""Antigravity screen routing with a stub agy and hermetic wk state."""

import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
SID = "8a211111-1111-4111-8111-111111111111"
OTHER = "8a222222-2222-4222-8222-222222222222"
FOOTER = "? for shortcuts   auto · gemini-4-neon-high · high"
COMPOSER = "──────────────────\n>\n" + FOOTER + "\n"
IDLE = "⣾  Generating...\n\nPrevious response\n" + COMPOSER
BUSY = "Previous response\n⣾  Generating...\n" + COMPOSER

AGY_STUB = r"""
import json, os, sys
from pathlib import Path
home = Path.home()
args = sys.argv[1:]
log = Path(args[args.index("--log-file") + 1])
(home / "launch.json").write_text(json.dumps({"cwd": os.getcwd(), "argv": args, "env": {k: os.environ.get(k) for k in ("WK_SESSION_NAME", "WK_AGENT", "WK_DEPTH", "WK_ROOT", "CLAUDE_CODE_SESSION_ID")}, "git_env": {k: os.environ.get(k) for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}}))
if "--conversation" in args or "--continue" in args:
    if "--conversation" in args:
        sid = args[args.index("--conversation") + 1]
    else:
        sid = os.environ["FAKE_SID"]
    log.write_text("I0000 00:00:00.000000 1 server.go:1283] Starting conversation update stream for " + sid + "\n")
"""

GEMINI_STUB = r"""
import json, os, sys
from pathlib import Path

(Path.home() / "gemini-launch.json").write_text(
    json.dumps({"cwd": os.getcwd(), "argv": sys.argv[1:]})
)
"""

SCREEN_STUB = r"""
import json, os, subprocess, sys
from pathlib import Path

home = Path.home()
args = sys.argv[1:]
live = home / "screen-id"
posted = home / "keys.jsonl"
if args == ["-ls"]:
    if live.exists():
        if os.environ.get("FAKE_OTHER_SCREEN"):
            print("\t" + os.environ["FAKE_OTHER_SCREEN"] + "\t(Detached)")
        print("\t" + live.read_text() + "\t(Detached)")
    for window in home.glob("gemini-screen-*"):
        print("\t" + window.read_text() + "\t(Detached)")
    sys.exit(0)
if len(args) >= 4 and args[:2] == ["-S", os.environ.get("FAKE_OTHER_SCREEN")] and args[2:4] == ["-X", "quit"]:
    (home / "other-killed").write_text(args[1])
    sys.exit(0)
if args[:2] == ["-U", "-dmS"]:
    name = args[2]
    if name.startswith("wkg-"):
        live = home / ("gemini-screen-" + name)
    live.write_text("42420." + name)
    sys.exit(subprocess.run(args[3:]).returncode)
if args[0] == "-S" and args[1].startswith("wkg-"):
    window = home / ("gemini-screen-" + args[1])
    if not window.exists():
        sys.exit(1)
    if "hardcopy" in args:
        Path(args[-1]).write_text(" > Type your message\n")
        sys.exit(0)
if not live.exists() or args[0] != "-S" or args[1] not in (live.read_text(), live.read_text().split(".", 1)[1]):
    sys.exit(1)
idx = args.index("-X")
command = args[idx + 1]
values = args[idx + 2:]
if command == "hardcopy":
    Path(values[-1]).write_bytes((home / "viewport").read_bytes())
elif command == "stuff":
    with posted.open("a") as stream:
        stream.write(json.dumps(values[0]) + "\n")
    if values[0] == "\r" and "Do you trust the contents of this project?" in (home / "viewport").read_text():
        (home / "viewport").write_text("> Type your message\n")
    elif values[0] == "\r":
        content = [json.loads(line) for line in posted.read_text().splitlines()]
        if content[-2] == "/quit":
            live.unlink()
        else:
            if "FAKE_POST_SUBMIT_VIEWPORT" in os.environ:
                (home / "viewport").write_text(os.environ["FAKE_POST_SUBMIT_VIEWPORT"])
            sid = os.environ["FAKE_SID"]
            (home / ".gemini/antigravity-cli/conversations" / (sid + ".db")).touch()
            argv = json.loads((home / "launch.json").read_text())["argv"]
            path = Path(argv[argv.index("--log-file") + 1])
            path.write_text("I0000 00:00:00.000000 1 server.go:1283] Starting conversation update stream for " + sid + "\n")
elif command == "quit":
    live.unlink()
"""


class AgyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="wk-agy-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.project = self.home / "project with spaces"
        self.project.mkdir()
        self.conf = self.home / ".config/sc"
        self.conf.mkdir(parents=True)
        self.projects = self.conf / "projects.conf"
        self.projects.write_text(f"configured,alias|{self.project}|agy\n")
        self.db_dir = self.home / ".gemini/antigravity-cli/conversations"
        self.db_dir.mkdir(parents=True)
        self.ledger = self.home / ".local/share/wk-spawn/sid"
        self.viewport = self.home / "viewport"
        self.viewport.write_text(IDLE)
        executables = self.home / ".local/bin"
        executables.mkdir(parents=True)
        # sc-spawner resets PATH, starting with the fixture's ~/.local/bin.
        if os.environ.get("WK_VERIFY_PS"):
            (executables / "ps").symlink_to(os.environ["WK_VERIFY_PS"])
        self.agy = executables / "agy"
        self.gemini = executables / "gemini"
        self.screen = executables / "screen"
        for path, body in [
            (self.agy, AGY_STUB), (self.gemini, GEMINI_STUB), (self.screen, SCREEN_STUB),
        ]:
            path.write_text("#!/usr/bin/env python3\n" + body)
            path.chmod(0o700)
        for bin_name in ["wk", "wk-req"]:
            (executables / bin_name).symlink_to(ROOT / "bin" / bin_name)

        # The screen stand-in has no tty or process tree. The verifier must
        # still select the agy executable and observe the cwd used by the stub.
        (self.conf / "sc.conf").write_text(
            'wk_find_claude_pid() { [ "$2" = "$WK_AGY_BIN" ] && echo 42421; }\n'
            'wk_find_named_claude_pid() { return 1; }\n'
            'wk_pid_cwd() { python3 -c \'import json, pathlib; '
            'print(json.loads((pathlib.Path.home() / "launch.json").read_text())["cwd"])\'; }\n'
            'wk_self_asid() { return 1; }\n'
        )
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(("WK_", "SC_", "CLAUDE_"))
                    and key not in {"STY", "SCREENDIR", "BASH_ENV"}}
        self.env.update(
            HOME=str(self.home), WK_AGY_BIN=str(self.agy), WK_SCREEN=str(self.screen),
            WK_GEMINI_BIN=str(self.gemini), WK_GEMINI_LAUNCH_TIMEOUT="5",
            PATH=f"{executables}{os.pathsep}{os.environ['PATH']}",
            WK_SCRATCH_CLEANUP="0", WK_TMP_DIR=str(self.home / "tmp"), WK_LAUNCH_DIAG="0",
            WK_PYTHON3=sys.executable,
            WK_LAUNCH_TIMEOUT_SEC="0", WK_AGY_RESUME_TIMEOUT_SEC="0",
            WK_SPAWN_CANCEL_GRACE_SEC="0",
            WK_SPAWN_WAIT_POLL_SEC="0.05", FAKE_SID=SID,
        )
        # /bin/ps cannot run in the verification sandbox; sc uses the prepared copy by this name.
        if os.environ.get("WK_VERIFY_PS"):
            self.env["WK_VERIFY_PS"] = os.environ["WK_VERIFY_PS"]

    def init_auto_repo(self):
        for args in (('init', '-q'), ('config', 'user.name', 'Test'),
                     ('config', 'user.email', 'test@example.invalid'),
                     ('commit', '--allow-empty', '-qm', 'initial')):
            subprocess.run(['git', '-C', str(self.project), *args], check=True,
                           capture_output=True, env=self.env)

    def test_auto_checkout_cancellation_prevents_screen_launch(self):
        self.init_auto_repo()
        requests = self.home / '.local/share/wk-spawn/requests'
        requests.mkdir(parents=True)
        hook = self.project / '.git/hooks/post-checkout'
        hook.write_text('#!/bin/sh\ntouch "$HOME/.local/share/wk-spawn/requests/test.cancel"\n')
        hook.chmod(0o700)
        self.env['WK_SPAWN_REQUEST_ID'] = 'test'
        result = self.command('wk', 'new', 'cancelled', '--agent', 'agy', '--auto', self.project, check=False)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('cancel', result.stderr)
        self.assertFalse((self.home / 'launch.json').exists())
        self.assertEqual(self.auto_worktrees(), [])

    def auto_worktrees(self):
        listing = subprocess.check_output(['git', '-C', str(self.project), 'worktree', 'list', '--porcelain'],
                                          env=self.env, text=True)
        self.assertEqual(listing.count('-wk-auto-'), len(list(self.home.glob(self.project.name + '-wk-auto-*'))))
        return re.findall(r'^worktree (.*-wk-auto-.*)$', listing, re.MULTILINE)

    def test_auto_cancel_during_checkout_stops_the_hook(self):
        self.init_auto_repo()
        requests = self.home / '.local/share/wk-spawn/requests'
        requests.mkdir(parents=True)
        hook = self.project / '.git/hooks/post-checkout'
        hook.write_text('#!/bin/sh\ntouch "$HOME/.local/share/wk-spawn/requests/test.cancel"\nsleep 60\n')
        hook.chmod(0o700)
        self.env['WK_SPAWN_REQUEST_ID'] = 'test'
        started = time.monotonic()
        result = self.command('wk', 'new', 'cancelled', '--agent', 'agy', '--auto', self.project, check=False)
        self.assertLess(time.monotonic() - started, 30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('request cancelled: cancel-marker', result.stderr)
        self.assertEqual(self.auto_worktrees(), [])

    def test_auto_screen_failure_removes_the_unused_worktree(self):
        self.init_auto_repo()
        self.screen.write_text('#!/bin/sh\necho "No Sockets found"\nexit 1\n')
        for agent in ('agy', 'gemini'):
            with self.subTest(agent=agent):
                result = self.command('wk', 'new', 'broken' + agent, '--agent', agent, '--auto', self.project, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('screen launch failed', result.stderr)
                self.assertEqual(self.auto_worktrees(), [], result.stderr)
                self.assertEqual(list(self.ledger.glob('*.launching')), [])

    def test_auto_unverified_launch_keeps_the_worktree(self):
        self.init_auto_repo()
        with (self.conf / 'sc.conf').open('a') as f:
            f.write('\nwk_wait_for_launch() { WK_LAUNCH_VERIFY_REASON=forced; return 1; }\n')
        result = self.wk('new', 'kept', '--agent', 'agy', '--auto', self.project, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.auto_worktrees()), 1)
        self.assertEqual((self.ledger / 'kept-1.launching').read_text().strip(), self.auto_worktrees()[0])

    def test_launch_whose_agent_already_ended_keeps_the_worktree(self):
        self.init_auto_repo()
        worktree = subprocess.run([sys.executable, str(ROOT / 'bin/wk_auto_worktree.py'), str(self.project)],
                                  env=self.env, check=True, capture_output=True, text=True).stdout.strip()
        with (self.conf / 'sc.conf').open('a') as f:
            f.write('\nwk_wait_for_launch() { WK_LAUNCH_VERIFY_REASON=ended; return 1; }\n'
                    'wk_session_lifecycle_state() { echo absent; }\n')
        result = self.wk('new', 'child', '--exact-name', '--agent', 'agy', worktree, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('session child uses it', self.remove_worktree(worktree).stderr)
        self.assertTrue(Path(worktree).is_dir())

    def remove_worktree(self, path):
        return subprocess.run([sys.executable, str(ROOT / 'bin/wk_auto_worktree.py'), '--remove', str(self.project), path],
                              env=self.env, capture_output=True, text=True)

    def test_worktree_is_in_use_from_the_request_to_the_session_record(self):
        self.init_auto_repo()
        worktree = subprocess.run([sys.executable, str(ROOT / 'bin/wk_auto_worktree.py'), str(self.project)],
                                  env=self.env, check=True, capture_output=True, text=True).stdout.strip()
        agent = self.agy.read_text()
        self.agy.write_text(agent + 'import glob\n(home / "records").write_text(" ".join(sorted('
                            'Path(p).suffix for p in glob.glob(str(home / ".local/share/wk-spawn/requests/*"))'
                            ' + glob.glob(str(home / ".local/share/wk-spawn/sid/child*")))))\n')
        self.start_spawner()
        self.command('wk-req', 'child', '--exact-name', '--agent', 'agy', worktree)
        during = (self.home / 'records').read_text().split()
        self.assertIn('.claimed', during)
        self.assertIn('.launching', during)
        self.assertNotIn('.req', during)
        self.assertNotIn('.sid', during)
        self.assertEqual(self.record('child')[1], worktree)
        self.assertFalse((self.ledger / 'child.launching').exists())
        requests = self.ledger.parent / 'requests'
        deadline = time.monotonic() + 10
        while list(requests.glob('*.claimed')) and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertEqual(list(requests.glob('*.claimed')), [])

    def test_additional_directory_keeps_the_worktree_after_launch(self):
        self.init_auto_repo()
        self.start_spawner()
        def create():
            return subprocess.run([sys.executable, str(ROOT / 'bin/wk_auto_worktree.py'), str(self.project)],
                                  env=self.env, check=True, capture_output=True, text=True).stdout.strip()
        first, second = create(), create()
        self.command('wk-req', 'child', '--exact-name', '--agent', 'agy',
                     '--add-dir', first, '--add-dir', second, self.project)
        requests = self.ledger.parent / 'requests'
        deadline = time.monotonic() + 10
        while list(requests.glob('*.claimed')) and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertEqual(list(requests.glob('*.claimed')), [])
        self.assertEqual(self.record('child')[1], str(self.project))
        self.observe_conversations(SID)
        for step in ('launched', 'restarted'):
            with self.subTest(step=step):
                if step == 'restarted':
                    self.wk('restart', 'child')
                for worktree in (first, second):
                    self.assertIn('session child uses it', self.remove_worktree(worktree).stderr)
                    self.assertTrue(Path(worktree).is_dir())

    def test_relative_additional_directory_keeps_the_worktree(self):
        self.init_auto_repo()
        worktree = subprocess.run([sys.executable, str(ROOT / 'bin/wk_auto_worktree.py'), str(self.project)],
                                  env=self.env, check=True, capture_output=True, text=True).stdout.strip()
        # agy resolves it from its own working directory.
        self.wk('new', 'child', '--exact-name', '--agent', 'agy', '--add-dir', '../' + Path(worktree).name, self.project)
        self.assertIn('session child uses it', self.remove_worktree(worktree).stderr)

    def test_failed_launch_does_not_keep_the_additional_directory(self):
        self.init_auto_repo()
        worktree = subprocess.run([sys.executable, str(ROOT / 'bin/wk_auto_worktree.py'), str(self.project)],
                                  env=self.env, check=True, capture_output=True, text=True).stdout.strip()
        self.screen.write_text('#!/bin/sh\necho "No Sockets found"\nexit 1\n')
        result = self.wk('new', 'child', '--exact-name', '--agent', 'agy', '--add-dir', worktree, self.project, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.remove_worktree(worktree).returncode, 0)
        self.assertFalse(Path(worktree).exists())

    def test_session_without_a_record_keeps_its_worktree(self):
        self.init_auto_repo()
        worktree = subprocess.run([sys.executable, str(ROOT / 'bin/wk_auto_worktree.py'), str(self.project)],
                                  env=self.env, check=True, capture_output=True, text=True).stdout.strip()
        # Claude runs, but never writes a transcript.
        self.agy.write_text('#!/usr/bin/env python3\nimport json, os, pathlib, sys\n'
                            '(pathlib.Path.home() / "launch.json").write_text('
                            'json.dumps({"cwd": os.getcwd(), "argv": sys.argv[1:]}))\n')
        self.env.update(WK_CLAUDE_BIN=str(self.agy), WK_SID_DETECT_TIMEOUT_SEC='0')
        result = self.wk('new', 'child', '--exact-name', worktree, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.ledger / 'child.sid').exists(), result.stderr)
        kept = self.remove_worktree(worktree)
        self.assertIn('starting session child uses it', kept.stderr)
        self.assertTrue(Path(worktree).is_dir())

    def test_failed_gemini_registration_keeps_its_worktree(self):
        self.init_auto_repo()
        # The window opens, but the session record cannot be written.
        blocked = self.home / 'gemini-state'
        blocked.mkdir()
        self.env['WK_GEMINI_STATE_DIR'] = str(blocked)
        self.gemini.write_text(self.gemini.read_text() + 'Path(os.environ["HOME"], "gemini-state").chmod(0o500)\n')
        self.addCleanup(blocked.chmod, 0o700)
        result = self.command('wk', 'new', 'child', '--exact-name', '--agent', 'gemini', '--auto', self.project, check=False)
        self.assertNotEqual(result.returncode, 0)
        worktree, = self.auto_worktrees()
        self.assertEqual((self.ledger / 'child.launching').read_text().strip(), worktree)
        self.assertIn('starting session child uses it', self.remove_worktree(worktree).stderr)

    def start_auto(self, name):
        self.init_auto_repo()
        self.start_spawner()
        self.wk('new', name, '--exact-name', '--agent', 'agy', '--auto', self.project)
        self.observe_conversations(SID)
        cwd = self.launch()['cwd']
        self.assertIn('--dangerously-skip-permissions', self.launch()['argv'])
        return cwd

    def test_restart_keeps_auto_in_the_dedicated_worktree(self):
        cwd = self.start_auto('unattended')
        for command in ('restart', 'resume'):
            with self.subTest(command=command):
                if command == 'resume':
                    self.wk('suspend', 'unattended')
                self.env['GIT_DIR'] = str(self.project / '.git')
                result = self.wk(command, 'unattended')
                del self.env['GIT_DIR']
                launch = self.launch()
                self.assertEqual(launch['cwd'], cwd)
                self.assertIn('--dangerously-skip-permissions', launch['argv'])
                self.assertEqual(launch['argv'][-2:], ['--conversation', SID])
                self.assertIsNone(launch['git_env']['GIT_DIR'])
                self.assertNotIn('WARNING', result.stderr)
        self.assertEqual(self.auto_worktrees(), [cwd])

    def test_restart_without_auto_record_uses_normal_permissions(self):
        cwd = self.start_auto('unrecorded')
        (self.ledger.parent / 'auto/unrecorded.auto').unlink()
        result = self.wk('restart', 'unrecorded')
        self.assertEqual(self.launch()['cwd'], cwd)
        self.assertNotIn('--dangerously-skip-permissions', self.launch()['argv'])
        self.assertIn('WARNING unrecorded', result.stderr)

    def test_failed_normal_launch_does_not_leave_the_auto_record(self):
        cwd = self.start_auto('relaunched')
        self.wk('status', 'relaunched', '--json')
        self.wk('kill', 'relaunched')
        conf = self.conf / 'sc.conf'
        usual = conf.read_text()
        # The first check passes, so the sid is published; the last one fails.
        conf.write_text(usual + '\nwk_wait_for_launch() { if [ -e "$HOME/checked" ]; then '
                        'WK_LAUNCH_VERIFY_REASON=forced; return 1; fi; touch "$HOME/checked"; WK_LAUNCH_PID=42421; }\n')
        result = self.wk('new', 'relaunched', '--exact-name', '--agent', 'agy', '--resume', SID, cwd, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('forced', result.stderr)
        self.assertEqual(self.record('relaunched')[:2], [SID, cwd])
        conf.write_text(usual)
        self.wk('kill', 'relaunched')
        self.wk('admission-reclaim', 'relaunched', '--confirmed-stopped')
        self.wk('restart', 'relaunched')
        self.assertNotIn('--dangerously-skip-permissions', self.launch()['argv'])

    def test_restart_outside_the_dedicated_worktree_uses_normal_permissions(self):
        self.start_spawner()
        self.wk('new', 'plain', '--exact-name', '--agent', 'agy', self.project)
        self.observe_conversations(SID)
        record = self.ledger.parent / 'auto/plain.auto'
        self.assertFalse(record.exists())
        record.parent.mkdir(exist_ok=True)
        record.write_text(f'{self.project}\n')
        result = self.wk('restart', 'plain')
        self.assertNotIn('--dangerously-skip-permissions', self.launch()['argv'])
        self.assertIn('WARNING plain', result.stderr)
        self.assertFalse(record.exists())

    def test_claude_restart_keeps_auto_in_the_dedicated_worktree(self):
        self.init_auto_repo()
        cwd = subprocess.run([sys.executable, str(ROOT / 'bin/wk_auto_worktree.py'), str(self.project)],
                             env=self.env, check=True, capture_output=True, text=True).stdout.strip()
        self.ledger.mkdir(parents=True)
        (self.ledger / 'alias.sid').write_text(f'{SID}\t{cwd}\t-\tclaude-launch\n')
        transcript = self.home / '.claude/projects' / re.sub(r'[^A-Za-z0-9]', '-', cwd)
        transcript.mkdir(parents=True)
        (transcript / f'{SID}.jsonl').write_text('{"type":"user"}\n')
        record = self.ledger.parent / 'auto/alias.auto'
        record.parent.mkdir()
        record.write_text(cwd + '\n')
        self.agy.write_text('#!/usr/bin/env python3\nimport json, os, pathlib, sys\n'
                            '(pathlib.Path.home() / "launch.json").write_text('
                            'json.dumps({"cwd": os.getcwd(), "argv": sys.argv[1:]}))\n')
        self.env.update(WK_CLAUDE_BIN=str(self.agy), WK_RESUME_DIALOG_WATCH_SEC='0')
        self.start_spawner()
        self.wk('restart', 'alias', check=False)
        self.assertEqual(self.launch()['cwd'], cwd)
        self.assertIn('--dangerously-skip-permissions', self.launch()['argv'])
        self.assertIn(SID, self.launch()['argv'])

    def test_terminated_auto_launch_cleans_the_checkout(self):
        self.init_auto_repo()
        hook = self.project / '.git/hooks/post-checkout'
        hook.write_text('#!/bin/sh\ntouch "$HOME/hook-started"\nsleep 60\n')
        hook.chmod(0o700)
        launch = subprocess.Popen([ROOT / 'bin/wk', 'new', 'stopped', '--agent', 'agy', '--auto', str(self.project)],
                                  env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 20
        while not (self.home / 'hook-started').exists() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue((self.home / 'hook-started').exists())
        launch.terminate()
        self.assertNotEqual(launch.wait(timeout=20), 0)
        self.assertEqual(self.auto_worktrees(), [])
        self.assertEqual(list((self.ledger / '.locks').iterdir()), [])

    def test_restart_auto_flag_is_internal(self):
        result = self.command('wk-req', 'direct', '--agent', 'agy', '--restart-auto', self.project, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('--restart-auto', result.stderr)

    def test_help_explains_the_auto_worktree(self):
        for binary, args in (('wk', ('new', '--help')), ('wk-req', ('--help',)), ('wk', ('--help',))):
            with self.subTest(binary=binary, args=args):
                self.assertIn('-wk-auto-', self.command(binary, *args, check=False).stdout)

    def test_auto_launch_clears_git_context(self):
        self.init_auto_repo()
        self.env.update(GIT_DIR=str(self.project/'.git'), GIT_WORK_TREE=str(self.project),
                        GIT_INDEX_FILE=str(self.project/'.git/index'))
        result = self.command('wk', 'new', 'isolated', '--agent', 'agy', '--auto', self.project, check=False)
        self.assertTrue((self.home/'launch.json').exists(), result.stdout + result.stderr)
        launch = json.loads((self.home/'launch.json').read_text())
        self.assertNotEqual(launch['cwd'], str(self.project))
        for key in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE'):
            self.assertIsNone(launch['git_env'][key])

    def test_claude_auto_rechecks_allowed_directory_and_cleans_worktree(self):
        self.init_auto_repo()
        self.projects.write_text(f'limited|{self.project}|claude|{self.home}/account|{self.project.name}\n')
        self.env['WK_CLAUDE_BIN'] = str(self.agy)
        result = self.command('wk', 'new', 'limited', '--auto', self.project, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('許可dir', result.stderr)
        listing = subprocess.check_output(['git', '-C', str(self.project), 'worktree', 'list', '--porcelain'], env=self.env, text=True)
        self.assertNotIn('-wk-auto-', listing)
        self.assertFalse((self.home/'launch.json').exists())

    def command(self, binary, *args, check=True):
        result = subprocess.run(
            [ROOT / "bin" / binary, *map(str, args)], env=self.env,
            capture_output=True, text=True, timeout=120,
        )
        if check:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def wk(self, *args, **kwargs):
        return self.command("wk", *args, **kwargs)

    def record(self, name):
        return (self.ledger / f"{name}.sid").read_text().rstrip("\n").split("\t")

    def launch(self):
        return json.loads((self.home / "launch.json").read_text())

    def observe_conversations(self, *sids):
        for sid in sids:
            (self.db_dir / (sid + ".db")).touch()
        log = Path(self.launch()["argv"][1])
        log.write_text("".join(f"I00 server.go:1283] Starting conversation update stream for {sid}\n"
                               for sid in sids))

    def status(self, name):
        return json.loads(self.wk("status", name, "--json").stdout)["sessions"][0]

    def start_spawner(self):
        spawner = subprocess.Popen(
            [ROOT / "bin/wk-spawner.sh"], env=self.env, start_new_session=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        def stop_spawner():
            if spawner.poll() is None:
                os.killpg(spawner.pid, signal.SIGTERM)
            spawner.wait(timeout=5)

        self.addCleanup(stop_spawner)

    def test_new_dismisses_trust_prompt(self):
        self.viewport.write_text("Do you trust the contents of this project?\n> Yes, I trust this folder\n  No, exit\n")
        result = self.wk('new', 'trust', '--exact-name', '--agent', 'agy', '--plain', self.project)
        self.assertIn('auto-dismissed: agy folder trust dialog', result.stderr)
        self.assertEqual([json.loads(line) for line in (self.home / 'keys.jsonl').read_text().splitlines()], ['\r'])

    def test_launch_verification_and_commit_failures_leave_screen_unverified(self):
        for failure in ('verify', 'commit'):
            with self.subTest(failure=failure):
                name = 'failed-' + failure
                with (self.conf / 'sc.conf').open('a') as f:
                    if failure == 'verify':
                        f.write('\nwk_wait_for_launch() { WK_LAUNCH_VERIFY_REASON=forced; return 1; }\n')
                    else:
                        f.write('\nwk_wait_for_launch() { return 0; }\n'
                                'wk_admission() { if [ "$1" = commit ]; then return 1; fi; python3 "$WK_SCRIPT_DIR/sc-admission.py" "$@"; }\n')
                result = self.wk('new', name, '--exact-name', '--agent', 'agy', self.project, check=False)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue((self.home / 'screen-id').exists())
                tree = json.loads((self.ledger.parent / 'tree.json').read_text())
                self.assertTrue(tree[name]['unverified'])
                (self.home / 'screen-id').unlink()

    def test_sid_failure_does_not_kill_an_unidentified_screen(self):
        self.env['FAKE_OTHER_SCREEN'] = '42422.wk-collision'
        with (self.conf / 'sc.conf').open('a') as f:
            f.write('\nwk_sid_publish_atomic() { return 1; }\n'
                    'wk_hard_kill() { printf "%s\\n" "$1" > "$HOME/killed"; }\n')
        result = self.wk('new', 'collision', '--exact-name', '--agent', 'agy', self.project, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.home / 'killed').exists())
        self.assertFalse((self.home / 'other-killed').exists())
        self.assertTrue((self.home / 'screen-id').exists())
        self.assertIn('could not identify', result.stderr)
        tree = json.loads((self.ledger.parent / 'tree.json').read_text())
        self.assertTrue(tree['collision']['unverified'])

    def test_spawner_propagates_context_and_cleans_it(self):
        self.start_spawner()
        self.env.update(WK_SESSION_NAME="parent", WK_AGENT="claude", WK_DEPTH="1",
                        WK_ROOT="root", CLAUDE_CODE_SESSION_ID=SID)
        self.command("wk-req", "nested", "--agent", "agy", self.project)
        child = self.launch()["env"]
        self.assertEqual(child, {"WK_SESSION_NAME": "nested-1", "WK_AGENT": "agy",
                                 "WK_DEPTH": "2", "WK_ROOT": "root", "CLAUDE_CODE_SESSION_ID": None})
        tree = json.loads((self.ledger.parent / "tree.json").read_text())
        self.assertEqual(tree["nested-1"]["parent"], "parent")
        self.assertFalse(list((self.ledger.parent / "requests").glob("*.ctx")))

    def test_explicit_agent_launch_flags_and_cwd(self):
        self.init_auto_repo()
        self.wk("new", "smoke", "--agent", "agy", "--auto", "--effort", "xhigh",
                "--model", "gemini-4-neon-high", self.project)
        launch = self.launch()
        self.assertNotEqual(launch["cwd"], str(self.project))
        self.assertEqual(launch["argv"][2:], [
            "--remote-control", "--dangerously-skip-permissions", "--model", "gemini-4-neon-high",
            "--effort", "xhigh",
        ])
        sid, cwd, agent, launch_id, _ = self.record("smoke-1")
        self.assertEqual((sid, cwd, agent), (f"pending-{launch_id}", launch["cwd"], "agy"))
        row = self.status("smoke-1")
        self.assertEqual((row["agent"], row["state"], row["session_id"]), ("agy", "idle", None))

    def test_auto_req_verifies_the_created_worktree(self):
        self.init_auto_repo()
        self.start_spawner()
        result = self.command('wk-req', 'auto', '--agent', 'agy', '--auto', self.project)
        launched = self.launch()['cwd']
        self.assertNotEqual(launched, str(self.project))
        self.assertIn(launched, result.stdout)
        self.assertEqual(self.record('auto-1')[1], launched)

    def test_auto_rejects_extra_directories(self):
        result = self.wk('new', 'auto', '--agent', 'agy', '--auto', '--add-dir', self.project,
                         self.project, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('--add-dir', result.stderr)
        self.assertFalse((self.home/'launch.json').exists())

    def test_auto_admission_rejection_creates_no_worktree(self):
        self.init_auto_repo()
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        (self.ledger.parent/'reservations.json').write_text(json.dumps({
            'old': {'name': 'other', 'agent': 'run-claude', 'parent': '', 'root': 'human',
                    'depth': 1, 'owner': os.getpid(), 'start': 'old'}}))
        self.env['SC_MAX_ACTIVE_GLOBAL'] = '1'
        result = self.wk('new', 'denied', '--agent', 'agy', '--auto', self.project, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(list(self.home.glob(self.project.name+'-wk-auto-*')))
        self.assertFalse((self.home/'launch.json').exists())

    def test_remote_url_and_plain(self):
        self.wk("new", "smoke", "--agent", "agy", "--plain", self.project)
        self.assertNotIn("--remote-control", self.launch()["argv"])
        url = "https://antigravity.google.com/r/instance-1?p=c%2Fconversation-1"
        self.viewport.write_text("Hostname: test\nOpen " + url + " on another device to continue this conversation.\n")
        self.assertEqual(self.wk("url", "smoke-1").stdout.strip(), url)
        # 実機(agy 1.5.17)の表示: "Open" とリンクが別の行に分かれ、会話前はリンクに ?p= が付かない
        real_url = "https://antigravity.google.com/r/00000000-0000-0000-0000-000000000000-v2"
        self.viewport.write_text(
            "  ⎿  Remote control on for this session.\n"
            "     Hostname: test-host\n"
            "     Open\n"
            "     " + real_url + "\n"
            "     on another device to take over.\n"
        )
        self.assertEqual(self.wk("url", "smoke-1").stdout.strip(), real_url)
        self.viewport.write_text("Hostname: test\n")
        result = self.wk("url", "smoke-1", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("URL未検出", result.stdout)

    def test_explicit_gemini_routes_new_and_req_to_the_gemini_adapter(self):
        self.init_auto_repo()
        for binary, base in [("wk", "alias"), ("wk-req", "configured")]:
            with self.subTest(binary=binary):
                prefix = ("new",) if binary == "wk" else ()
                self.command(binary, *prefix, base, "--agent", "gemini", "--auto")
                name = f"{base}-1"
                path = self.ledger.parent / "gemini" / f"{name}.json"
                record = json.loads(path.read_text())
                launch = json.loads((self.home / "gemini-launch.json").read_text())
                self.assertEqual(record["agent"], "gemini")
                self.assertNotEqual(launch["cwd"], str(self.project))
                self.assertEqual(launch["cwd"], record["cwd"])
                self.assertEqual(launch["argv"], [
                    "--skip-trust", "--session-id", record["session_id"], "--approval-mode", "yolo",
                ])
                self.assertEqual((self.home / f"gemini-screen-wkg-{name}").read_text(),
                                 f"42420.wkg-{name}")
        self.assertFalse((self.home / "launch.json").exists())
        self.assertEqual(list(self.ledger.glob("*.sid")), [])

    def test_explicit_agy_routes_req_to_spawner_and_coexists_with_gemini(self):
        self.projects.write_text(f"configured,alias|{self.project}|gemini\n")
        self.wk("new", "configured")
        self.start_spawner()
        self.command("wk-req", "alias", "--agent", "agy", "--add-dir", self.project)

        self.assertEqual(self.launch()["cwd"], str(self.project))
        self.assertEqual(self.launch()["argv"][-2:], ["--add-dir", str(self.project)])
        self.assertEqual(self.record("alias-1")[2], "agy")
        self.assertEqual((self.home / "screen-id").read_text(), "42420.wk-alias-1")
        rows = json.loads(self.wk("status", "--json", "configured-1", "alias-1").stdout)["sessions"]
        self.assertEqual({row["name"]: (row["agent"], row["state"]) for row in rows}, {
            "configured-1": ("gemini", "idle"),
            "alias-1": ("agy", "idle"),
        })

    def test_legacy_agy_pending_sid_is_promoted_to_agy(self):
        self.wk("new", "alias")
        self.observe_conversations(SID)
        pending = self.record("alias-1")
        log = Path(self.launch()["argv"][1])
        legacy_log = log.parent.with_name("gemini") / log.name
        legacy_log.parent.mkdir()
        log.rename(legacy_log)
        pending[2] = "gemini"
        (self.ledger / "alias-1.sid").write_text("\t".join(pending) + "\n")
        generation = self.ledger / "generations" / f"{pending[4]}.sid"
        generation.write_text("\t".join([*pending, "alias-1"]) + "\n")

        row = self.status("alias-1")
        self.assertEqual((row["agent"], row["session_id"]), ("agy", SID))
        self.assertIn(SID, self.wk("sessions", "alias-1").stdout)
        self.assertEqual(self.record("alias-1")[:3], [SID, str(self.project), "agy"])

    def test_send_promotes_only_the_id_from_this_launch(self):
        (self.db_dir / (OTHER + ".db")).touch()
        self.wk("new", "alias")
        self.wk("send", "alias-1", "確認してください", "--wait", "0")
        record = self.record("alias-1")
        self.assertEqual(record[:3], [SID, str(self.project), "agy"])
        generation = (self.ledger / "generations" / f"{record[4]}.sid").read_text().strip().split("\t")
        self.assertEqual(generation, record + ["alias-1"])
        self.assertEqual(self.status("alias-1")["session_id"], SID)
        keys = (self.home / "keys.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(key) for key in keys], ["確認してください", "\r"])

    def test_active_spinner_and_unknown_dialog_refuse_input(self):
        self.wk("new", "alias")
        for viewport, state, gate in [
            (BUSY, "busy", "defer"),
            ("Allow operation?\n> Yes\n  No\nEnter to confirm\n", "unknown", "refuse"),
            (IDLE.replace(">\n", "> unsent\n"), "input_pending", "refuse"),
        ]:
            with self.subTest(state=state):
                self.viewport.write_text(viewport)
                row = self.status("alias-1")
                self.assertEqual((row["state"], row["command_gate"]["decision"]), (state, gate))
                send = self.wk("cmd", "alias-1", "must not be sent", "--wait", "0", check=False)
                self.assertNotEqual(send.returncode, 0)
                self.assertIn("REFUSED", send.stderr)
                self.assertFalse((self.home / "keys.jsonl").exists())

    def test_live_busy_frames_from_agy_1_5_are_busy(self):
        self.wk("new", "alias")
        rule = "─" * 80
        footer = "esc to cancel                                        auto · Gemini 4 Neon · high"
        for spinner in ["⣟  Loading...", "⣷  Generating..."]:
            with self.subTest(spinner=spinner):
                self.viewport.write_text(
                    f"> Write a paragraph\n{spinner}\n{rule}\n>\n{rule}\n{footer}\n"
                )
                self.assertEqual(self.status("alias-1")["state"], "busy")

    def test_mode_hint_in_empty_composer_is_idle(self):
        self.wk("new", "alias")
        for hint in [
            "Auto mode: edits & safe commands auto-approved (shift+tab to cycle)",
            "Plan mode: read-only exploration (shift+tab to cycle)",
        ]:
            with self.subTest(hint=hint):
                self.viewport.write_text(IDLE.replace(">\n", f"> {hint}\n"))
                row = self.status("alias-1")
                self.assertEqual(row["state"], "idle")
        self.viewport.write_text(IDLE.replace(">\n", "> fix the mode: bug\n"))
        self.assertEqual(self.status("alias-1")["state"], "input_pending")

    def test_unknown_state_after_submit_is_unconfirmed_without_resending(self):
        self.wk("new", "alias")
        self.env["FAKE_POST_SUBMIT_VIEWPORT"] = "Allow operation?\n> Yes\n  No\n"
        send = self.wk("send", "alias-1", "submit once", "--wait", "0", check=False)
        self.assertNotEqual(send.returncode, 0, send.stdout + send.stderr)
        self.assertIn("UNCONFIRMED", send.stderr)
        self.assertNotIn("sent ->", send.stdout)
        keys = (self.home / "keys.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(key) for key in keys], ["submit once", "\r"])

    def test_kill_sends_quit_and_returns_dead_status(self):
        self.wk("new", "alias")
        self.assertIn("soft-killed", self.wk("kill", "alias-1").stdout)
        self.assertEqual((self.home / "keys.jsonl").read_text().splitlines(),
                         [json.dumps("/quit"), json.dumps("\r")])
        row = self.status("alias-1")
        self.assertEqual((row["agent"], row["state"]), ("agy", "dead"))

    def test_exact_resume_and_duplicate_refusal(self):
        (self.db_dir / (SID + ".db")).touch()
        self.wk("new", "alias", "--resume", SID)
        self.assertEqual(self.launch()["argv"][-2:], ["--conversation", SID])
        self.assertEqual(self.record("alias-1")[0], SID)
        refusal = self.wk("new", "configured", "--resume", SID, "--replace-sid", check=False)
        self.assertNotEqual(refusal.returncode, 0)
        self.assertIn("already bound", refusal.stderr)

    def test_resume_refuses_another_names_verified_pending_conversation_before_launch(self):
        self.wk("new", "alias")
        self.observe_conversations(SID)
        pending = self.record("alias-1")
        launch = self.launch()
        screen_id = (self.home / "screen-id").read_text()
        refusal = self.wk("new", "configured", "--resume", SID, "--replace-sid", check=False)
        self.assertNotEqual(refusal.returncode, 0, refusal.stdout + refusal.stderr)
        self.assertIn(f"{SID} is already bound to alias-1", refusal.stderr)
        self.assertEqual(self.launch(), launch)
        self.assertEqual((self.home / "screen-id").read_text(), screen_id)
        self.assertEqual(self.record("alias-1"), pending)
        self.assertFalse((self.ledger / "configured-1.sid").exists())

    def test_failed_pending_promotion_releases_both_locks(self):
        self.wk("new", "alias")
        self.observe_conversations(SID)
        pending = self.record("alias-1")
        (self.ledger / "configured-1.sid").write_text(
            "\t".join([SID, *pending[1:4]]) + "\n"
        )
        # wk's /bin/bash entry point uses nounset, including on macOS Bash 3.2.
        result = self.wk("sessions", "alias-1")
        self.assertIn("会話 ID 未確認", result.stdout)
        self.assertEqual(self.record("alias-1"), pending)
        self.assertEqual(list((self.ledger / ".locks").iterdir()), [])
        self.assertNotIn("unbound variable", result.stderr)

    def test_continue_records_the_confirmed_existing_id(self):
        (self.db_dir / (SID + ".db")).touch()
        self.wk("new", "alias", "--continue")
        self.assertEqual(self.launch()["argv"][-1], "--continue")
        self.assertEqual(self.record("alias-1")[0], SID)

    def test_spawner_preserves_argv_and_restart_uses_the_ledger(self):
        self.start_spawner()
        (self.db_dir / (SID + ".db")).touch()
        self.command("wk-req", "alias", "--suffix", "qa", "--resume", SID,
                     "--add-dir", self.project, "--model", "gemini-test")
        self.assertEqual(self.launch()["argv"][2:], [
            "--remote-control", "--model", "gemini-test", "--add-dir", str(self.project), "--conversation", SID,
        ])
        record = self.record("alias-1_qa")
        # The current config no longer selects agy. Resume must use the
        # saved agent and launch cwd, along with the recorded model.
        self.projects.write_text(f"alias|{self.project}|claude|{self.home}/other\n")
        self.wk("suspend", "alias-1_qa")
        resumed = self.wk("resume", "alias-1_qa")
        self.assertIn("agy ignores projects.conf config_dir; using the recorded account", resumed.stderr)
        self.assertEqual(self.launch()["argv"][-4:], ["--model", "gemini-test", "--conversation", SID])
        self.assertEqual(self.record("alias-1_qa")[4], record[4])
        self.assertNotEqual(self.record("alias-1_qa")[3], record[3])
        self.assertFalse((self.ledger / "alias-1_qa.suspended").exists())

    def test_agy_rejects_explicit_config_but_ignores_registration(self):
        result = self.wk("new", "alias", "--config-dir", str(self.home / "other"), check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.home / "launch.json").exists())
        self.projects.write_text(f"alias|{self.project}|agy|{self.home}/other\n")
        result = self.wk("new", "alias")
        self.assertIn("agy ignores projects.conf config_dir; using the default account", result.stderr)
        self.assertEqual(self.record("alias-1")[2], "agy")

    def test_restart_warns_and_uses_recorded_claude_account(self):
        self.ledger.mkdir(parents=True)
        (self.ledger / "alias.sid").write_text(f"{SID}\t{self.project}\t-\tclaude-launch\n")
        project_key = re.sub(r"[^A-Za-z0-9]", "-", str(self.project))
        transcript = self.home / ".claude/projects" / project_key
        transcript.mkdir(parents=True)
        (transcript / f"{SID}.jsonl").write_text('{"type":"user"}\n')
        self.projects.write_text(f"alias|{self.project}|claude|{self.home}/other\n")
        request = self.agy.with_name("wk-req")
        request.unlink()
        request.write_text('#!/bin/bash\nprintf "%s\\n" "$@"\n')
        request.chmod(0o700)
        result = self.wk("restart", "alias")
        self.assertIn("using the recorded account", result.stderr)
        self.assertNotIn("--config-dir", result.stdout)

    def test_restart_preserves_recorded_alternate_account_when_registration_changes(self):
        self.ledger.mkdir(parents=True)
        account = self.home / "alternate"
        (self.ledger / "alias.sid").write_text(f"{SID}\t{self.project}\t{account}\tclaude-launch\n")
        project_key = re.sub(r"[^A-Za-z0-9]", "-", str(self.project))
        transcript = account / "projects" / project_key
        transcript.mkdir(parents=True)
        (transcript / f"{SID}.jsonl").write_text('{"type":"user"}\n')
        self.projects.write_text(f"alias|{self.project}|claude|{self.home}/changed|unrelated\n")
        request = self.agy.with_name("wk-req")
        request.unlink()
        request.write_text('#!/bin/bash\nprintf "%s\\n" "$@"\n')
        request.chmod(0o700)
        restart = self.wk("restart", "alias")
        self.assertIn("--config-dir\n" + str(account), restart.stdout)
        self.assertIn("using the recorded account", restart.stderr)

    def test_restart_launch_rechecks_registration_after_preflight(self):
        self.ledger.mkdir(parents=True)
        (self.ledger / "alias.sid").write_text(f"{SID}\t{self.project}\t-\tclaude-launch\n")
        self.projects.write_text(f"alias|{self.project}|claude|{self.home}/other\n")
        result = self.wk("new", "alias", "--exact-name", "--agent", "claude",
                         "--resume", SID, "--lifecycle-lock-held", str(self.project), check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("config_dir differs from the recorded account; using the recorded account", result.stderr)

    def test_restart_passes_claude_agent_despite_agy_project_default(self):
        self.ledger.mkdir(parents=True)
        (self.ledger / "alias.sid").write_text(f"{SID}\t{self.project}\t-\tclaude-launch\n")
        project_key = re.sub(r"[^A-Za-z0-9]", "-", str(self.project))
        transcript_dir = self.home / ".claude/projects" / project_key
        transcript_dir.mkdir(parents=True)
        (transcript_dir / f"{SID}.jsonl").write_text('{"type":"user"}\n')
        (self.home / "screen-id").write_text("42420.wk-alias")
        request = self.agy.with_name("wk-req")
        request.unlink()
        request.write_text('#!/bin/bash\nprintf "%s\\n" "$@"\n')
        request.chmod(0o700)

        restart = self.wk("restart", "alias")
        self.assertEqual(restart.stdout.splitlines()[1:], [
            "alias", "--exact-name", "--resume", SID, "--agent", "claude", str(self.project),
        ])

    def test_ambiguous_launch_log_does_not_bind_a_conversation(self):
        self.wk("new", "alias")
        self.observe_conversations(SID, OTHER)
        self.assertIsNone(self.status("alias-1")["session_id"])
        attempt = self.wk("restart", "alias-1", check=False)
        self.assertNotEqual(attempt.returncode, 0)
        self.assertTrue(self.record("alias-1")[0].startswith("pending-"))
        self.assertTrue((self.home / "screen-id").exists())


if __name__ == "__main__":
    unittest.main()

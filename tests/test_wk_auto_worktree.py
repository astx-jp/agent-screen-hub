import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import shutil
import signal
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]


class AutoWorktree(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR'))
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.repo = self.base / 'repo'
        self.repo.mkdir()
        self.git('init', '-q')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'user.name', 'Test')
        (self.repo / 'tracked').write_text('committed')
        self.git('add', 'tracked')
        self.git('commit', '-qm', 'initial')
        (self.repo / 'tracked').write_text('unsaved')
        (self.repo / 'untracked').write_text('unsaved')
        self.home = self.base / 'home'
        self.home.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), WK_SPAWN_BASE=str(self.base/'state'),
                        SC_MAX_ACTIVE='0', SC_MAX_ACTIVE_GLOBAL='0')
        # The caller's configuration could send real notifications for these runs.
        for key in ('SC_CONF_FILE', 'WK_CONF_DIR', 'WK_NOTIFY_EVENTS'):
            self.env.pop(key, None)
        self.cli = self.base/'fake'
        self.cli.write_text('#!/bin/sh\npwd > "$RECORD"\neval "${FAKE_WORK-touch made}"\ncat "$FAKE_OUTPUT"\n')
        self.cli.chmod(0o700)
        self.env['RECORD'] = str(self.base/'cwd')
        for agent in ('CLAUDE', 'CODEX', 'GEMINI', 'AGY'):
            self.env['WK_'+agent+'_BIN'] = str(self.cli)

    def git(self, *args):
        subprocess.run(['git', '-C', str(self.repo), *args], check=True, capture_output=True)

    def run_auto(self, agent, directory):
        return subprocess.run([str(ROOT/'bin/sc'), 'run', agent, '--auto', '--dir', str(directory), '-'],
                              input='hello', text=True, capture_output=True, env=self.env, timeout=20)

    def test_run_all_agents_use_separate_committed_copies(self):
        gemini = self.base/'gemini.json'
        gemini.write_text('{"response":"ok"}')
        for agent, fixture in [('claude', 'claude-success.json'), ('codex', 'codex-success.jsonl'),
                               ('agy', 'agy-success.json'), ('gemini', None)]:
            with self.subTest(agent=agent):
                self.env['FAKE_OUTPUT'] = str(ROOT/'tests/fixtures/run'/fixture) if fixture else str(gemini)
                result = self.run_auto(agent, self.repo)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                cwd = Path((self.base/'cwd').read_text().strip())
                self.assertNotEqual(cwd, self.repo)
                self.assertEqual((cwd/'tracked').read_text(), 'committed')
                self.assertFalse((cwd/'untracked').exists())
                self.assertEqual(json.loads(result.stdout)['worktree'], str(cwd))
        self.assertEqual((self.repo/'tracked').read_text(), 'unsaved')
        self.assertEqual((self.repo/'untracked').read_text(), 'unsaved')

    def test_run_removes_only_unchanged_worktree(self):
        (self.repo/'.gitignore').write_text('ignored\n')
        self.git('add', '.gitignore')
        self.git('commit', '-qm', 'ignore')
        # The user's display settings must not hide work.
        self.git('config', 'status.showUntrackedFiles', 'no')
        commit = 'echo new > tracked; git commit -qam new'
        for work, kept in (('', False), ('exit 1', False), ('echo new > tracked', True), ('touch made', True),
                           ('touch ignored', True), (commit, True),
                           (commit + '; git checkout -q --detach HEAD~1', True)):
            with self.subTest(work=work):
                self.env.update(FAKE_WORK=work, FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'))
                result = self.run_auto('claude', self.repo)
                self.assertEqual(json.loads(result.stdout)['status'], 'error' if work == 'exit 1' else 'ok', result.stdout)
                cwd = (self.base/'cwd').read_text().strip()
                self.assertEqual(Path(cwd).exists(), kept)
                self.assertEqual(json.loads(result.stdout)['worktree'], cwd if kept else None)
                listing = subprocess.check_output(['git', '-C', str(self.repo), 'worktree', 'list', '--porcelain'], text=True)
                self.assertEqual(cwd in listing, kept)
        self.assertEqual((self.repo/'untracked').read_text(), 'unsaved')

    def test_run_keeps_worktree_needed_by_a_detached_child(self):
        # Nothing runs the queue here, so the child stays pending.
        self.env.update(FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'),
                        FAKE_WORK=f'echo hi | "{ROOT}/bin/sc" run claude --detach - > "{self.base}/child"')
        for directory in ('.', 'sub'):
            with self.subTest(directory=directory):
                if directory == 'sub':
                    (self.repo/'sub').mkdir()
                    (self.repo/'sub/file').write_text('committed')
                    self.git('add', 'sub')
                    self.git('commit', '-qm', 'sub')
                result = self.run_auto('claude', self.repo/directory)
                self.assertEqual(json.loads(result.stdout)['status'], 'ok', result.stdout)
                child = json.loads((self.base/'child').read_text())
                self.assertEqual(child['status'], 'queued')
                folder = self.base/'state/runs'/child['id']
                cwd = json.loads((folder/'request.json').read_text())['dir']
                self.assertTrue(Path(cwd).is_dir())
                self.assertEqual(json.loads(result.stdout)['worktree'], cwd)
                # Its work may be there once it is done, too.
                (folder/'result.json').write_text('{}')
                kept = self.helper('--remove', self.repo/directory, cwd)
                self.assertIn(f'run {child["id"]} uses it', kept.stderr)
                self.assertTrue(Path(cwd).is_dir())

    def test_remove_keeps_worktree_needed_by_a_job_or_session(self):
        helper = ROOT/'bin/wk_auto_worktree.py'
        def call(*args):
            return subprocess.run(['python3', str(helper), *map(str, args)], text=True, capture_output=True, env=self.env)
        state = self.base/'state'
        shared = self.home/'.local/share/wk-spawn'
        encoded = lambda path: base64.b64encode(f'--agent\0codex\0{path}\0'.encode()).decode()
        cases = {
            'queued sc new': (state/'requests/req-1.req', lambda p: f'child\t@argv-v1 {encoded(p)}\n'),
            'queued sc new, old format': (state/'requests/req-1.req', lambda p: f'child\t{p}\n'),
            'claimed sc new': (state/'requests/req-1.claimed', lambda p: f'child\t@argv-v1 {encoded(p)}\n'),
            'starting session': (shared/'sid/child.launching', lambda p: f'{p}\n'),
            'run': (state/'runs/run-1/request.json', lambda p: json.dumps(dict(dir=str(p)))),
            'unreadable run': (state/'runs/run-1/request.json', lambda p: '{'),
            'claude session': (shared/'sid/child.sid', lambda p: f'id\t{p}\t-\tlaunch\n'),
            'codex session': (shared/'codex/child.json', lambda p: json.dumps(dict(name='child', cwd=str(p)))),
            'gemini session': (shared/'gemini/child.json', lambda p: json.dumps(dict(name='child', cwd=str(p)))),
        }
        for label, (record, content) in cases.items():
            with self.subTest(label):
                target = Path(call(self.repo).stdout.strip())
                record.parent.mkdir(parents=True, exist_ok=True)
                record.write_text(content(target))
                kept = call('--remove', self.repo, target)
                self.assertEqual(kept.returncode, 1, kept.stderr)
                self.assertIn('worktree kept because', kept.stderr)
                self.assertTrue(target.is_dir())
                # A record of the original repository does not keep the worktree.
                record.write_text(content(self.repo) if label != 'unreadable run' else json.dumps(dict(dir=str(self.repo))))
                gone = call('--remove', self.repo, target)
                self.assertEqual(gone.returncode, 0, gone.stderr)
                self.assertFalse(target.exists())
                record.unlink(missing_ok=True)
                if record.name == 'request.json':
                    record.parent.rmdir()  # without a request it would be a run being created

    def test_remove_keeps_work_of_a_job_that_ends_during_the_checks(self):
        # The whole job runs after the changes were checked, right before the records are read.
        code = """if 1:
            import importlib.util, pathlib, subprocess, sys
            spec = importlib.util.spec_from_file_location('helper', sys.argv[1])
            helper = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(helper)
            source, target, result, work = sys.argv[2:]
            recorded_paths = helper.recorded_paths
            def ends_first():
                if not pathlib.Path(result).exists():
                    subprocess.run(['/bin/sh', '-ec', work], cwd=target, check=True, stdout=subprocess.DEVNULL)
                    pathlib.Path(result).write_text('{}')
                return recorded_paths()
            helper.recorded_paths = ends_first
            helper.remove(source, target)
        """
        with open(self.repo/'.git/info/exclude', 'a') as exclude:
            exclude.write('ignored\n')
        for work in ('echo work > tracked; git commit -qam work', 'echo work > ignored'):
            with self.subTest(work):
                target = self.create(self.repo)
                run = self.base/'state/runs/run-1'
                run.mkdir(parents=True, exist_ok=True)
                (run/'request.json').write_text(json.dumps(dict(dir=str(target))))
                (run/'result.json').unlink(missing_ok=True)
                kept = subprocess.run(['python3', '-c', code, str(ROOT/'bin/wk_auto_worktree.py'), str(self.repo),
                                       str(target), str(run/'result.json'), work],
                                      text=True, capture_output=True, env=self.env)
                self.assertIn('worktree kept because run run-1 uses it', kept.stderr)
                self.assertTrue(target.is_dir())

    def test_remove_keeps_worktree_when_records_cannot_be_read(self):
        shared = self.home/'.local/share/wk-spawn'
        state = self.base/'state'
        away = self.base/'away'
        away.mkdir()
        encoded = lambda p: base64.b64encode(f'{p}\0'.encode()).decode()
        records = {
            shared/'sid': ('child.sid', lambda p: f'id\t{p}\t-\tlaunch\n'),
            shared/'codex': ('child.json', lambda p: json.dumps(dict(cwd=str(p)))),
            shared/'gemini': ('child.json', lambda p: json.dumps(dict(cwd=str(p)))),
            state/'requests': ('r.req', lambda p: f'child\t@argv-v1 {encoded(p)}\n'),
            state/'runs/run-1': ('request.json', lambda p: json.dumps(dict(dir=str(p)))),
            state/'runs': ('run-1/request.json', lambda p: json.dumps(dict(dir=str(p)))),
        }
        for folder, (name, content) in records.items():
            record = folder/name
            record.parent.mkdir(parents=True, exist_ok=True)
            for label in ('unlistable', 'unsearchable', 'dangling link', 'empty record'):
                with self.subTest(folder=folder.name, label=label):
                    target = self.create(self.repo)
                    record.write_text('' if label == 'empty record' else content(target))
                    if label == 'empty record' and name == 'r.req':
                        record.unlink()
                        continue
                    if label == 'dangling link':
                        folder.rename(away/'moved')
                        folder.symlink_to(away/'missing')
                    elif label != 'empty record':
                        folder.chmod(0o300 if label == 'unlistable' else 0o600)
                    try:
                        kept = self.helper('--remove', self.repo, target)
                    finally:
                        if label == 'dangling link':
                            folder.unlink()
                            (away/'moved').rename(folder)
                        folder.chmod(0o700)
                    self.assertEqual(kept.returncode, 1, kept.stderr)
                    self.assertIn('worktree kept because', kept.stderr)
                    self.assertTrue(target.is_dir())
                    record.unlink()
                    if name.endswith('request.json'):
                        self.assertEqual(self.helper('--remove', self.repo, target).returncode, 1)  # being created
                        record.parent.rmdir()
                    # A stray file is not a job.
                    (record.parent.parent/'.DS_Store').write_text('x')
                    self.assertEqual(self.helper('--remove', self.repo, target).returncode, 0)
                    record.parent.mkdir(exist_ok=True)

    def test_run_keeps_edits_hidden_by_index_flags(self):
        (self.repo/'sub').mkdir()
        (self.repo/'sub/file').write_text('committed')
        self.git('add', 'sub')
        self.git('commit', '-qm', 'sub')
        self.env['FAKE_OUTPUT'] = str(ROOT/'tests/fixtures/run/claude-success.json')
        # The flagged file is outside --dir in the second case.
        for directory, path in ((self.repo, 'tracked'), (self.repo/'sub', '../tracked')):
            for flags in ('', '--skip-worktree', '--assume-unchanged', '--skip-worktree --assume-unchanged'):
                with self.subTest(directory=directory.name, flags=flags):
                    self.env['FAKE_WORK'] = '; '.join([f'git update-index {flag} {path}' for flag in flags.split()]
                                                      + ([f'echo new > {path}'] if flags else []))
                    result = self.run_auto('claude', directory)
                    self.assertEqual(json.loads(result.stdout)['status'], 'ok', result.stdout)
                    cwd = Path((self.base/'cwd').read_text().strip())
                    self.assertEqual(cwd.exists(), bool(flags))
                    self.assertEqual(json.loads(result.stdout)['worktree'], str(cwd) if flags else None)
                    if flags: self.assertEqual((cwd/path).read_text(), 'new\n')

    def test_non_repository_refused_before_launch(self):
        self.env['FAKE_OUTPUT'] = str(ROOT/'tests/fixtures/run/claude-success.json')
        result = self.run_auto('claude', self.base)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Git repository', result.stdout + result.stderr)
        self.assertFalse((self.base/'cwd').exists())

    def test_rejected_checkout_does_not_leave_registration(self):
        missing = self.repo/'uncommitted-dir'
        missing.mkdir()
        helper = ROOT/'bin/wk_auto_worktree.py'
        before = subprocess.check_output(['git', '-C', str(self.repo), 'worktree', 'list', '--porcelain'])
        result = subprocess.run(['python3', str(helper), str(missing)], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        after = subprocess.check_output(['git', '-C', str(self.repo), 'worktree', 'list', '--porcelain'])
        self.assertEqual(before, after)

    def test_auto_clears_inherited_git_context(self):
        self.cli.write_text('#!/bin/sh\ngit rev-parse --show-toplevel > "$RECORD"\ntouch made\ncat "$FAKE_OUTPUT"\n')
        self.env.update(GIT_DIR=str(self.repo/'.git'), GIT_WORK_TREE=str(self.repo),
                        GIT_INDEX_FILE=str(self.repo/'.git/index'),
                        FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'))
        result = self.run_auto('claude', self.repo)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.base/'cwd').read_text().strip(), json.loads(result.stdout)['worktree'])

    def test_checkout_timeout_and_interrupt_prevent_agent_launch(self):
        self.env.update(HOOK_READY=str(self.base/'ready'), FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'))
        for interrupt, stubborn in ((False, False), (True, False), (True, True)):
            with self.subTest(interrupt=interrupt, stubborn=stubborn):
                self.hook(('trap "" TERM\n' if stubborn else '')
                          + 'echo $$ > "$HOOK_READY.new"\nmv "$HOOK_READY.new" "$HOOK_READY"\n'
                          + 'for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do sleep 1; done\n')
                (self.base/'ready').unlink(missing_ok=True)
                (self.base/'cwd').unlink(missing_ok=True)
                cmd = [str(ROOT/'bin/sc'), 'run', 'claude', '--auto', '--dir', str(self.repo), '--timeout', '20' if interrupt else '1.5', '-']
                p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
                p.stdin.write('hello'); p.stdin.close()
                if interrupt:
                    for _ in range(100):
                        if (self.base/'ready').exists(): break
                        time.sleep(.05)
                    self.assertTrue((self.base/'ready').exists())
                    p.send_signal(signal.SIGTERM)
                p.wait(timeout=10)
                out = p.stdout.read(); p.stdout.close(); p.stderr.close()
                self.assertEqual(json.loads(out)['status'], 'interrupted' if interrupt else 'timeout', out)
                self.assertFalse((self.base/'cwd').exists())
                self.assertEqual(self.worktrees(), 0)
                self.assertEqual(list(self.base.glob('repo-wk-auto-*')), [])
                pid = (self.base/'ready').read_text().strip()
                state = subprocess.run(['ps', '-o', 'stat=', '-p', pid], capture_output=True, text=True).stdout.strip()
                self.assertTrue(not state or state.startswith('Z'), state)

    def test_run_removes_the_worktree_when_the_agent_cannot_start(self):
        self.env['WK_CLAUDE_BIN'] = str(self.base/'missing')
        result = json.loads(self.run_auto('claude', self.repo).stdout)
        self.assertEqual(result['status'], 'error')
        self.assertIn('missing', result['result'])
        self.assertIsNone(result['worktree'])
        self.assertEqual(self.worktrees(), 0)
        # Files made by a checkout hook cannot be told apart from work, so they stay and are reported.
        self.hook('touch made-by-hook\n')
        result = json.loads(self.run_auto('claude', self.repo).stdout)
        self.assertTrue((Path(result['worktree'])/'made-by-hook').exists())

    def test_run_help_explains_auto(self):
        result = subprocess.run([str(ROOT/'bin/sc'), 'run', '--help'], text=True, capture_output=True, env=self.env)
        text = ' '.join(result.stdout.split())
        self.assertIn('new worktree created beside the Git repository', text)
        self.assertIn('cannot be combined with --resume', text)

    def test_verify_rejects_original_and_unrelated_worktree(self):
        helper = ROOT/'bin/wk_auto_worktree.py'
        created = subprocess.run(['python3', str(helper), str(self.repo)], check=True,
                                 text=True, capture_output=True).stdout.strip()
        valid = subprocess.run(['python3', str(helper), '--verify', str(self.repo), created],
                               capture_output=True)
        invalid = subprocess.run(['python3', str(helper), '--verify', str(self.repo), str(self.repo)],
                                 capture_output=True)
        self.assertEqual(valid.returncode, 0)
        self.assertNotEqual(invalid.returncode, 0)

    def test_unborn_repository_refused_before_launch(self):
        empty = self.base/'empty'
        empty.mkdir()
        subprocess.run(['git', '-C', str(empty), 'init', '-q'], check=True, capture_output=True)
        self.env['FAKE_OUTPUT'] = str(ROOT/'tests/fixtures/run/claude-success.json')
        result = self.run_auto('claude', empty)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('cannot create --auto worktree', result.stdout + result.stderr)
        self.assertFalse((self.base/'cwd').exists())

    def test_committed_directory_symlink_cannot_escape_worktree(self):
        outside = self.base/'outside'
        outside.mkdir()
        path = self.repo/'nested'
        path.symlink_to(outside, target_is_directory=True)
        self.git('add', 'nested')
        self.git('commit', '-qm', 'add link')
        path.unlink()
        path.mkdir()
        self.env['FAKE_OUTPUT'] = str(ROOT/'tests/fixtures/run/claude-success.json')
        result = self.run_auto('claude', path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('resolves outside', result.stdout + result.stderr)
        self.assertFalse((self.base/'cwd').exists())
        listing = subprocess.check_output(['git', '-C', str(self.repo), 'worktree', 'list', '--porcelain'], text=True)
        self.assertNotIn('-wk-auto-', listing)

    def test_subdirectory_is_preserved(self):
        nested = self.repo/'nested'
        nested.mkdir()
        (nested/'file').write_text('tracked')
        self.git('add', 'nested/file')
        self.git('commit', '-qm', 'add nested directory')
        helper = ROOT/'bin/wk_auto_worktree.py'
        result = subprocess.run(['python3', str(helper), str(nested)], check=True,
                                text=True, capture_output=True)
        created = Path(result.stdout.strip())
        self.assertEqual(created.name, 'nested')
        self.assertEqual((created/'file').read_text(), 'tracked')
        subprocess.run(['python3', str(helper), '--verify', str(nested), str(created)],
                       check=True, capture_output=True)

    def helper(self, *args, **kwargs):
        # The isolated HOME keeps a personal core.hooksPath from replacing the test hooks.
        kwargs.setdefault('env', self.env)
        return subprocess.run(['python3', str(ROOT/'bin/wk_auto_worktree.py'), *map(str, args)],
                              capture_output=True, text=True, timeout=30, **kwargs)

    def create(self, directory):
        result = self.helper(directory)
        self.assertEqual(result.returncode, 0, result.stderr)
        return Path(result.stdout.strip())

    def worktrees(self, repo=None):
        listing = subprocess.check_output(['git', '-C', str(repo or self.repo), 'worktree', 'list', '--porcelain'], text=True)
        return listing.count('-wk-auto-')

    def make_repo(self, path):
        path.mkdir()
        for args in (('init', '-q'), ('config', 'user.name', 'Test'),
                     ('config', 'user.email', 'test@example.invalid')):
            subprocess.run(['git', '-C', str(path), *args], check=True, capture_output=True)
        (path/'nested').mkdir()
        (path/'nested/file').write_text('tracked')
        subprocess.run(['git', '-C', str(path), 'add', '.'], check=True, capture_output=True)
        subprocess.run(['git', '-C', str(path), 'commit', '-qm', 'initial'], check=True, capture_output=True)
        return path

    def hook(self, text):
        hook = self.repo/'.git/hooks/post-checkout'
        hook.write_text('#!/bin/sh\n' + text)
        hook.chmod(0o700)

    def test_failed_hook_leaves_no_worktree(self):
        self.hook('touch made-by-hook\nexit 1\n')
        self.assertNotEqual(self.helper(self.repo).returncode, 0)
        self.assertEqual(self.worktrees(), 0)
        self.assertEqual(list(self.base.glob('repo-wk-auto-*')), [])

    def test_checkout_limit_stops_the_hook_and_cleans_up(self):
        self.hook('trap "" TERM\necho $$ > "$HOOK_PID"\nwhile :; do sleep 1; done\n')
        pid_file = self.base/'hook-pid'
        env = dict(self.env, HOOK_PID=str(pid_file), WK_AUTO_CHECKOUT_TIMEOUT_SEC='2')
        result = self.helper('--limited', self.repo, env=env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('did not finish within 2s', result.stderr)
        self.assertEqual(self.worktrees(), 0)
        self.assertEqual(list(self.base.glob('repo-wk-auto-*')), [])
        state = subprocess.run(['ps', '-o', 'stat=', '-p', pid_file.read_text().strip()], capture_output=True, text=True).stdout.strip()
        self.assertTrue(not state or state.startswith('Z'), state)

    def test_signal_during_codex_and_gemini_checkout_stops_the_hook(self):
        self.hook('echo $$ > "$HOOK_PID.new"\nmv "$HOOK_PID.new" "$HOOK_PID"\nexec sleep 45\n')
        code = ('import importlib.util, signal, sys\n'
                'spec = importlib.util.spec_from_file_location("adapter", sys.argv[1])\n'
                'adapter = importlib.util.module_from_spec(spec)\n'
                'spec.loader.exec_module(adapter)\n'
                'adapter = getattr(adapter, "codex", adapter)\n'
                'signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)\n'
                'before = [signal.getsignal(s) for s in signals]\n'
                'try:\n'
                '    adapter.create_auto_worktree(sys.argv[2])\n'
                'except ValueError as exc:\n'
                '    print(exc, before == [signal.getsignal(s) for s in signals])\n')
        for adapter, sig, group in (('wk-codex.py', signal.SIGHUP, True), ('wk-codex.py', signal.SIGTERM, True),
                                    ('wk-codex.py', signal.SIGTERM, False), ('wk-gemini.py', signal.SIGHUP, True)):
            with self.subTest(adapter=adapter, sig=sig, group=group):
                pid_file = self.base/'hook-pid'
                pid_file.unlink(missing_ok=True)
                process = subprocess.Popen([sys.executable, '-c', code, str(ROOT/'bin'/adapter), str(self.repo)],
                                           env=dict(self.env, HOOK_PID=str(pid_file)), text=True, start_new_session=True,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                deadline = time.monotonic() + 15
                while not pid_file.exists() and time.monotonic() < deadline:
                    time.sleep(.05)
                hook = int(pid_file.read_text())
                (os.killpg if group else os.kill)(process.pid, sig)
                output, errors = process.communicate(timeout=15)
                state = subprocess.run(['ps', '-o', 'stat=', '-p', str(hook)], capture_output=True, text=True).stdout.strip()
                if state and not state.startswith('Z'):
                    os.kill(hook, signal.SIGKILL)
                    self.fail('hook survived')
                self.assertEqual(output, '--auto worktree creation was interrupted True\n', errors)
                self.assertEqual(self.worktrees(), 0)
                self.assertEqual(list(self.base.glob('repo-wk-auto-*')), [])

    def test_process_left_by_a_hook_does_not_block_creation(self):
        self.hook('sleep 8 &\n')
        started = time.monotonic()
        result = self.helper('--limited', self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(time.monotonic() - started, 6)

    def test_path_spelled_with_another_case(self):
        repo = self.make_repo(self.base/'CaseRepo')
        if not (self.base/'caserepo').exists():
            self.skipTest('case-sensitive volume')
        for path in (self.base/'caserepo', self.base/'caserepo/NESTED'):
            with self.subTest(path=path):
                created = self.create(path)
                self.assertTrue(created.is_dir())
                self.assertEqual(self.helper('--verify', path, created).returncode, 0)
        self.assertEqual(self.worktrees(repo), 2)

    def test_decomposed_and_composed_repository_names(self):
        composed = 'ガイド'
        decomposed = unicodedata.normalize('NFD', composed)
        self.make_repo(self.base/decomposed)
        if not (self.base/composed).exists():
            self.skipTest('normalization-sensitive volume')
        for name in (decomposed, composed):
            with self.subTest(name=ascii(name)):
                created = self.create(self.base/name)
                verified = self.helper('--verify', self.base/name, created)
                self.assertEqual(verified.returncode, 0, verified.stderr)
                removed = self.helper('--remove', self.base/name, created)
                self.assertEqual(removed.returncode, 0, removed.stderr)
                self.assertFalse(created.exists())

    def test_link_inside_the_worktree_passes_verification(self):
        (self.repo/'real').mkdir()
        (self.repo/'real/file').write_text('tracked')
        (self.repo/'nested').symlink_to('real')
        self.git('add', 'real', 'nested')
        self.git('commit', '-qm', 'add link')
        (self.repo/'nested').unlink()
        (self.repo/'nested').mkdir()
        created = self.create(self.repo/'nested')
        verified = self.helper('--verify', self.repo/'nested', created)
        self.assertEqual(verified.returncode, 0, verified.stderr)
        root = created.parent
        self.assertNotEqual(self.helper('--verify', self.repo/'nested', root).returncode, 0)

    def test_submodule_worktree_is_outside_the_superproject(self):
        library = self.make_repo(self.base/'library')
        outer = self.make_repo(self.base/'outer')
        subprocess.run(['git', '-C', str(outer), '-c', 'protocol.file.allow=always', 'submodule', 'add', '-q',
                        str(library), 'mod'], check=True, capture_output=True)
        subprocess.run(['git', '-C', str(outer), 'commit', '-qm', 'add module'], check=True, capture_output=True)
        created = self.create(outer/'mod')
        self.assertEqual(created.parent, outer.resolve().parent)
        status = subprocess.check_output(['git', '-C', str(outer), 'status', '--porcelain'], text=True)
        self.assertEqual(status, '')
        self.assertEqual(self.helper('--verify', outer/'mod', created).returncode, 0)
        self.assertEqual(self.helper('--dedicated', created).returncode, 0)
        removed = self.helper('--remove', outer/'mod', created)
        self.assertEqual(removed.returncode, 0, removed.stderr)

    def test_remove_keeps_files_in_an_uninitialized_submodule(self):
        library = self.make_repo(self.base/'library')
        outer = self.make_repo(self.base/'outer')
        subprocess.run(['git', '-C', str(outer), '-c', 'protocol.file.allow=always', 'submodule', 'add', '-q',
                        str(library), 'mod é'], check=True, capture_output=True)
        subprocess.run(['git', '-C', str(outer), 'add', '-A'], check=True, capture_output=True)
        subprocess.run(['git', '-C', str(outer), 'commit', '-qm', 'add module'], check=True, capture_output=True)
        # Git status shows neither files nor folders there.
        for name, change in (('file', lambda p: (p/'new').write_text('new')),
                             ('folder', lambda p: (p/'new').mkdir()),
                             ('repository', lambda p: subprocess.run(['git', 'init', '-q', str(p)], check=True))):
            for directory in (outer, outer/'nested'):
                with self.subTest(name=name, directory=directory.name):
                    created = self.create(directory)
                    module = (created if directory == outer else created.parent)/'mod é'
                    change(module)
                    result = self.helper('--remove', directory, created)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('kept', result.stderr)
                    self.assertTrue(module.is_dir())
        created = self.create(outer)
        result = self.helper('--remove', outer, created)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(created.exists())

    def test_remove_keeps_user_files_and_commits(self):
        def commit(path):
            subprocess.run(['git', '-C', str(path), '-c', 'user.name=T', '-c', 'user.email=t@example.invalid',
                            'commit', '--allow-empty', '-qm', 'new'], check=True, capture_output=True)
        (self.repo/'.git/info/exclude').write_text('ignored\n')
        def git(path, *args):
            subprocess.run(['git', '-C', str(path), *args], check=True, capture_output=True)
        def hidden(flag):
            def change(path):
                git(path, 'update-index', flag, 'tracked')
                (path/'tracked').write_text('edited')
            return change
        def abandoned(path):
            commit(path)
            git(path, 'checkout', '-q', '--detach', 'HEAD~1')
        for name, change in (('modified', lambda p: (p/'tracked').write_text('edited')),
                             ('skip-worktree', hidden('--skip-worktree')),
                             ('assume-unchanged', hidden('--assume-unchanged')),
                             ('abandoned commit', abandoned),
                             ('branch', lambda p: git(p, 'switch', '-qc', 'mine')),
                             ('untracked', lambda p: (p/'new').write_text('new')),
                             ('ignored', lambda p: (p/'ignored').write_text('new')),
                             ('commit', commit)):
            with self.subTest(name=name):
                created = self.create(self.repo)
                change(created)
                result = self.helper('--remove', self.repo, created)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('kept', result.stderr)
                self.assertTrue(created.is_dir())
        created = self.create(self.repo)
        commit(self.repo)  # the source moving on does not make an unused worktree look used
        self.assertEqual(self.helper('--remove', self.repo, created).returncode, 0)
        self.assertFalse(created.exists())

    def test_remove_without_a_reflog(self):
        def git(path, *args):
            subprocess.run(['git', '-C', str(path), '-c', 'user.name=T', '-c', 'user.email=t@example.invalid', *args],
                           check=True, capture_output=True)
        def abandon(path):
            git(path, 'commit', '--allow-empty', '-qm', 'new')
            git(path, 'checkout', '-q', '--detach', 'HEAD~1')
        def erase(path):
            git(path, 'reflog', 'expire', '--expire=now', '--expire-unreachable=now', '--all')
        def erase_then_return(path):
            git(path, 'commit', '--allow-empty', '-qm', 'new')
            erase(path)
            git(path, 'checkout', '-q', '--detach', 'HEAD~1')
        def erase_after(path):
            abandon(path)
            erase(path)
        self.git('config', 'core.logAllRefUpdates', 'false')
        for change in (abandon, erase_after, erase_then_return):
            with self.subTest(change=change.__name__):
                created = self.create(self.repo)
                change(created)
                result = self.helper('--remove', self.repo, created)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('kept', result.stderr)
                self.assertTrue(created.is_dir())
        # An unused worktree is still removed with this setting.
        created = self.create(self.repo)
        result = self.helper('--remove', self.repo, created)
        self.assertEqual(result.returncode, 0, result.stderr)

    def fake_git(self, text):
        """Put a git first on PATH that runs text and then the real git."""
        folder = self.base/'fake-git'
        folder.mkdir(exist_ok=True)
        (folder/'git').write_text(f'#!/bin/sh\n{text}\nexec {shutil.which("git")} "$@"\n')
        (folder/'git').chmod(0o700)
        return dict(self.env, PATH=f'{folder}:{os.environ["PATH"]}', COUNT=str(self.base/'count'))

    def test_concurrent_worktree_changes_are_retried(self):
        # Git reads the commondir of every worktree and dies when one is half written or half removed.
        race = ('case " $* " in *" worktree %s "*) echo x >> "$COUNT"\n'
                'if [ "$(wc -l < "$COUNT")" -le %d ]; then\n'
                'echo "fatal: failed to read .git/worktrees/other/commondir: Undefined error: 0" >&2; exit 128; fi;; esac')
        env = self.fake_git(race % ('add', 2))
        result = self.helper(self.repo, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        created = Path(result.stdout.strip())
        (self.base/'count').unlink()
        env = self.fake_git(race % ('remove', 2))
        result = self.helper('--remove', self.repo, created, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.worktrees(), 0)
        # A lasting failure is still reported.
        (self.base/'count').unlink()
        result = self.helper(self.repo, env=self.fake_git(race % ('add', 99)))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('commondir', result.stderr)
        self.assertEqual(self.worktrees(), 0)

    def test_signal_while_git_is_starting_leaves_no_worktree(self):
        # Deliver the signal inside Popen, after git exists but before the helper knows its process.
        code = ('import os, runpy, signal, subprocess, sys\n'
                'class Popen(subprocess.Popen):\n'
                '    def _execute_child(self, *args):\n'
                '        super()._execute_child(*args)\n'
                '        if "add" in self.args: os.kill(os.getpid(), int(os.environ["SIG"]))\n'
                'subprocess.Popen = Popen\n'
                'sys.argv = sys.argv[1:]\n'
                'runpy.run_path(sys.argv[0], run_name="__main__")\n')
        env = self.fake_git('case " $* " in *" worktree add "*) sleep 1;; esac')
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(sig=sig):
                result = subprocess.run([sys.executable, '-c', code, str(ROOT/'bin/wk_auto_worktree.py'), '--limited',
                                         str(self.repo)], env=dict(env, SIG=str(int(sig))),
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('interrupted', result.stderr)
                time.sleep(1.5)  # a git left running would finish the checkout now
                self.assertEqual(self.worktrees(), 0)
                self.assertEqual(list(self.base.glob('repo-wk-auto-*')), [])

    def test_checkout_beside_running_threads(self):
        # As in wk-codex.py, whose connection has a thread that can receive the signal. Python code
        # must not run between fork and exec there, and the signal must wait for the cleanup.
        code = ('import runpy, signal, subprocess, sys, threading\n'
                'class Popen(subprocess.Popen):\n'
                '    def __init__(self, *args, **options):\n'
                '        assert not options.get("preexec_fn"), "preexec_fn"\n'
                '        super().__init__(*args, **options)\n'
                'subprocess.Popen = Popen\n'
                'threading.Thread(target=threading.Event().wait, daemon=True).start()\n'
                'sys.argv = sys.argv[1:]\n'
                'runpy.run_path(sys.argv[0], run_name="__main__")\n')
        def start(env, *args):
            return subprocess.Popen([sys.executable, '-c', code, str(ROOT/'bin/wk_auto_worktree.py'), *map(str, args)],
                                    env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                    start_new_session=True)
        # The checkout inherits no blocked signals.
        self.hook('python3 -c "import signal; print(len(signal.pthread_sigmask(signal.SIG_BLOCK, ())))" > "$MASK"\n')
        output, errors = start(dict(self.env, MASK=str(self.base/'mask')), '--limited', self.repo).communicate(timeout=30)
        self.assertTrue(Path(output.strip()).is_dir(), errors)
        self.assertEqual((self.base/'mask').read_text(), '0\n')
        self.assertEqual(self.helper('--remove', self.repo, output.strip()).returncode, 0)
        # Time limit, then a signal while the failed checkout is being removed.
        self.hook('exec sleep 45\n')
        _, errors = start(dict(self.env, WK_AUTO_CHECKOUT_TIMEOUT_SEC='1'), '--limited', self.repo).communicate(timeout=30)
        self.assertIn('did not finish within 1s', errors)
        self.assertEqual(self.worktrees(), 0)
        self.hook('exit 1\n')
        started = self.base/'started'
        env = self.fake_git('case " $* " in *" worktree remove "*) touch "$STARTED"; sleep 1;; esac')
        process = start(dict(env, STARTED=str(started)), '--limited', self.repo)
        deadline = time.monotonic() + 15
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        os.killpg(process.pid, signal.SIGTERM)
        _, errors = process.communicate(timeout=20)
        self.assertEqual(self.worktrees(), 0, errors)
        self.assertEqual(list(self.base.glob('repo-wk-auto-*')), [])

    def test_signals_during_removal_do_not_leave_the_worktree(self):
        started = self.base/'started'
        slow = 'case " $* " in *" worktree remove "*|*" worktree list "*) touch "$STARTED"; sleep 1;; esac'
        env = dict(self.fake_git(slow), STARTED=str(started))
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            for action in ('remove', 'discard'):
                with self.subTest(sig=sig, action=action):
                    started.unlink(missing_ok=True)
                    if action == 'remove':
                        self.hook('exit 0\n')
                        args = ('--remove', self.repo, self.create(self.repo))
                    else:
                        self.hook('exit 1\n')
                        args = ('--limited', self.repo)
                    process = subprocess.Popen([sys.executable, str(ROOT/'bin/wk_auto_worktree.py'), *map(str, args)],
                                               env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                               text=True, start_new_session=True)
                    deadline = time.monotonic() + 15
                    while not started.exists() and time.monotonic() < deadline:
                        time.sleep(.02)
                    os.killpg(process.pid, sig)
                    _, errors = process.communicate(timeout=20)
                    self.assertEqual(self.worktrees(), 0, errors)
                    self.assertEqual(list(self.base.glob('repo-wk-auto-*')), [])

    def test_shell_cleanup_survives_repeated_signals(self):
        self.hook('sleep 0.3\n')
        temp = self.base/'shell-tmp'
        temp.mkdir()
        script = ('set -u\n. "$BIN/wk-common.sh"; WK_SCRIPT_DIR="$BIN"\n'
                  "trap 'wk_auto_cleanup' EXIT\ntrap 'exit 1' HUP INT QUIT TERM\n"
                  'wk_auto_checkout "$1" || exit 1\nsleep 1\nexit 7\n')
        for step in range(8):
            with self.subTest(step=step):
                process = subprocess.Popen(['/bin/bash', '-c', script, 'x', str(self.repo)], start_new_session=True,
                                           env=dict(self.env, BIN=str(ROOT/'bin'), WK_TMP_DIR=str(temp)),
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                time.sleep(.1 + step * .15)
                for _ in range(6):
                    try:
                        os.killpg(process.pid, signal.SIGHUP)
                    except (ProcessLookupError, PermissionError):  # gone, or only a zombie
                        break
                    time.sleep(.05)
                _, errors = process.communicate(timeout=30)
                self.assertEqual(self.worktrees(), 0, errors)
                self.assertEqual([p for p in temp.rglob('*') if p.is_file()], [])

    def test_dedicated_accepts_only_registered_auto_worktrees(self):
        created = self.create(self.repo)
        self.assertEqual(self.helper('--dedicated', created).returncode, 0)
        manual = self.base/'manual'
        self.git('worktree', 'add', '--detach', str(manual))
        lookalike = self.make_repo(self.base/('repo-wk-auto-' + '0'*32))
        copied = self.base/'copy'
        copied.mkdir()
        copied = copied/created.name
        shutil.copytree(created, copied)
        for path in (self.repo, manual, lookalike, copied, self.base):
            with self.subTest(path=path):
                self.assertNotEqual(self.helper('--dedicated', path).returncode, 0)

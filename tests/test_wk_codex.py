import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
import warnings
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('wk_codex', ROOT / 'bin/wk-codex.py')
wk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wk)


class FakeRPC:
    calls = []
    thread = {}
    fail = None
    remote = {}
    held_sandbox = None  # set when another client keeps the thread loaded; Codex then ignores overrides

    def __init__(self, **kwargs): pass
    def __enter__(self): return self
    def __exit__(self, *args): pass

    def call(self, method, params):
        self.calls.append((method, params))
        if method == self.fail:
            raise ValueError('simulated RPC failure')
        if method in {'thread/start', 'thread/resume', 'thread/read', 'thread/fork'}:
            result = {'thread': self.thread.copy()}
            if 'sandbox' in params or method == 'thread/resume':
                mode = self.held_sandbox or params.get('sandbox', 'workspace-write')
                result['sandbox'] = {'type': {'read-only': 'readOnly', 'workspace-write': 'workspaceWrite',
                                              'danger-full-access': 'dangerFullAccess'}[mode]}
            return result
        if method == 'turn/start':
            return {'turn': {'id': 'turn-1'}}
        if method == 'remoteControl/status/read':
            return self.remote.copy()
        return {}


class CodexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.screen_bin = self.base / 'screen'
        self.screen_bin.write_text('#!/bin/sh\necho "No Sockets found"\nexit 1\n')
        self.screen_bin.chmod(0o755)
        self.cwd = self.base / 'project with spaces'
        self.cwd.mkdir()
        self.conf = self.base / 'projects.conf'
        self.conf.write_text(f'example,ex|{self.cwd}|codex\nclaude-example|{self.cwd}|claude\n')
        self.env = patch.dict(os.environ, {'WK_PROJECTS_CONF': str(self.conf), 'HOME': str(self.base), 'WK_SPAWN_BASE': str(self.base / '.local/share/wk-spawn'),
                                           'WK_SCREEN': str(self.screen_bin), 'WK_CLAUDE_TMP_ROOT': str(self.base / 'scratch'),
                                           'WK_SKIP_CODEX': '0', 'WK_CODEX_STATE_DIR': str(self.base / 'bindings')})
        self.env.start(); self.addCleanup(self.env.stop)
        for key in ('SC_CONF_FILE', 'WK_CONF_DIR'): os.environ.pop(key, None)
        self.codex_home = patch.dict(os.environ, {'CODEX_HOME': str(self.base / '.codex')})
        self.codex_home.start(); self.addCleanup(self.codex_home.stop)
        self.bp = patch.object(wk, 'BASE', self.base / 'bindings')
        self.bp.start(); self.addCleanup(self.bp.stop)
        self.rpc = patch.object(wk, 'RPC', FakeRPC)
        self.rpc.start(); self.addCleanup(self.rpc.stop)
        self.screen = patch.object(wk, 'screen_names', return_value=set())
        self.screen.start(); self.addCleanup(self.screen.stop)
        FakeRPC.calls = []
        FakeRPC.fail = None
        FakeRPC.held_sandbox = None
        FakeRPC.remote = {'status': 'connected', 'serverName': 'test-host', 'environmentId': 'env-test'}
        FakeRPC.thread = {'id': 'thread-exact', 'cwd': str(self.cwd), 'status': {'type': 'idle'}, 'turns': []}

    def run_main(self, *args):
        with redirect_stdout(io.StringIO()) as output:
            code = wk.main(list(args))
        return code, output.getvalue()

    def create(self):
        self.run_main('new', 'ex')
        return wk.records()['ex-1']

    def test_review_reload_restores_child_environment(self):
        self.create()
        FakeRPC.thread['status'] = {'type': 'notLoaded'}
        FakeRPC.calls = []
        self.run_main('cmd', 'ex-1', 'hello', '--wait', '0')
        config = next(p['config'] for m, p in FakeRPC.calls if m == 'thread/resume')
        for key, value in wk.records()['ex-1']['wk_child'].items():
            self.assertEqual(config['shell_environment_policy.set.' + key], value)
        self.assertEqual(config['shell_environment_policy.set.WK_SPAWN_REQUEST_ID'], '')

    def test_review_child_does_not_inherit_hook_variables(self):
        config = wk.scratch_params('child', str(self.cwd), 'danger-full-access')['config']
        for key in ('WK_STATE_FILE', 'WK_LAUNCH_ID'):
            self.assertTrue(config.get('shell_environment_policy.set.' + key) == '')

    def test_review_preserves_user_environment_exclusions(self):
        home_config = self.base / '.codex/config.toml'
        home_config.parent.mkdir()
        home_config.write_text('[shell_environment_policy]\nexclude = ["PRIVATE_*"]\n')
        project_config = self.cwd / '.codex/config.toml'
        project_config.parent.mkdir()
        project_config.write_text('[shell_environment_policy]\nexclude = []\n')
        config = wk.scratch_params('child', str(self.cwd), 'danger-full-access')['config']
        self.assertFalse('shell_environment_policy.exclude' in config)

    def test_auto_environment_excludes_git_context(self):
        home_config = self.base / '.codex/config.toml'
        home_config.parent.mkdir()
        home_config.write_text('[shell_environment_policy]\nexclude = ["PRIVATE_*"]\n')
        config = {}
        wk.protect_auto_env(config, str(self.cwd))
        for name in ('PRIVATE_*', 'GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE'):
            self.assertIn(name, config['shell_environment_policy.exclude'])

    def test_auto_rechecks_account_allowed_directory(self):
        for args in (('init', '-q'), ('config', 'user.name', 'Test'),
                     ('config', 'user.email', 'test@example.invalid'),
                     ('commit', '--allow-empty', '-qm', 'initial')):
            subprocess.run(['git', '-C', str(self.cwd), *args], check=True, capture_output=True)
        self.conf.write_text(f'ex|{self.cwd}|codex|{self.base}/account|{self.cwd.name}\n')
        with self.assertRaisesRegex(ValueError, 'allowed_dirs'):
            self.run_main('new', 'ex', '--auto')
        listing = subprocess.check_output(['git', '-C', str(self.cwd), 'worktree', 'list', '--porcelain'], text=True)
        self.assertNotIn('-wk-auto-', listing)
        self.assertFalse(any(method == 'thread/start' for method, _ in FakeRPC.calls))

    def test_review_confirmation_failure_remains_unverified(self):
        with patch.object(wk, 'read', side_effect=ValueError('cwd mismatch')):
            with self.assertRaisesRegex(ValueError, 'cwd mismatch'):
                self.run_main('new', 'ex')
        self.assertNotIn('ex-1', wk.records())
        tree = json.loads((self.base / '.local/share/wk-spawn/tree.json').read_text())
        self.assertTrue(tree['ex-1']['unverified'])

    def test_review_confirmation_mismatched_cwd_remains_unverified(self):
        FakeRPC.thread['cwd'] = str(self.base)
        with self.assertRaisesRegex(ValueError, 'cwd differs'):
            self.run_main('new', 'ex')
        self.assertNotIn('ex-1', wk.records())
        tree = json.loads((self.base / '.local/share/wk-spawn/tree.json').read_text())
        self.assertTrue(tree['ex-1']['unverified'])

    def test_review_restart_active_slot_at_limit(self):
        self.create()
        with patch.dict(os.environ, {'SC_MAX_ACTIVE': '1', 'SC_MAX_ACTIVE_GLOBAL': '1'}):
            self.assertEqual(self.run_main('restart', 'ex-1')[0], 0)
            self.run_main('kill', 'ex-1')
            native = self.base / 'bindings' / 'other.json'
            other = dict(wk.records()['ex-1'], name='other', thread_id='other-thread', stopped=False)
            native.write_text(json.dumps(other))
            with self.assertRaises(ValueError):
                self.run_main('restart', 'ex-1')

    def test_guard_child_environment_in_thread_start(self):
        with patch.dict(os.environ, {'WK_SESSION_NAME': 'parent', 'WK_AGENT': 'claude',
                                     'WK_DEPTH': '1', 'WK_ROOT': 'root'}):
            self.run_main('new', 'ex')
        config = next(p['config'] for m, p in FakeRPC.calls if m == 'thread/start')
        for key, value in {'WK_SESSION_NAME': 'ex-1', 'WK_AGENT': 'codex',
                           'WK_DEPTH': '2', 'WK_ROOT': 'root'}.items():
            self.assertEqual(config['shell_environment_policy.set.' + key], value)

    def test_guard_depth_limit_blocks_rpc(self):
        with patch.dict(os.environ, {'WK_SESSION_NAME': 'parent', 'WK_AGENT': 'claude',
                                     'WK_DEPTH': '3', 'WK_ROOT': 'root'}):
            with self.assertRaises(ValueError):
                self.run_main('new', 'ex')
        self.assertFalse(any(m == 'thread/start' for m, _ in FakeRPC.calls))

    def test_guard_rpc_failure_leaves_unverified_counted(self):
        FakeRPC.fail = 'thread/start'
        with patch.dict(os.environ, {'WK_MAX_ACTIVE': '1', 'WK_SESSION_NAME': 'parent', 'WK_AGENT': 'claude', 'WK_DEPTH': '1', 'WK_ROOT': 'root'}):
            with self.assertRaises(ValueError):
                self.run_main('new', 'ex')
            tree = json.loads((self.base / '.local/share/wk-spawn/tree.json').read_text())
            self.assertTrue(tree['ex-1']['unverified'])
            FakeRPC.fail = None
            with self.assertRaises(ValueError):
                self.run_main('new', 'ex')

    def test_auto_name_avoids_unverified_screen_record(self):
        tree = self.base / '.local/share/wk-spawn/tree.json'
        tree.parent.mkdir(parents=True)
        tree.write_text(json.dumps({'ex-1': {'parent': '', 'root': 'root', 'depth': 1, 'agent': 'agy', 'unverified': True}}))
        self.assertEqual(self.run_main('new', 'ex')[0], 0)
        self.assertIn('ex-2', wk.records())

    def test_review_case_insensitive_allocation(self):
        self.assertEqual(wk.allocate('job', {'Job-1'}), 'job-2')

    def test_review_empty_spawn_base_uses_default(self):
        tree = self.base / '.local/share/wk-spawn/tree.json'
        tree.parent.mkdir(parents=True)
        tree.write_text(json.dumps({'job-1': {'unverified': True}}))
        with patch.dict(os.environ, {'WK_SPAWN_BASE': ''}):
            self.assertIn('job-1', wk.unverified_names())

    def test_config_selection_and_exact_thread_binding(self):
        self.assertEqual(self.run_main('req', 'ex')[0], 0)
        record = wk.records()['ex-1']
        self.assertEqual(record['thread_id'], 'thread-exact')
        self.assertEqual(record['cwd'], str(self.cwd.resolve()))
        self.assertEqual(record['sandbox'], 'workspace-write')

    def test_default_claude_passes_through(self):
        self.assertEqual(self.run_main('new', 'claude-example')[0], 75)
        self.assertEqual(FakeRPC.calls, [])

    def test_sid_grammar_precedes_existing_recover_binding(self):
        record = {'agent': 'codex', 'name': 'recover', 'thread_id': 'existing-recover',
                  'cwd': str(self.cwd), 'sandbox': 'workspace-write', 'stopped': False}
        wk.save(record)
        before = (wk.BASE / 'recover.json').read_bytes()
        for args in [('sid', 'recover', 'claude-1'), ('sid', 'recover'),
                     ('sid', 'recover', 'claude-1', 'extra'), ('sid', 'unknown')]:
            with self.subTest(args=args):
                self.assertEqual(self.run_main(*args)[0], 75)
        self.assertEqual(FakeRPC.calls, [])
        self.assertEqual((wk.BASE / 'recover.json').read_bytes(), before)
        with self.assertRaisesRegex(ValueError, 'sc sid recover is Claude-only'):
            self.run_main('sid', 'recover', 'recover')
        self.assertEqual(FakeRPC.calls, [])

    def test_new_exact_recover_uses_normal_codex_creation(self):
        for command in ('new', 'req'):
            with self.subTest(command=command):
                self.assertEqual(self.run_main(command, 'recover', '--exact-name', '--agent', 'codex', str(self.cwd))[0], 0)
                self.assertEqual(wk.records()['recover']['name'], 'recover')
                self.assertEqual(wk.records()['recover']['thread_id'], 'thread-exact')
                (wk.BASE / 'recover.json').unlink()
        self.assertEqual([method for method, _ in FakeRPC.calls].count('thread/start'), 2)

    def test_recover_base_and_other_command_words_remain_available(self):
        self.assertEqual(self.run_main('new', 'recover', '--agent', 'codex', str(self.cwd))[0], 0)
        self.assertEqual(wk.records()['recover-1']['name'], 'recover-1')
        # Root command words do not occupy a nested command's name position.
        self.assertEqual(self.run_main('new', 'sid', '--exact-name', '--agent', 'codex', str(self.cwd))[0], 0)
        self.assertEqual(wk.records()['sid']['name'], 'sid')

    def test_existing_recover_codex_name_remains_readable(self):
        record = {'agent': 'codex', 'name': 'recover', 'thread_id': 'existing-recover',
                  'cwd': str(self.cwd), 'sandbox': 'workspace-write', 'stopped': False}
        wk.save(record)
        before = (wk.BASE / 'recover.json').read_bytes()
        FakeRPC.thread['id'] = 'existing-recover'
        code, output = self.run_main('sessions', 'recover')
        self.assertEqual(code, 0)
        self.assertEqual(output, f'recover\tcodex\texisting-recover\t{self.cwd}\n')
        self.assertEqual(FakeRPC.calls, [('thread/read', {'threadId': 'existing-recover', 'includeTurns': True})])
        self.assertEqual((wk.BASE / 'recover.json').read_bytes(), before)

    def test_existing_recover_codex_name_restart_keeps_thread_identity(self):
        record = {'agent': 'codex', 'name': 'recover', 'thread_id': 'existing-recover',
                  'cwd': str(self.cwd), 'sandbox': 'workspace-write', 'stopped': True}
        wk.save(record)
        FakeRPC.thread['id'] = 'existing-recover'
        self.assertEqual(self.run_main('restart', 'recover')[0], 0)
        updated = wk.records()['recover']
        self.assertEqual(updated['thread_id'], 'existing-recover')
        self.assertEqual(updated['name'], 'recover')
        self.assertFalse(updated['stopped'])
        self.assertIn(('thread/unarchive', {'threadId': 'existing-recover'}), FakeRPC.calls)
        self.assertFalse(any(method in {'thread/start', 'thread/fork', 'thread/archive',
                                       'turn/start', 'turn/interrupt'} for method, _ in FakeRPC.calls))

    def test_mobile_status_checks_the_bound_thread_and_its_server(self):
        self.create()
        code, output = self.run_main('mobile', 'ex-1', '--status', '--json')
        result = json.loads(output)
        self.assertEqual(code, 0)
        self.assertEqual(result['thread_id'], 'thread-exact')
        self.assertEqual(result['environment_id'], 'env-test')
        self.assertTrue(result['remote_ready'])
        self.assertFalse(result['phone_verified'])
        self.assertNotIn('remoteControl/enable', [m for m, p in FakeRPC.calls])

    def test_mobile_refuses_to_claim_success_for_conflicting_server(self):
        self.create()
        FakeRPC.remote['status'] = 'errored'
        code, output = self.run_main('mobile', 'ex-1', '--status', '--json')
        self.assertEqual(code, 2)
        self.assertFalse(json.loads(output)['remote_ready'])

    def test_mobile_stopped_session_does_not_enable_remote_control(self):
        record = self.create()
        record['stopped'] = True
        wk.save(record)
        with self.assertRaisesRegex(ValueError, 'stopped'):
            self.run_main('mobile', 'ex-1')
        self.assertNotIn('remoteControl/enable', [m for m, p in FakeRPC.calls])

    def test_mobile_enable_uses_same_rpc_and_exact_registered_thread(self):
        self.create()
        FakeRPC.calls.clear()
        self.run_main('mobile', 'ex-1')
        self.assertIn(('remoteControl/enable', None), FakeRPC.calls)
        self.assertFalse(any(m in {'thread/start', 'turn/start'} for m, p in FakeRPC.calls))

    def test_config_dir_selects_daemon_and_survives_operations(self):
        config = str((self.base / 'other account').resolve())
        seen = []
        class InspectRPC(FakeRPC):
            def __init__(self, **kwargs):
                seen.append(os.environ.get('CODEX_HOME'))
        with patch.object(wk, 'RPC', InspectRPC):
            self.run_main('new', 'ex', '--config-dir', config)
            self.run_main('status', '--json', 'ex-1')
            self.run_main('sessions', 'ex-1')
        self.assertEqual(seen, [config, config, config])
        self.assertEqual(wk.records()['ex-1']['config_dir'], config)
        self.assertEqual(os.environ['CODEX_HOME'], str(self.base / '.codex'))

    def test_restart_warns_and_retains_recorded_account(self):
        recorded = str(self.base / 'original')
        self.run_main('new', 'ex', '--config-dir', recorded)
        self.conf.write_text(f'ex|{self.cwd}|codex|{self.base}/changed\n')
        seen = []
        class InspectRPC(FakeRPC):
            def __init__(self, **kwargs):
                seen.append(os.environ.get('CODEX_HOME'))
        with patch.object(wk, 'RPC', InspectRPC), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.run_main('restart', 'ex-1')[0], 0)
        self.assertIn('using the recorded account', err.getvalue())
        self.assertEqual(seen, [recorded])
        self.assertEqual(wk.records()['ex-1']['config_dir'], recorded)

    def test_project_config_and_allowed_dirs(self):
        config = str((self.base / 'other').resolve())
        self.conf.write_text(f'ex|{self.cwd}|codex|{config}|project*\n')
        self.run_main('new', 'ex')
        self.assertEqual(wk.records()['ex-1']['config_dir'], config)
        with self.assertRaisesRegex(ValueError, 'allowed_dirs'):
            self.run_main('new', 'ex', str(self.base))

    def test_explicit_codex_overrides_claude(self):
        with patch.object(wk, 'create_auto_worktree', return_value=str(self.cwd)):
            self.run_main('req', 'claude-example', '--agent', 'codex', '--auto')
        self.assertEqual(wk.records()['claude-example-1']['sandbox'], 'danger-full-access')

    def test_auto_rejection_does_not_create_worktree(self):
        self.create()
        with patch.object(wk, 'create_auto_worktree') as checkout:
            with self.assertRaises(ValueError):
                self.run_main('new', 'ex-1', '--exact-name', '--auto')
            checkout.assert_not_called()
        with patch.object(wk, 'create_auto_worktree') as checkout:
            with patch.object(wk, 'Admission', side_effect=ValueError('limit')):
                with self.assertRaisesRegex(ValueError, 'limit'):
                    self.run_main('new', 'ex', '--auto')
            checkout.assert_not_called()

    def init_repo(self):
        for args in (('init', '-q'), ('config', 'user.name', 'Test'),
                     ('config', 'user.email', 'test@example.invalid'),
                     ('commit', '--allow-empty', '-qm', 'initial')):
            subprocess.run(['git', '-C', str(self.cwd), *args], check=True, capture_output=True)

    def test_auto_rejected_thread_removes_the_unused_worktree(self):
        self.init_repo()
        class RejectingRPC(FakeRPC):
            error = wk.RPCError
            def call(self, method, params):
                if method == 'thread/start':
                    raise self.error('thread/start failed')
                return super().call(method, params)
        with patch.object(wk, 'RPC', RejectingRPC):
            with self.assertRaisesRegex(ValueError, 'thread/start failed'):
                self.run_main('new', 'ex', '--auto')
            self.assertEqual(list(self.base.glob('*-wk-auto-*')), [])
            starting = self.base / '.local/share/wk-spawn/sid'
            self.assertEqual(list(starting.glob('*.launching')), [])
            # Without an answer the thread may exist, so its directory must stay.
            RejectingRPC.error = TimeoutError
            with self.assertRaises(TimeoutError):
                self.run_main('new', 'other', '--auto', '--agent', 'codex', str(self.cwd))
        worktree, = self.base.glob('*-wk-auto-*')
        self.assertTrue(os.path.samefile((starting / 'other-1.launching').read_text().strip(), worktree))

    def test_directory_is_recorded_until_the_session_is_registered(self):
        record = self.base / '.local/share/wk-spawn/sid/ex-1.launching'
        class NamingFails(FakeRPC):
            def call(self, method, params):
                if method == 'thread/start':
                    seen.append(record.read_text().strip())
                if method == 'thread/name/set':
                    raise wk.RPCError('naming failed')
                return super().call(method, params)
        seen = []
        with patch.object(wk, 'RPC', NamingFails):
            with self.assertRaisesRegex(ValueError, 'naming failed'):
                self.run_main('new', 'ex')
            # The thread exists although it was never registered.
            self.assertTrue(record.exists())
        self.assertEqual(seen, [str(self.cwd.resolve())])

    def test_auto_checkout_does_not_hold_the_allocation_lock(self):
        def checkout(cwd, validate=None):
            self.assertEqual(self.run_main('new', 'second', '--agent', 'codex', str(self.cwd))[0], 0)
            with self.assertRaises(ValueError):
                self.run_main('new', 'ex')
            return cwd
        with patch.object(wk, 'create_auto_worktree', side_effect=checkout):
            self.assertEqual(self.run_main('new', 'ex', '--auto')[0], 0)
        self.assertEqual(set(wk.records()), {'ex-1', 'second-1'})

    def test_restart_keeps_full_access_only_in_a_dedicated_worktree(self):
        self.init_repo()
        path = wk.create_auto_worktree(str(self.cwd))
        for cwd, auto, expected in ((path, True, 'danger-full-access'),
                                    (str(self.cwd), True, 'workspace-write'),
                                    (str(self.cwd), None, 'workspace-write'),
                                    (str(self.cwd), False, 'danger-full-access')):
            with self.subTest(cwd=cwd, auto=auto):
                record = {'agent': 'codex', 'name': 'unattended', 'thread_id': 'thread-exact', 'cwd': cwd,
                          'sandbox': 'danger-full-access', 'stopped': False}
                if auto is not None:
                    record['auto'] = auto
                wk.save(record)
                FakeRPC.calls = []
                FakeRPC.thread['cwd'] = cwd
                with redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(self.run_main('restart', 'unattended')[0], 0)
                resumed = next(p for m, p in FakeRPC.calls if m == 'thread/resume')
                self.assertEqual(resumed['sandbox'], expected)
                self.assertEqual(wk.records()['unattended']['sandbox'], expected)
                self.assertEqual('WARNING' in err.getvalue(), expected == 'workspace-write')

    def test_restart_never_lowers_an_explicit_sandbox(self):
        for number, options in enumerate((('--sandbox', 'danger-full-access'),
                                          ('--auto', '--sandbox', 'danger-full-access')), 1):
            with self.subTest(options=options):
                name = f'ex-{number}'
                # Even where the directory cannot be verified as an --auto worktree.
                with patch.object(wk, 'create_auto_worktree', return_value=str(self.cwd.resolve())):
                    self.run_main('new', 'ex', *options)
                FakeRPC.calls = []
                with redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(self.run_main('restart', name)[0], 0)
                resumed = next(p for m, p in FakeRPC.calls if m == 'thread/resume')
                self.assertEqual(resumed['sandbox'], 'danger-full-access')
                self.assertNotIn('WARNING', err.getvalue())

    def test_restart_fails_when_codex_keeps_the_previous_sandbox(self):
        for stopped in (False, True):
            with self.subTest(stopped=stopped):
                record = {'agent': 'codex', 'name': 'unattended', 'thread_id': 'thread-exact',
                          'cwd': str(self.cwd), 'sandbox': 'danger-full-access', 'stopped': stopped}
                wk.save(record)
                FakeRPC.calls = []
                FakeRPC.held_sandbox = 'danger-full-access'
                with redirect_stderr(io.StringIO()), \
                     self.assertRaisesRegex(ValueError, 'dangerFullAccess.*workspace-write'):
                    self.run_main('restart', 'unattended')
                self.assertEqual(wk.records()['unattended'], record)
                # A session that was stopped is stopped again, not left running with full access.
                self.assertEqual(FakeRPC.calls[-1][0] == 'thread/archive', stopped)
                # Once the other client is gone, the same command works.
                FakeRPC.held_sandbox = None
                with redirect_stderr(io.StringIO()):
                    self.assertEqual(self.run_main('restart', 'unattended')[0], 0)
                self.assertEqual(wk.records()['unattended']['sandbox'], 'workspace-write')

    def test_restart_failure_stays_unverified_when_it_cannot_stop_the_thread_again(self):
        record = {'agent': 'codex', 'name': 'unattended', 'thread_id': 'thread-exact',
                  'cwd': str(self.cwd), 'sandbox': 'danger-full-access', 'stopped': True}
        wk.save(record)
        FakeRPC.held_sandbox = 'danger-full-access'
        FakeRPC.fail = 'thread/archive'
        with redirect_stderr(io.StringIO()), self.assertRaisesRegex(ValueError, 'RPC failure'):
            self.run_main('restart', 'unattended')
        self.assertEqual(wk.records()['unattended'], record)
        self.assertIn('unattended', wk.unverified_names())

    def test_resume_does_not_register_a_sandbox_codex_did_not_apply(self):
        FakeRPC.held_sandbox = 'danger-full-access'
        with self.assertRaisesRegex(ValueError, 'dangerFullAccess.*workspace-write'):
            self.run_main('new', 'ex', '--resume', 'thread-exact')
        self.assertEqual(wk.records(), {})
        self.assertEqual(wk.unverified_names(), set())
        self.assertFalse(any(m == 'thread/name/set' for m, _ in FakeRPC.calls))

    def test_explicit_claude_overrides_config(self):
        self.assertEqual(self.run_main('new', 'ex', '--agent', 'claude')[0], 75)
        self.assertEqual(FakeRPC.calls, [])

    def test_suffix_and_stopped_records_not_reused(self):
        record = self.create()
        record['stopped'] = True
        wk.save(record)
        self.run_main('new', 'ex', '--suffix', 'review')
        self.assertIn('ex-2_review', wk.records())

    def test_invalid_inputs_never_start_thread(self):
        for args in [('new', '../escape', '--agent', 'codex'), ('new', 'ex', '--continue'),
                     ('new', 'ex', '--fork'),
                     ('new', 'ex', '--agent', 'typo')]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.run_main(*args)
        self.assertEqual(FakeRPC.calls, [])

    def test_duplicate_name_rejected_even_replace_sid(self):
        self.create()
        with self.assertRaisesRegex(ValueError, 'already registered'):
            self.run_main('new', 'ex-1', '--agent', 'codex', '--replace-sid', str(self.cwd))

    def test_resume_cwd_and_binding_guard(self):
        self.create()
        with self.assertRaisesRegex(ValueError, 'already bound'):
            self.run_main('new', 'ex', '--resume', 'thread-exact')
        FakeRPC.thread['cwd'] = '/different'
        with self.assertRaisesRegex(ValueError, 'different cwd'):
            self.run_main('new', 'ex', '--resume', 'elsewhere')

    def test_command_queues_busy_turn_with_registered_thread_id(self):
        self.create()
        FakeRPC.thread['turns'] = [{'id': 'busy', 'status': 'inProgress'}]
        with patch.object(wk, 'queue_message', return_value='message-1') as queue:
            code, output = self.run_main('cmd', 'ex-1', 'hello', '--wait', '1')
        self.assertEqual(code, 0)
        self.assertEqual(output, 'QUEUED ex-1 thread=thread-exact message=message-1\n')
        queue.assert_called_once_with('thread-exact', 'hello')
        self.assertFalse(any(m == 'turn/start' for m, p in FakeRPC.calls))

    def test_command_refuses_a_sandbox_wider_than_the_record(self):
        self.create()
        busy = [{'id': 'turn-1', 'status': 'inProgress', 'items': []}]
        for turns in ([], busy):
            for held, sent in (('danger-full-access', False), ('workspace-write', True), ('read-only', True)):
                with self.subTest(busy=bool(turns), held=held), \
                        patch.object(wk, 'queue_message', return_value='message-1') as queue:
                    FakeRPC.calls = []
                    FakeRPC.held_sandbox = held
                    FakeRPC.thread['turns'] = turns
                    if sent:
                        self.run_main('cmd', 'ex-1', 'work', '--wait', '0')
                    else:
                        with self.assertRaisesRegex(ValueError, 'message was not sent'):
                            self.run_main('cmd', 'ex-1', 'work', '--wait', '0')
                    started = 'turn/start' in [m for m, _ in FakeRPC.calls]
                    self.assertEqual((started, queue.called), (sent and not turns, sent and bool(turns)))
                    self.assertEqual(wk.records()['ex-1']['sandbox'], 'workspace-write')

    def test_command_no_queue_rejects_busy_without_sending(self):
        self.create()
        FakeRPC.thread['turns'] = [{'id': 'busy', 'status': 'inProgress'}]
        with self.assertRaisesRegex(ValueError, 'working'):
            self.run_main('cmd', 'ex-1', 'hello', '--no-queue')
        self.assertFalse(any(m == 'turn/start' for m, p in FakeRPC.calls))

    def test_queue_message_invokes_codex_with_thread_id_and_parses_confirmation(self):
        result = subprocess.CompletedProcess([], 0, 'Queued message message-1 for thread thread-exact.\n', '')
        with patch.dict(os.environ, {'WK_CODEX_BIN': ''}), \
             patch.object(wk.shutil, 'which', return_value='/test/codex'), \
             patch.object(wk.subprocess, 'run', return_value=result) as run:
            self.assertEqual(wk.queue_message('thread-exact', 'literal payload'), 'message-1')
        run.assert_called_once_with(['/test/codex', 'queue', '--thread', 'thread-exact',
                                    '--message', 'literal payload'], stdin=subprocess.DEVNULL,
                                    text=True, capture_output=True, timeout=30)

    def test_queue_message_failure_preserves_refusal(self):
        result = subprocess.CompletedProcess([], 1, '', 'No active session found')
        with patch.object(wk.shutil, 'which', return_value='/test/codex'), \
             patch.object(wk.subprocess, 'run', return_value=result):
            with self.assertRaisesRegex(ValueError, 'Codex is working; message was not sent'):
                wk.queue_message('thread-exact', 'hello')

    def test_queue_message_missing_binary_preserves_refusal(self):
        with patch.object(wk.shutil, 'which', return_value=None):
            with self.assertRaisesRegex(ValueError, 'Codex is working; message was not sent'):
                wk.queue_message('thread-exact', 'hello')

    def test_command_preserves_literal_payload(self):
        self.create()
        message = 'quote "\n$(do not execute) `literal` \\ path'
        self.run_main('cmd', 'ex-1', message, '--wait', '0')
        sent = next(p for m, p in FakeRPC.calls if m == 'turn/start')
        self.assertEqual(sent['input'][0]['text'], message)
        self.assertEqual(sent['threadId'], 'thread-exact')

    def test_command_failure_is_not_success(self):
        self.create()
        FakeRPC.fail = 'turn/start'
        with self.assertRaisesRegex(ValueError, 'RPC failure'):
            self.run_main('cmd', 'ex-1', 'hello', '--wait', '0')

    def test_kill_preserves_binding_and_restart_reuses_id(self):
        self.create()
        self.run_main('kill', 'ex-1')
        self.assertTrue(wk.records()['ex-1']['stopped'])
        self.run_main('restart', 'ex-1')
        self.assertFalse(wk.records()['ex-1']['stopped'])
        self.assertEqual(wk.records()['ex-1']['thread_id'], 'thread-exact')
        self.assertEqual(sum(m == 'thread/start' for m, p in FakeRPC.calls), 1)
        methods = [m for m, p in FakeRPC.calls]
        self.assertLess(methods.index('thread/unarchive'), methods.index('thread/resume'))

    def test_record_changed_before_lock_is_not_acted_on(self):
        self.create()
        stale = wk.records()['ex-1']
        self.run_main('kill', 'ex-1')
        before = (wk.BASE / 'ex-1.json').read_bytes()
        FakeRPC.calls.clear()
        for command in (['cmd', 'ex-1', 'hello'], ['kill', 'ex-1']):
            with self.assertRaisesRegex(ValueError, 'session changed'):
                wk.operate(command[0], command[1:], dict(stale))
        self.assertEqual(FakeRPC.calls, [])
        self.assertEqual((wk.BASE / 'ex-1.json').read_bytes(), before)

    def test_status_json_codex_only(self):
        self.create()
        code, out = self.run_main('status', '--json', 'ex-1')
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)['sessions'][0]['state'], 'idle')

    def test_unreachable_status_is_unknown(self):
        self.create()
        FakeRPC.fail = 'thread/read'
        _, out = self.run_main('status', '--json', 'ex-1')
        row = json.loads(out)['sessions'][0]
        self.assertEqual(row['state'], 'unknown')
        self.assertEqual(row['command_gate']['decision'], 'refuse')

    def test_mixed_status_retains_claude(self):
        self.create()
        with patch.object(wk, 'shell', return_value=subprocess.CompletedProcess([], 0, json.dumps({'sessions': [{'name': 'claude-1'}]}))):
            _, out = self.run_main('status', '--json')
        self.assertEqual([r['name'] for r in json.loads(out)['sessions']], ['claude-1', 'ex-1'])

    def test_lock_prevents_competing_operation(self):
        with wk.lock('ex-1'):
            with self.assertRaisesRegex(ValueError, 'in progress'):
                with wk.lock('ex-1'): pass

    def test_shared_lock_blocks_shell_adapter(self):
        env = dict(os.environ, WK_SID_LOCK_TIMEOUT_SEC='0')
        with wk.shared_lock('ex', base=True):
            result = subprocess.run(['bash', '-c',
                '. "$1"; wk_sid_base_lock_acquire "$HOME/.local/share/wk-spawn/sid" ex',
                'test', str(ROOT / 'bin/wk-common.sh')], env=env, capture_output=True)
        self.assertNotEqual(result.returncode, 0)

    def test_claude_allocator_reserves_codex_names(self):
        self.create()
        result = subprocess.run(['bash', '-c',
            '. "$1"; PFX=wk-; LEGACY_PFX=rc-; SCREEN=/usr/bin/true; wk_allocate_name ex',
            'test', str(ROOT / 'bin/wk-common.sh')],
            env=dict(os.environ, WK_CODEX_STATE_DIR=str(wk.BASE)), text=True, capture_output=True)
        self.assertEqual(result.stdout.strip(), 'ex-2')

    def test_case_collision_does_not_replace_binding(self):
        self.create()
        with self.assertRaisesRegex(ValueError, 'already registered'):
            self.run_main('new', 'EX-1', '--agent', 'codex', str(self.cwd))
        self.assertEqual(set(wk.records()), {'ex-1'})

    def test_attach_preserves_cwd_and_sandbox(self):
        record = self.create()
        record['sandbox'] = 'read-only'
        wk.save(record)
        with patch.object(wk.os, 'chdir') as chdir, patch.object(wk.os, 'execvp', side_effect=RuntimeError('exec')) as execute:
            with self.assertRaisesRegex(RuntimeError, 'exec'):
                self.run_main('attach', 'ex-1')
        argv = execute.call_args.args[1]
        self.assertNotIn('--remote', argv)
        self.assertEqual(argv[argv.index('-s') + 1], 'read-only')
        self.assertEqual(argv[-1], 'thread-exact')
        chdir.assert_called_once_with(record['cwd'])

    def test_empty_command_never_sent(self):
        self.create()
        with self.assertRaisesRegex(ValueError, 'not a status probe'):
            self.run_main('cmd', 'ex-1', '   ')
        self.assertFalse(any(m == 'turn/start' for m, p in FakeRPC.calls))

    def test_hard_kill_flag_before_name_routes_to_codex(self):
        self.create()
        self.run_main('kill', '--hard', 'ex-1')
        self.assertTrue(wk.records()['ex-1']['stopped'])

    def test_waiting_command_releases_lock_for_interrupt(self):
        self.create()
        original_read = wk.read
        reads = 0
        def observe(rpc, record, turns=False):
            nonlocal reads
            reads += 1
            result = original_read(rpc, record, turns)
            if reads == 2:
                with wk.lock(record['name']):
                    pass
                result['turns'] = [{'id': 'turn-1', 'status': 'completed', 'items': []}]
            return result
        with patch.object(wk, 'read', side_effect=observe):
            self.run_main('cmd', 'ex-1', 'hello', '--wait', '1')
        self.assertEqual(reads, 2)

    def scratch_env(self):
        env = patch.dict(os.environ, {'WK_CLAUDE_TMP_ROOT': str(self.base / 'claude-tmp'),
                                      'CODEX_HOME': str(self.base / '.codex')})
        env.start(); self.addCleanup(env.stop)
        return self.base / 'claude-tmp' / wk.scratch.project_slug(self.cwd.resolve())

    def test_start_passes_scratch_instructions_and_config(self):
        project = self.scratch_env()
        self.create()
        params = next(p for m, p in FakeRPC.calls if m == 'thread/start')
        pad = project / 'ex-1' / 'scratchpad'
        self.assertTrue(pad.is_dir())
        for level in (project.parent, project, pad.parent, pad):
            self.assertEqual(level.stat().st_mode & 0o777, 0o700, level)
        self.assertIn(str(pad), params['developerInstructions'])
        self.assertIn('/tmp 直下などに置かず', params['developerInstructions'])
        for key in ('TMPDIR', 'TMP', 'TEMP', 'WK_SCRATCH'):
            self.assertEqual(params['config'][f'shell_environment_policy.set.{key}'], str(pad))
        self.assertNotIn('shell_environment_policy.set', params['config'])
        self.assertEqual(params['config']['sandbox_workspace_write.writable_roots'], [str(pad)])

    def test_project_slug_matches_claude_code(self):
        self.assertEqual(wk.scratch.project_slug('/Users/example.user/.cache/wk-scratch-test/real/proj'),
                         '-Users-example-user--cache-wk-scratch-test-real-proj')
        self.assertEqual(wk.scratch.project_slug('/a/sample-task_01X'), '-a-sample-task-01X')

    def test_scratch_config_keeps_user_roots_and_instructions(self):
        self.scratch_env()
        (self.base / '.codex').mkdir()
        (self.base / '.codex/config.toml').write_text(
            'developer_instructions = "mine"\n[sandbox_workspace_write]\nwritable_roots = ["/keep"]\n')
        self.create()
        params = next(p for m, p in FakeRPC.calls if m == 'thread/start')
        self.assertEqual(params['config']['sandbox_workspace_write.writable_roots'][0], '/keep')
        self.assertEqual(len(params['config']['sandbox_workspace_write.writable_roots']), 2)
        self.assertTrue(params['developerInstructions'].startswith('mine\n\n'))

    def test_full_access_does_not_override_writable_roots(self):
        self.scratch_env()
        with patch.object(wk, 'create_auto_worktree', return_value=str(self.cwd)):
            self.run_main('new', 'ex', '--auto')
        params = next(p for m, p in FakeRPC.calls if m == 'thread/start')
        self.assertNotIn('sandbox_workspace_write.writable_roots', params['config'])
        self.assertIn('shell_environment_policy.set.TMPDIR', params['config'])

    def test_resume_and_fork_pass_scratch_and_keep_contents(self):
        project = self.scratch_env()
        (project / 'other-1' / 'scratchpad').mkdir(parents=True)
        (project / 'other-1' / 'scratchpad' / 'keep').write_text('x')
        for extra in ([], ['--fork']):
            FakeRPC.calls = []
            self.run_main('new', 'other', str(self.cwd), '--agent', 'codex', '--resume', 'source-id', *extra)
            method = 'thread/fork' if extra else 'thread/resume'
            params = next(p for m, p in FakeRPC.calls if m == method)
            self.assertIn('developerInstructions', params)
            self.assertEqual(params['config']['shell_environment_policy.set.TMPDIR'],
                             str(project / 'other-1' / 'scratchpad'))
            self.assertTrue((project / 'other-1' / 'scratchpad' / 'keep').exists())
            for path in wk.BASE.glob('*.json'):
                path.unlink()

    def test_new_conversation_retires_existing_area(self):
        project = self.scratch_env()
        (project / 'ex-1' / 'scratchpad').mkdir(parents=True)
        (project / 'ex-1' / 'scratchpad' / 'stale').write_text('x')
        self.create()
        self.assertFalse((project / 'ex-1' / 'scratchpad' / 'stale').exists())
        retired = [p for p in project.iterdir() if p.name.startswith('ex-1.retired-')]
        self.assertEqual(len(retired), 1)
        self.assertTrue((retired[0] / 'scratchpad' / 'stale').exists())

    def test_kill_keeps_area_and_restart_reuses_it(self):
        project = self.scratch_env()
        self.create()
        (project / 'ex-1' / 'scratchpad' / 'note').write_text('x')
        self.run_main('kill', 'ex-1')
        self.assertTrue((project / 'ex-1' / 'scratchpad' / 'note').exists())
        self.assertEqual([p.name for p in project.iterdir()], ['ex-1'])
        FakeRPC.calls = []
        self.run_main('restart', 'ex-1')
        params = next(p for m, p in FakeRPC.calls if m == 'thread/resume')
        self.assertEqual(params['config']['shell_environment_policy.set.TMPDIR'],
                         str(project / 'ex-1' / 'scratchpad'))
        self.assertTrue((project / 'ex-1' / 'scratchpad' / 'note').exists())

    def test_command_passes_scratch_only_when_thread_not_loaded(self):
        self.scratch_env()
        self.create()
        FakeRPC.calls = []
        self.run_main('cmd', 'ex-1', 'hello', '--wait', '0')
        params = next(p for m, p in FakeRPC.calls if m == 'thread/resume')
        self.assertNotIn('config', params)
        FakeRPC.thread['status'] = {'type': 'notLoaded'}
        FakeRPC.calls = []
        self.run_main('cmd', 'ex-1', 'hello', '--wait', '0')
        params = next(p for m, p in FakeRPC.calls if m == 'thread/resume')
        self.assertIn('developerInstructions', params)
        self.assertIn('shell_environment_policy.set.TMPDIR', params['config'])

    def test_attach_cli_passes_scratch_overrides(self):
        project = self.scratch_env()
        self.create()
        with patch.object(wk.os, 'chdir'), patch.object(wk.os, 'execvp', side_effect=RuntimeError('exec')) as execute:
            with self.assertRaisesRegex(RuntimeError, 'exec'):
                self.run_main('attach', 'ex-1')
        argv = execute.call_args.args[1]
        overrides = [argv[i + 1] for i, value in enumerate(argv) if value == '-c']
        pad = str(project / 'ex-1' / 'scratchpad')
        self.assertIn(f'shell_environment_policy.set.TMPDIR={json.dumps(pad)}', overrides)
        self.assertTrue(any(o.startswith('developer_instructions="') for o in overrides))
        self.assertEqual(argv[-1], 'thread-exact')

    def test_cleanup_removes_only_expired_wk_areas(self):
        project = self.scratch_env()
        root = project.parent
        self.create()                                  # ex-1: running Codex binding
        record = wk.records()['ex-1']
        stopped = dict(record, name='old-stopped', stopped=True)
        wk.save(stopped)
        uuid_dir = project / '11111111-2222-4333-8444-555555555555' / 'scratchpad'
        dirs = {
            'running': project / 'ex-1',
            'stopped': project / 'old-stopped',
            'retired': project / 'ex-1.retired-20200101000000',
            'unknown': project / 'not-a-wk-name',
            'uuid': uuid_dir.parent,
            'fresh_retired': project / 'ex-1.retired-20990101000000',
        }
        for path in dirs.values():
            (path / 'scratchpad').mkdir(parents=True, exist_ok=True)
        uuid_dir.mkdir(parents=True, exist_ok=True)
        (root / 'cc-socks').mkdir()
        outside = self.base / 'outside'
        outside.mkdir()
        (outside / 'precious').write_text('x')
        (project / 'linked').symlink_to(outside)
        (root / 'wk').mkdir()
        (root / 'wk' / 'wk-old.ABC').write_text('x')
        (root / 'wk' / 'wk-new.ABC').write_text('x')
        old = 1577836800  # 2020-01-01
        for key in ('running', 'stopped', 'retired', 'unknown', 'uuid'):
            for dirpath, dirnames, filenames in os.walk(dirs[key]):
                os.utime(dirpath, (old, old))
        for path in (root / 'cc-socks', root / 'wk' / 'wk-old.ABC'):
            os.utime(path, (old, old))
        os.utime(project / 'linked', (old, old), follow_symlinks=False)
        with patch.dict(os.environ, {'WK_CODEX_STATE_DIR': str(wk.BASE)}):
            removed = wk.scratch.cleanup()
        self.assertTrue(dirs['running'].exists())
        self.assertFalse(dirs['stopped'].exists())
        self.assertFalse(dirs['retired'].exists())
        self.assertTrue(dirs['fresh_retired'].exists())
        self.assertTrue(dirs['unknown'].exists())
        self.assertTrue(dirs['uuid'].exists())
        self.assertTrue((root / 'cc-socks').exists())
        self.assertTrue((project / 'linked').is_symlink())
        self.assertTrue((outside / 'precious').exists())
        self.assertFalse((root / 'wk' / 'wk-old.ABC').exists())
        self.assertTrue((root / 'wk' / 'wk-new.ABC').exists())
        self.assertEqual(len(removed), 3)

    def test_shell_entrypoint_invalid_agent(self):
        for entry, args in [('wk', ['new']), ('wk-req', [])]:
            result = subprocess.run([str(ROOT / 'bin' / entry), *args, 'ex', '--agent', 'typo'],
                                    text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('agent must be', result.stderr)

try:
    from websockets.sync.server import unix_serve
except ImportError:
    unix_serve = None


@unittest.skipIf(unix_serve is None, 'websockets not installed')
class RPCLargeFrameTests(unittest.TestCase):
    def test_response_over_1mib_is_received(self):
        big = 'x' * (3 * 1024 * 1024)

        def handler(ws):
            for raw in ws:
                msg = json.loads(raw)
                if 'id' in msg:
                    result = {'blob': big} if msg['method'] == 'big' else {}
                    ws.send(json.dumps({'id': msg['id'], 'result': result}))

        with tempfile.TemporaryDirectory() as tmp:
            sock = str(Path(tmp) / 's.sock')
            with unix_serve(handler, sock, max_size=None) as server:
                threading.Thread(target=server.serve_forever, daemon=True).start()
                env = {'WK_CODEX_SOCKET': sock, 'WK_CODEX_BIN': '/usr/bin/true'}
                with patch.dict(os.environ, env):
                    rpc = wk.RPC()
                    self.addCleanup(rpc.ws.close)
                    self.assertEqual(len(rpc.call('big', {})['blob']), len(big))
                server.shutdown()

    def test_connection_does_not_emit_deprecation_warning(self):
        def handler(ws):
            for raw in ws:
                msg = json.loads(raw)
                if 'id' in msg:
                    ws.send(json.dumps({'id': msg['id'], 'result': {}}))

        with tempfile.TemporaryDirectory() as tmp:
            sock = str(Path(tmp) / 's.sock')
            with unix_serve(handler, sock) as server:
                threading.Thread(target=server.serve_forever, daemon=True).start()
                env = {'WK_CODEX_SOCKET': sock, 'WK_CODEX_BIN': '/usr/bin/true'}
                with patch.dict(os.environ, env), warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter('always')
                    with wk.RPC() as rpc:
                        rpc.call('ping', {})
                server.shutdown()
        self.assertEqual([str(w.message) for w in caught if w.category is DeprecationWarning], [])

    def test_connection_is_closed_when_initialize_fails(self):
        closed = threading.Event()

        def handler(ws):
            msg = json.loads(ws.recv())
            ws.send(json.dumps({'id': msg['id'], 'error': {'message': 'initialize refused'}}))
            for _ in ws:
                pass
            closed.set()

        with tempfile.TemporaryDirectory() as tmp:
            sock = str(Path(tmp) / 's.sock')
            with unix_serve(handler, sock) as server:
                threading.Thread(target=server.serve_forever, daemon=True).start()
                env = {'WK_CODEX_SOCKET': sock, 'WK_CODEX_BIN': '/usr/bin/true'}
                with patch.dict(os.environ, env):
                    # Keep the exception (and so the half-built RPC) alive: only an explicit close counts.
                    with self.assertRaisesRegex(ValueError, 'initialize refused') as failure:
                        wk.RPC()
                    self.assertTrue(closed.wait(5), repr(failure.exception))
                server.shutdown()


if __name__ == '__main__': unittest.main()

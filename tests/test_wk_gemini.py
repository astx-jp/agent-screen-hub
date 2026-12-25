import importlib.util
import io
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('wk_gemini', ROOT / 'bin/wk-gemini.py')
wk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wk)
real_launch = wk.launch


class GeminiTests(unittest.TestCase):
    """screen と gemini 本体は偽物に差し替え、台帳・分岐・名前の衝突回避を確かめる。"""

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
        self.conf.write_text(f'gex|{self.cwd}|gemini\nclaude-example|{self.cwd}|claude\n')
        env = patch.dict(os.environ, {'WK_PROJECTS_CONF': str(self.conf), 'HOME': str(self.base), 'WK_SPAWN_BASE': str(self.base / '.local/share/wk-spawn'),
                                           'WK_SCREEN': str(self.screen_bin), 'WK_CLAUDE_TMP_ROOT': str(self.base / 'scratch'),
                                      'WK_GEMINI_STATE_DIR': str(self.base / 'gemini'),
                                      'WK_CODEX_STATE_DIR': str(self.base / 'codex'),
                                      'WK_SKIP_GEMINI': '0'})
        env.start(); self.addCleanup(env.stop)
        for key in ('SC_CONF_FILE', 'WK_CONF_DIR'): os.environ.pop(key, None)
        self.windows = set()      # 生きている screen 窓(wkg- を除いた名前)
        self.state = {}           # 名前 -> idle / busy
        self.launched = []
        self.sent = []
        self.cmdline = []
        for target, value in {
            'BASE': self.base / 'gemini',
            'live_windows': lambda: set(self.windows),
            'alive': lambda n: n in self.windows,
            'observe': self.fake_observe,
            'launch': self.fake_launch,
            'stop_window': lambda n: self.windows.discard(n),
            'send_text': self.fake_send,
            'hardcopy': lambda n, history=False: ' ✦ answer\n─────\n > Type your message\n',
        }.items():
            p = patch.object(wk, target, value)
            p.start(); self.addCleanup(p.stop)
        p = patch.object(wk.codex, 'screen_names', return_value=set())
        p.start(); self.addCleanup(p.stop)
        p = patch.object(wk.codex, 'BASE', self.base / 'codex')
        p.start(); self.addCleanup(p.stop)

    def fake_observe(self, name):
        if name not in self.windows:
            return 'stopped', 'gemini_window_missing'
        return self.state.get(name, 'idle'), 'x'

    def fake_launch(self, record, resume):
        self.launched.append((record['name'], record['session_id'], resume, record['approval_mode']))
        self.windows.add(record['name'])

    def fake_send(self, name, text):
        self.sent.append((name, text))
        return True

    def run_main(self, *args):
        with redirect_stdout(io.StringIO()) as output:
            code = wk.main(list(args))
        return code, output.getvalue()

    def create(self, *extra):
        self.assertEqual(self.run_main('new', 'gex', *extra)[0], 0)
        return wk.records()['gex-1']

    def test_review_hook_variables_are_removed_from_screen_and_child(self):
        with patch.dict(os.environ, {'WK_STATE_FILE': 'parent-state', 'WK_LAUNCH_ID': 'parent-id'}):
            self.assertFalse('WK_STATE_FILE' in wk.screen_env())
            self.assertFalse('WK_LAUNCH_ID' in wk.screen_env())
            with patch.object(wk, 'screen_bin', return_value='/fake/screen'), \
                 patch.object(wk, 'gemini_bin', return_value='/fake/gemini'), \
                 patch.object(wk.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run, \
                 patch.object(wk, 'wait_ready', return_value=True):
                real_launch({'name': 'child', 'cwd': str(self.cwd), 'session_id': 'id', 'approval_mode': 'default'}, False)
            command = run.call_args.args[0][-1]
            self.assertIn('-u WK_STATE_FILE', command)
            self.assertIn('-u WK_LAUNCH_ID', command)

    def test_auto_launch_clears_git_overrides_in_screen_command(self):
        with patch.object(wk, 'screen_bin', return_value='/fake/screen'), \
             patch.object(wk, 'gemini_bin', return_value='/fake/gemini'), \
             patch.object(wk.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run, \
             patch.object(wk, 'wait_ready', return_value=True):
            real_launch({'name': 'child', 'cwd': str(self.cwd), 'session_id': 'id', 'approval_mode': 'yolo'}, False)
        for key in wk.codex.auto_worktree_module().GIT_OVERRIDES:
            self.assertIn('-u ' + key, run.call_args.args[0][-1])

    def test_guard_failed_readiness_keeps_window_and_counts_unverified(self):
        ancestry = patch.dict(os.environ, {'WK_SESSION_NAME': 'parent', 'WK_AGENT': 'claude', 'WK_DEPTH': '1', 'WK_ROOT': 'root'})
        ancestry.start(); self.addCleanup(ancestry.stop)
        real_run = subprocess.run
        def fake_run(args, **kwargs):
            if args[0] == '/fake/screen':
                return subprocess.CompletedProcess(args, 0, '', '')
            return real_run(args, **kwargs)
        with patch.object(wk, 'launch', real_launch), \
             patch.object(wk, 'screen_bin', return_value='/fake/screen'), \
             patch.object(wk.subprocess, 'run', side_effect=fake_run), \
             patch.object(wk, 'wait_ready', return_value=False), \
             patch.object(wk, 'quit_window') as quit_window:
            with self.assertRaisesRegex(ValueError, r'sc admission-reclaim gex-1 --confirmed-stopped'):
                self.run_main('new', 'gex')
            quit_window.assert_not_called()
        import json
        tree = json.loads((self.base / '.local/share/wk-spawn/tree.json').read_text())
        self.assertTrue(tree['gex-1']['unverified'])
        with patch.dict(os.environ, {'WK_MAX_ACTIVE': '1'}):
            with self.assertRaises(ValueError):
                self.run_main('new', 'gex')

    def test_guard_launch_passes_child_environment_to_shell(self):
        captured = []
        real_run = subprocess.run
        def fake_run(args, **kwargs):
            if args[0] == '/fake/screen':
                captured.append(args)
                return subprocess.CompletedProcess(args, 0, '', '')
            return real_run(args, **kwargs)
        with patch.dict(os.environ, {'WK_SESSION_NAME': 'parent', 'WK_AGENT': 'claude',
                                     'WK_DEPTH': '1', 'WK_ROOT': 'root'}), \
             patch.object(wk, 'launch', real_launch), \
             patch.object(wk, 'screen_bin', return_value='/fake/screen'), \
             patch.object(wk.subprocess, 'run', side_effect=fake_run), \
             patch.object(wk, 'wait_ready', return_value=True):
            self.run_main('new', 'gex')
        command = captured[0][-1]
        for part in ('WK_SESSION_NAME=gex-1', 'WK_AGENT=gemini', 'WK_DEPTH=2', 'WK_ROOT=root',
                     '-u WK_SPAWN_CONTEXT_FILE', '-u WK_SPAWN_REQUEST_ID'):
            self.assertIn(part, command)

    def test_config_selects_gemini_and_binds_fresh_uuid(self):
        code, out = self.run_main('req', 'gex')
        self.assertEqual(code, 0)
        record = wk.records()['gex-1']
        self.assertEqual(record['agent'], 'gemini')
        self.assertEqual(record['cwd'], str(self.cwd.resolve()))
        self.assertEqual(record['approval_mode'], 'default')
        self.assertFalse(record['stopped'])
        self.assertEqual(self.launched, [('gex-1', record['session_id'], False, 'default')])
        self.assertIn(f"OK gex-1 {self.cwd.resolve()} agent=gemini session={record['session_id']}", out)

    def test_explicit_config_rejected_and_project_config_warns(self):
        for command in ('new', 'req'):
            with self.subTest(command=command):
                with self.assertRaisesRegex(ValueError, 'not supported for Gemini'):
                    self.run_main(command, 'gex', '--config-dir', str(self.base / 'other'))
                self.conf.write_text(f'gex|{self.cwd}|gemini|{self.base}/other\n')
                with redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(self.run_main(command, 'gex')[0], 0)
                self.assertIn('using the default account', err.getvalue())

    def test_restart_warns_for_project_registration(self):
        self.create()
        self.run_main('kill', 'gex-1')
        self.conf.write_text(f'gex|{self.cwd}|gemini|{self.base}/other\n')
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.run_main('restart', 'gex-1')[0], 0)
        self.assertIn('using the recorded account', err.getvalue())
        self.assertEqual(len(self.launched), 2)
        self.assertFalse(wk.records()['gex-1']['stopped'])

    def test_legacy_record_checks_possible_base_registration(self):
        self.create()
        self.run_main('kill', 'gex-1')
        record = wk.records()['gex-1']
        record.pop('project_name')
        wk.save(record)
        self.conf.write_text(f'gex|{self.cwd}|gemini|{self.base}/other\n')
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.run_main('restart', 'gex-1')[0], 0)
        self.assertIn('using the recorded account', err.getvalue())
        self.assertEqual(len(self.launched), 2)

    def test_auto_maps_to_yolo_and_suffix_numbering(self):
        with patch.object(wk.codex, 'create_auto_worktree', return_value=str(self.cwd)):
            self.run_main('new', 'gex', '--suffix', 'cc', '--auto')
        self.assertEqual(wk.records()['gex-1_cc']['approval_mode'], 'yolo')
        self.run_main('new', 'gex')
        self.assertIn('gex-2', wk.records())

    def test_restart_keeps_yolo_only_in_a_dedicated_worktree(self):
        for args in (('init', '-q'), ('config', 'user.name', 'Test'),
                     ('config', 'user.email', 'test@example.invalid'),
                     ('commit', '--allow-empty', '-qm', 'initial')):
            subprocess.run(['git', '-C', str(self.cwd), *args], check=True, capture_output=True)
        self.run_main('new', 'gex', '--auto')
        record = wk.records()['gex-1']
        for cwd, expected in ((record['cwd'], 'yolo'), (str(self.cwd), 'default')):
            with self.subTest(cwd=cwd):
                self.windows.clear()
                wk.save(dict(record, cwd=cwd))
                with redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(self.run_main('restart', 'gex-1')[0], 0)
                self.assertEqual(self.launched[-1][3], expected)
                self.assertEqual('WARNING' in err.getvalue(), expected == 'default')

    def test_auto_checkout_does_not_hold_the_allocation_lock(self):
        def checkout(cwd, validate=None):
            self.assertEqual(self.run_main('new', 'second', '--agent', 'gemini', str(self.cwd))[0], 0)
            return cwd
        with patch.object(wk.codex, 'create_auto_worktree', side_effect=checkout):
            self.assertEqual(self.run_main('new', 'gex', '--auto')[0], 0)
        self.assertEqual(set(wk.records()), {'gex-1', 'second-1'})

    def test_auto_rejection_does_not_create_worktree(self):
        self.create()
        with patch.object(wk.codex, 'create_auto_worktree') as checkout:
            with self.assertRaises(ValueError):
                self.run_main('new', 'gex-1', '--exact-name', '--auto')
            checkout.assert_not_called()
        with patch.object(wk.codex, 'create_auto_worktree') as checkout:
            with patch.object(wk.codex, 'Admission', side_effect=ValueError('limit')):
                with self.assertRaisesRegex(ValueError, 'limit'):
                    self.run_main('new', 'gex', '--auto')
            checkout.assert_not_called()

    def test_default_claude_and_codex_pass_through(self):
        self.assertEqual(self.run_main('new', 'claude-example')[0], wk.PASS)
        self.assertEqual(self.run_main('new', 'other', '--agent', 'codex')[0], wk.PASS)
        self.assertEqual(self.launched, [])

    def test_explicit_gemini_overrides_claude(self):
        self.assertEqual(self.run_main('new', 'claude-example', '--agent', 'gemini')[0], 0)
        self.assertIn('claude-example-1', wk.records())

    def test_invalid_agent_and_unsupported_options(self):
        with self.assertRaisesRegex(ValueError, 'agent must be claude, codex, gemini or agy'):
            self.run_main('new', 'gex', '--agent', 'typo')
        for flag in (['--continue'], ['--fork'], ['--sandbox', 'read-only']):
            with self.assertRaises(ValueError):
                self.run_main('new', 'gex', *flag)

    def test_name_collisions_with_codex_ledger_and_claude_names(self):
        (self.base / 'codex').mkdir()
        (self.base / 'codex' / 'gex-1.json').write_text(
            '{"agent": "codex", "name": "gex-1", "thread_id": "t", "cwd": "/", "sandbox": "workspace-write", "stopped": false}')
        self.run_main('new', 'gex')
        self.assertIn('gex-2', wk.records())  # Codex の gex-1 を避ける
        with self.assertRaisesRegex(ValueError, 'registered to Gemini'):
            self.run_main('new', 'gex-2', '--agent', 'claude')

    def test_resume_requires_uuid_and_is_not_bound_twice(self):
        with self.assertRaises(ValueError):
            self.run_main('new', 'gex', '--resume', 'not-a-uuid')
        sid = '11111111-2222-3333-4444-555555555555'
        self.run_main('new', 'gex', '--resume', sid)
        self.assertEqual(self.launched[-1][1:3], (sid, True))
        with self.assertRaisesRegex(ValueError, 'already bound'):
            self.run_main('new', 'gex', '--resume', sid)

    def test_kill_keeps_binding_and_restart_resumes_same_session(self):
        record = self.create()
        code, out = self.run_main('kill', 'gex-1')
        self.assertIn('stopped gex-1', out)
        stored = wk.records()['gex-1']
        self.assertTrue(stored['stopped'])
        self.assertEqual(stored['session_id'], record['session_id'])
        self.assertNotIn('gex-1', self.windows)
        with self.assertRaisesRegex(ValueError, 'stopped'):
            self.run_main('cmd', 'gex-1', 'hi', '--wait', '0')
        self.run_main('restart', 'gex-1')
        self.assertEqual(self.launched[-1], ('gex-1', record['session_id'], True, 'default'))
        self.assertFalse(wk.records()['gex-1']['stopped'])
        with self.assertRaisesRegex(ValueError, 'running'):
            self.run_main('restart', 'gex-1')

    def test_cmd_sends_when_idle_and_refuses_when_busy_or_slash(self):
        self.create()
        code, out = self.run_main('cmd', 'gex-1', 'hello', '--wait', '0')
        self.assertIn('SENT gex-1', out)
        self.assertEqual(self.sent, [('gex-1', 'hello')])
        self.state['gex-1'] = 'busy'
        with self.assertRaisesRegex(ValueError, 'busy'):
            self.run_main('cmd', 'gex-1', 'again', '--wait', '0')
        self.state['gex-1'] = 'idle'
        with self.assertRaisesRegex(ValueError, 'slash'):
            self.run_main('cmd', 'gex-1', '/quit')
        with self.assertRaisesRegex(ValueError, 'empty'):
            self.run_main('cmd', 'gex-1', '  ')
        self.assertEqual(len(self.sent), 1)

    def test_sessions_capture_and_unsupported(self):
        record = self.create()
        out = self.run_main('sessions', 'gex-1')[1]
        self.assertEqual(out.strip().split('\t'), ['gex-1', 'gemini', record['session_id'], record['cwd']])
        self.assertIn('answer', self.run_main('capture', 'gex-1')[1])
        for command in ('url', 'archive', 'usage', 'mobile'):
            with self.assertRaisesRegex(ValueError, 'not supported'):
                self.run_main(command, 'gex-1')
        with self.assertRaisesRegex(ValueError, 'Claude-only'):
            self.run_main('sid', 'recover', 'gex-1')

    def test_status_rows_and_ls_include_gemini(self):
        self.create()
        self.state['gex-1'] = 'busy'
        row = wk.status_record(wk.records()['gex-1'])
        self.assertEqual((row['agent'], row['state'], row['work_active']), ('gemini', 'busy', True))
        self.assertEqual(row['command_gate']['decision'], 'refuse')
        self.state['gex-1'] = 'idle'
        self.assertEqual(wk.status_record(wk.records()['gex-1'])['command_gate']['decision'], 'allow')
        self.windows.clear()  # 台帳は稼働中なのに窓が無い = 要注意
        row = wk.status_record(wk.records()['gex-1'])
        self.assertEqual(row['state'], 'stopped')
        self.assertTrue(row['attention_required'])

        class Done:
            returncode, stdout, stderr = 0, 'wk-other\tclaude\n', ''
        with patch.object(wk, 'shell', return_value=Done):
            self.windows.add('gex-1')
            out = self.run_main('ls')[1]
        self.assertIn('wk-other', out)
        self.assertIn('wkg-gex-1\t(gemini: idle)', out)

    def test_killall_stops_gemini_then_continues_with_other_agents(self):
        self.create()

        class Done:
            returncode = 0
        with patch.object(wk, 'shell', return_value=Done) as shell:
            self.run_main('killall')
        self.assertTrue(wk.records()['gex-1']['stopped'])
        shell.assert_called_once_with(['killall'], capture=False)

    def test_skip_env_and_help_pass_through(self):
        self.create()
        with patch.dict(os.environ, {'WK_SKIP_GEMINI': '1'}):
            self.assertEqual(self.run_main('kill', 'gex-1')[0], wk.PASS)
        self.assertEqual(self.run_main('kill', 'gex-1', '--help')[0], wk.PASS)
        self.assertEqual(self.run_main('kill', 'unknown')[0], wk.PASS)

    def test_claude_allocator_reserves_gemini_names(self):
        self.create()
        result = subprocess.run(['bash', '-c',
            '. "$1"; PFX=wk-; LEGACY_PFX=rc-; SCREEN=/usr/bin/true; wk_allocate_name gex',
            'test', str(ROOT / 'bin/wk-common.sh')],
            env=dict(os.environ, WK_GEMINI_STATE_DIR=str(self.base / 'gemini')), text=True, capture_output=True)
        self.assertEqual(result.stdout.strip(), 'gex-2')

    def test_codex_names_avoid_gemini_ledger(self):
        self.create()
        self.assertIn('gex-1', wk.codex.gemini_names())

    def test_shell_entrypoint_rejects_unknown_agent_with_gemini_in_message(self):
        result = subprocess.run([str(ROOT / 'bin/wk'), 'new', 'ex', '--agent', 'typo'],
                                text=True, capture_output=True,
                                env=dict(os.environ, WK_GEMINI_STATE_DIR=str(self.base / 'gemini')))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('claude, codex, gemini or agy', result.stderr)

    def test_last_reply_extracts_final_answer(self):
        text = ' > q\n✦ first\n > q2\n✦ second line\n  more\n────\n > Type your message\n'
        self.assertEqual(wk.last_reply(text), '✦ second line\n  more')


class QuitWindowTests(unittest.TestCase):
    """screen を閉じても残る gemini 本体(親が 1 になった孤児)を終了させる。"""

    def test_gemini_bin_prefers_local_bin_then_path(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        with patch.dict(os.environ, {'WK_GEMINI_BIN': '', 'HOME': str(home)}), \
             patch.object(wk.shutil, 'which', return_value='/opt/homebrew/bin/gemini'):
            self.assertEqual(wk.gemini_bin(), '/opt/homebrew/bin/gemini')
            local = home / '.local/bin/gemini'
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_text('#!/bin/sh\n'); local.chmod(0o755)
            self.assertEqual(wk.gemini_bin(), str(local))
        with patch.dict(os.environ, {'WK_GEMINI_BIN': '/custom/gemini'}):
            self.assertEqual(wk.gemini_bin(), '/custom/gemini')

    def test_quit_window_ends_processes_that_outlive_the_window(self):
        name = 'orphan-ut-1'
        # screen 窓に見える親(argv0 を偽装)と、その配下で SIGHUP を無視する子
        root = subprocess.Popen(['bash', '-c', 'exec -a "SCREEN -dmS wkg-%s x" bash -c "trap \'\' HUP; sleep 300 & wait"' % name])
        self.addCleanup(lambda: root.poll() is None and root.kill())
        deadline = time.monotonic() + 5
        pids = []
        while time.monotonic() < deadline and len(pids) < 2:
            pids = wk.window_pids(name); time.sleep(.1)
        self.assertGreaterEqual(len(pids), 2, pids)
        with patch.object(wk, 'screen_bin', return_value='/usr/bin/true'), patch.object(wk, 'QUIT_GRACE', 0.5):
            wk.quit_window(name)
        time.sleep(.3)
        root.wait(timeout=5)
        self.assertEqual([p for p in pids if wk.pid_alive(p) and subprocess.run(['ps', '-o', 'stat=', '-p', str(p)], capture_output=True, text=True).stdout.strip()[:1] != 'Z'], [])

    def test_window_pids_survives_non_utf8_process_arguments(self):
        # ps に UTF-8 でない引数のプロセスが 1 つでもあると、厳密なデコードで Gemini の終了が失敗していた。
        proc = subprocess.Popen(['sleep', '30', b'\xff\xfe'])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.terminate)
        time.sleep(.2)
        with patch.object(wk, 'screen_bin', return_value='/usr/bin/true'):
            self.assertEqual(wk.window_pids('no-such-window'), [])


if __name__ == '__main__': unittest.main()

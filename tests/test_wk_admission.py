"""Admission limits, durable ancestry, and launch context propagation."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
import fcntl

ROOT = Path(__file__).resolve().parents[1]
ADMISSION = ROOT / 'bin/sc-admission.py'

class AdmissionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='ad-', dir=os.environ.get('TMPDIR'))
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.screen = self.home / 'screen'
        self.screen.write_text('#!/bin/sh\ncat "$HOME/screens" 2>/dev/null || :\n')
        self.screen.chmod(0o700)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('WK_', 'CLAUDE_')) and k != 'STY'}
        self.env.update(HOME=str(self.home), WK_SCREEN=str(self.screen), WK_SESSION_NAME='parent', WK_AGENT='claude', WK_DEPTH='1', WK_ROOT='root')
        self.base = self.home / '.local/share/wk-spawn'

    def run_admission(self, *args, env=None):
        return subprocess.run(['python3', str(ADMISSION), *args], env=env or self.env, capture_output=True, text=True)

    def reserve(self, name):
        return self.run_admission('reserve', '--name', name, '--owner', str(os.getpid()))

    def fields(self, out):
        return dict(line.split('=', 1) for line in out.splitlines())

    def test_rename_preserves_active_limit_for_same_root(self):
        self.screen.write_text('''#!/bin/bash
case "$1" in
  -ls) cat "$HOME/screens" ;;
  -S) printf '%s.%s (Detached)\n' "${2%%.*}" "$5" > "$HOME/screens" ;;
esac
''')
        admission_base = self.home / 'admission'
        self.env.update(SC_MAX_ACTIVE='1', SC_MAX_ACTIVE_GLOBAL='0', SC_MAX_DEPTH='0',
                        SC_CONF_FILE=str(self.home / 'sc.conf'), WK_SKIP_CODEX='1', WK_SKIP_GEMINI='1',
                        WK_SCRATCH_CLEANUP='0', WK_SPAWN_BASE=str(admission_base), WK_TMP_DIR=str(self.home / 'scratch'))
        tree = admission_base / 'tree.json'
        first = self.reserve('child')
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        (self.home / 'screens').write_text(f'{os.getpid()}.wk-child (Detached)\n')
        token = self.fields(first.stdout)['WK_ADMISSION_TOKEN']
        committed = self.run_admission('commit', '--token', token)
        self.assertEqual(committed.returncode, 0, committed.stdout + committed.stderr)
        record = json.loads(tree.read_text())['child']
        self.assertEqual(record['screen_pid'], os.getpid())
        self.assertEqual(self.reserve('sibling').returncode, 3)

        renamed = subprocess.run(['bash', str(ROOT / 'bin/sc'), 'rename', 'child', 'child.renamed'],
                                 env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(renamed.returncode, 0, renamed.stdout + renamed.stderr)
        self.assertIn(f'{os.getpid()}.wk-child.renamed ', (self.home / 'screens').read_text())
        sibling = self.reserve('sibling')
        self.assertEqual(sibling.returncode, 3, sibling.stdout + sibling.stderr)
        self.assertIn('active 1/1 root=root', sibling.stdout)
        self.assertEqual(json.loads(tree.read_text()), {'child.renamed': record})

    def test_review_gemini_restart_does_not_reuse_uncertain_screen_slot(self):
        self.base.mkdir(parents=True)
        row = dict(parent='parent', root='root', depth=2, agent='gemini')
        (self.base / 'tree.json').write_text(json.dumps({'child': row}))
        native = self.base / 'gemini'; native.mkdir()
        (native / 'child.json').write_text(json.dumps({'stopped': False}))
        self.env.update(WK_RESTART_NAME='child', SC_MAX_ACTIVE='1')
        result = self.run_admission('reserve', '--name', 'child', '--agent', 'gemini', '--owner', str(os.getpid()))
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)

    def test_review_restart_reservation_and_binding_count_once(self):
        self.base.mkdir(parents=True)
        row = dict(parent='parent', root='root', depth=2, agent='codex')
        (self.base / 'tree.json').write_text(json.dumps({'child': row}))
        native = self.base / 'codex'; native.mkdir()
        (native / 'child.json').write_text(json.dumps({'stopped': False}))
        self.env.update(WK_RESTART_NAME='child', SC_MAX_ACTIVE='2', SC_MAX_ACTIVE_GLOBAL='2')
        result = self.run_admission('reserve', '--name', 'child', '--agent', 'codex', '--owner', str(os.getpid()))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.env.pop('WK_RESTART_NAME')
        self.assertEqual(self.reserve('other').returncode, 0)
        self.assertEqual(self.reserve('third').returncode, 3)

    def test_review_stopped_restart_cannot_borrow_identical_sibling_slot(self):
        self.base.mkdir(parents=True)
        row = dict(parent='parent', root='root', depth=2, agent='codex')
        (self.base / 'tree.json').write_text(json.dumps({'child': row, 'sibling': row}))
        native = self.base / 'codex'; native.mkdir()
        (native / 'child.json').write_text(json.dumps({'stopped': True}))
        (native / 'sibling.json').write_text(json.dumps({'stopped': False}))
        self.env.update(WK_RESTART_NAME='child', SC_MAX_ACTIVE='1')
        result = self.run_admission('reserve', '--name', 'child', '--agent', 'codex', '--owner', str(os.getpid()))
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)

    def test_review_reclaim_refuses_gemini_screen(self):
        self.base.mkdir(parents=True)
        (self.base / 'tree.json').write_text(json.dumps({'child': dict(parent='', root='root', depth=1, agent='gemini', unverified=True)}))
        (self.home / 'screens').write_text(f'{os.getpid()}.wkg-child (Detached)\n')
        result = self.run_admission('reclaim', '--name', 'child', '--confirmed-stopped')
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(json.loads((self.base / 'tree.json').read_text())['child']['unverified'])
        (self.home / 'screens').write_text('99999999.wkg-child (Remote or dead)\n')
        self.assertNotEqual(self.run_admission('reclaim', '--name', 'child', '--confirmed-stopped').returncode, 0)

    def test_review_config_limits_and_state_dirs_reach_both_native_routes(self):
        conf = self.home / 'sc.conf'
        gemini = self.home / 'g'; gemini.mkdir()
        codex = self.home / 'c'; codex.mkdir()
        conf.write_text(f'SC_MAX_DEPTH=1\nSC_MAX_ACTIVE_GLOBAL=1\nWK_GEMINI_STATE_DIR="{gemini}"\nWK_CODEX_STATE_DIR="{codex}"\n')
        env = dict(self.env, SC_CONF_FILE=str(conf), WK_SCRATCH_CLEANUP='0', WK_CODEX_BIN='/usr/bin/false', WK_GEMINI_BIN='/usr/bin/false')
        for executable in ('sc', 'sc-req'):
            for agent in ('codex', 'gemini'):
                result = subprocess.run(['bash', str(ROOT / 'bin' / executable), *(['new'] if executable == 'sc' else []), 'job', '--agent', agent, str(self.home)], env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 3, (executable, agent, result.stdout, result.stderr))
                self.assertIn('depth 2>1', result.stdout + result.stderr)
        (gemini / 'existing.json').write_text(json.dumps({'stopped': False}))
        conf.write_text(f'SC_MAX_ACTIVE_GLOBAL=1\nWK_GEMINI_STATE_DIR="{gemini}"\nWK_CODEX_STATE_DIR="{codex}"\n')
        result = subprocess.run(['bash', str(ROOT / 'bin/sc'), 'new', 'job', '--agent', 'codex', str(self.home)], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('1/1 global', result.stdout + result.stderr)

    def test_review_req_resolves_configured_screen_before_native_admission(self):
        conf = self.home / 'sc.conf'
        conf.write_text(f'WK_SCREEN="{self.screen}"\nSC_MAX_ACTIVE_GLOBAL=1\n')
        (self.home / 'screens').write_text(f'{os.getpid()}.wk-existing (Detached)\n')
        env = dict(self.env, SC_CONF_FILE=str(conf), WK_SCRATCH_CLEANUP='0', WK_CODEX_BIN='/usr/bin/false', WK_GEMINI_BIN='/usr/bin/false')
        env.pop('WK_SCREEN')
        for executable in ('sc', 'sc-req'):
            for agent in ('codex', 'gemini'):
                args = ['new'] if executable == 'sc' else []
                result = subprocess.run(['bash', str(ROOT / 'bin' / executable), *args, 'job', '--agent', agent, str(self.home)], env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 3, (executable, agent, result.stdout, result.stderr))
                self.assertIn('1/1 global', result.stdout + result.stderr)

    def test_review_empty_native_state_dirs_ignore_workspace_json(self):
        (self.home / 'package.json').write_text('{}')
        env = dict(self.env, WK_CODEX_STATE_DIR='', WK_GEMINI_STATE_DIR='',
                   WK_TMP_DIR=str(self.home / 'scratch'))
        result = subprocess.run(['bash', str(ROOT / 'bin/sc'), 'status'], cwd=self.home, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_run_unattributed_screens_only_count_globally(self):
        (self.home / 'screens').write_text(''.join(f'{os.getpid()}.wk-old{i} (Detached)\n' for i in range(35)))
        self.env.update(SC_MAX_ACTIVE='8', SC_MAX_ACTIVE_GLOBAL='0')
        for agent in ('run-claude', 'run-agy'):
            result = self.run_admission('check', '--name', 'new', '--agent', agent)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.env['SC_MAX_ACTIVE_GLOBAL'] = '35'
        result = self.run_admission('check', '--name', 'new', '--agent', 'run-claude')
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('35/35 global', result.stdout)

    def test_run_unverified_recorded_screen_counts_conservatively(self):
        self.base.mkdir(parents=True)
        (self.base / 'tree.json').write_text(json.dumps({'child': dict(parent='', root='other', depth=1, agent='agy', screen_pid=99999999, screen_start='old')}))
        (self.home / 'screens').write_text(f'{os.getpid()}.wk-child (Detached)\n')
        self.env['SC_MAX_ACTIVE'] = '1'
        result = self.run_admission('check', '--name', 'new', '--agent', 'run-claude')
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)

    def test_macos_screen_exit_one_valid_listing(self):
        self.screen.write_text(f'#!/bin/sh\nprintf "There is a screen on:\n\t{os.getpid()}.wk-child\t(Detached)\n1 Socket in /tmp.\n"\nexit 1\n')
        self.env['SC_MAX_ACTIVE_GLOBAL'] = '1'
        result = self.run_admission('check', '--name', 'new')
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('1/1 global', result.stdout)

    def test_review_shell_allocation_skips_case_variant_reservation(self):
        self.base.mkdir(parents=True)
        record = dict(name='Job-1', agent='agy', parent='parent', root='root', depth=2, owner=99999999, start='old')
        (self.base / 'reservations.json').write_text(json.dumps({'orphan': record}))
        script = '. "$1"; WK_SCRIPT_DIR="$2"; wk_allocate_name job'
        result = subprocess.check_output(['bash', '-c', script, 'test', str(ROOT / 'bin/wk-common.sh'), str(ROOT / 'bin')], env=self.env, text=True)
        self.assertEqual(result.strip(), 'job-2')

    def test_review_orphan_name_is_reserved(self):
        self.base.mkdir(parents=True)
        record = dict(name='job-1', agent='agy', parent='parent', root='root', depth=2, owner=99999999, start='old')
        (self.base / 'reservations.json').write_text(json.dumps({'orphan': record}))
        self.assertIn('job-1', self.run_admission('unverified-names').stdout.splitlines())
        self.assertNotEqual(self.reserve('job-1').returncode, 0)

    def test_review_shell_allocation_skips_orphan_without_tree(self):
        self.base.mkdir(parents=True)
        record = dict(name='job-1', agent='agy', parent='parent', root='root', depth=2, owner=99999999, start='old')
        (self.base / 'reservations.json').write_text(json.dumps({'orphan': record}))
        script = '. "$1"; WK_SCRIPT_DIR="$2"; wk_allocate_name job'
        result = subprocess.check_output(['bash', '-c', script, 'test', str(ROOT / 'bin/wk-common.sh'), str(ROOT / 'bin')], env=self.env, text=True)
        self.assertEqual(result.strip(), 'job-2')

    def test_review_reclaim_fails_on_screen_error(self):
        self.base.mkdir(parents=True)
        (self.base / 'tree.json').write_text(json.dumps({'child': dict(parent='', root='root', depth=1, agent='agy', unverified=True)}))
        self.screen.write_text('#!/bin/sh\necho invalid socket directory >&2\nexit 1\n')
        self.assertNotEqual(self.run_admission('reclaim', '--name', 'child', '--confirmed-stopped').returncode, 0)
        self.assertTrue(json.loads((self.base / 'tree.json').read_text())['child']['unverified'])

    def test_review_reclaim_bypasses_native_adapter(self):
        self.base.mkdir(parents=True)
        (self.base / 'tree.json').write_text(json.dumps({'child': dict(parent='', root='root', depth=1, agent='agy', unverified=True)}))
        native = self.base / 'gemini'; native.mkdir()
        (native / 'child.json').write_text(json.dumps({'name': 'child', 'agent': 'gemini', 'stopped': True}))
        result = subprocess.run(['bash', str(ROOT / 'bin/sc'), 'admission-reclaim', 'child', '--confirmed-stopped'], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_review_old_tree_does_not_claim_new_reservation_screen(self):
        self.base.mkdir(parents=True)
        (self.base / 'tree.json').write_text(json.dumps({'child': dict(parent='', root='root', depth=1, agent='agy', screen_pid=99999999, screen_start='old')}))
        rec = dict(name='child', agent='agy', parent='other', root='other', depth=1, owner=99999999, start='old')
        (self.base / 'reservations.json').write_text(json.dumps({'x': rec}))
        (self.home / 'screens').write_text(f'{os.getpid()}.wk-child (Detached)\n')
        self.env['WK_MAX_ACTIVE'] = '1'
        self.assertEqual(self.run_admission('check', '--name', 'other').returncode, 0)

    def test_review_changed_screen_identity_without_reservation(self):
        self.base.mkdir(parents=True)
        (self.base / 'tree.json').write_text(json.dumps({'child': dict(parent='', root='root', depth=1, agent='agy', screen_pid=99999999, screen_start='old')}))
        (self.home / 'screens').write_text(f'{os.getpid()}.wk-child (Detached)\n')
        self.env['WK_MAX_ACTIVE'] = '1'
        self.assertEqual(self.run_admission('check', '--name', 'other').returncode, 0)

    def test_screen_with_reservation_counts_recorded_root(self):
        self.base.mkdir(parents=True)
        pid_start = subprocess.check_output(['ps', '-o', 'lstart=', '-p', str(os.getpid())], env=dict(os.environ, LC_ALL='C', TZ='UTC'), text=True).strip()
        (self.base / 'tree.json').write_text(json.dumps({'child': dict(parent='', root='root', depth=1, agent='agy', screen_pid=os.getpid(), screen_start=pid_start)}))
        rec = dict(name='child', agent='agy', parent='other', root='other', depth=1, owner=os.getpid(), start='')
        rec['start'] = subprocess.check_output(['ps', '-o', 'lstart=', '-p', str(os.getpid())], text=True).strip()
        (self.base / 'reservations.json').write_text(json.dumps({'x': rec}))
        (self.home / 'screens').write_text(f'{os.getpid()}.wk-child (Detached)\n')
        self.env['WK_MAX_ACTIVE'] = '1'
        self.assertEqual(self.run_admission('check', '--name', 'other').returncode, 3)

    def test_reclaim_requires_confirmation_and_refuses_live_reservation(self):
        result = self.reserve('child')
        token = self.fields(result.stdout)['WK_ADMISSION_TOKEN']
        self.assertNotEqual(self.run_admission('reclaim', '--name', 'child').returncode, 0)
        self.assertNotEqual(self.run_admission('reclaim', '--name', 'child', '--confirmed-stopped').returncode, 0)
        self.assertEqual(self.run_admission('unverified', '--token', token).returncode, 0)
        self.assertEqual(self.run_admission('reclaim', '--name', 'child', '--confirmed-stopped').returncode, 0)
        self.env['WK_MAX_ACTIVE'] = '1'
        self.assertEqual(self.reserve('other').returncode, 0)

    def test_sc_reclaim_rejects_visible_screen_then_releases_slot(self):
        result = self.reserve('child')
        token = self.fields(result.stdout)['WK_ADMISSION_TOKEN']
        self.assertEqual(self.run_admission('unverified', '--token', token).returncode, 0)
        (self.home / 'screens').write_text(f'{os.getpid()}.wk-child (Detached)\n')
        env = dict(self.env, WK_SKIP_CODEX='1', WK_SKIP_GEMINI='1', WK_SCRATCH_CLEANUP='0')
        cmd = ['bash', str(ROOT / 'bin/sc'), 'admission-reclaim', 'child', '--confirmed-stopped']
        denied = subprocess.run(cmd, env=env, capture_output=True, text=True)
        self.assertNotEqual(denied.returncode, 0, denied.stderr)
        (self.home / 'screens').write_text('')
        allowed = subprocess.run(cmd, env=env, capture_output=True, text=True)
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.env['WK_MAX_ACTIVE'] = '1'
        self.assertEqual(self.reserve('other').returncode, 0)

    def test_reclaim_clears_dead_launcher_reservation(self):
        self.base.mkdir(parents=True)
        record = dict(name='child', agent='agy', parent='parent', root='root', depth=2, owner=99999999, start='old')
        (self.base / 'reservations.json').write_text(json.dumps({'orphan': record}))
        self.assertEqual(self.run_admission('reclaim', '--name', 'child', '--confirmed-stopped').returncode, 0)
        self.assertEqual(json.loads((self.base / 'reservations.json').read_text()), {})

    def test_allocation_skips_unverified_tree_name(self):
        self.base.mkdir(parents=True)
        (self.base / 'tree.json').write_text(json.dumps({'job-3': dict(parent='', root='root', depth=1, agent='agy', unverified=True)}))
        script = '. "$1"; WK_SCRIPT_DIR="$2"; wk_allocate_name job'
        result = subprocess.check_output(['bash', '-c', script, 'test', str(ROOT / 'bin/wk-common.sh'), str(ROOT / 'bin')], env=self.env, text=True)
        self.assertEqual(result.strip(), 'job-4')

    def test_unverified_missing_socket_counts_conservatively(self):
        result = self.reserve('child')
        token = self.fields(result.stdout)['WK_ADMISSION_TOKEN']
        self.assertEqual(self.run_admission('unverified', '--token', token).returncode, 0)
        self.env['WK_MAX_ACTIVE'] = '1'
        self.assertEqual(self.reserve('other').returncode, 3)

    def test_duplicate_screen_names_count_each_server(self):
        process = subprocess.Popen(['sleep', '30'])
        self.addCleanup(lambda: (process.terminate(), process.wait()))
        (self.home / 'screens').write_text(f'{os.getpid()}.wk-child (Detached)\n{process.pid}.wk-child (Detached)\n')
        self.env['WK_MAX_ACTIVE_GLOBAL'] = '2'
        self.assertEqual(self.reserve('other').returncode, 3)

    def test_unverified_hidden_server_and_same_name_screen_both_count(self):
        result = self.reserve('child')
        token = self.fields(result.stdout)['WK_ADMISSION_TOKEN']
        self.assertEqual(self.run_admission('unverified', '--token', token).returncode, 0)
        (self.home / 'screens').write_text(f'{os.getpid()}.wk-child (Detached)\n')
        self.env['WK_MAX_ACTIVE'] = '2'
        self.assertEqual(self.reserve('other').returncode, 3)

    def test_orphaned_reservation_still_counts_against_root(self):
        self.base.mkdir(parents=True)
        record = dict(name='child', agent='agy', parent='parent', root='root', depth=2, owner=99999999, start='old')
        (self.base / 'reservations.json').write_text(json.dumps({'orphan': record}))
        self.env['WK_MAX_ACTIVE'] = '1'
        self.assertEqual(self.reserve('other').returncode, 3)

    def test_orphan_and_same_name_screen_can_be_distinct(self):
        self.base.mkdir(parents=True)
        record = dict(name='child', agent='agy', parent='parent', root='root', depth=2, owner=99999999, start='old')
        (self.base / 'reservations.json').write_text(json.dumps({'orphan': record}))
        (self.home / 'screens').write_text(f'{os.getpid()}.wk-child (Detached)\n')
        self.env['WK_MAX_ACTIVE'] = '2'
        self.assertEqual(self.reserve('other').returncode, 3)

    def test_native_session_with_other_adapter_tree_row_counts(self):
        self.base.mkdir(parents=True)
        (self.base / 'tree.json').write_text(json.dumps({'child': dict(parent='', root='root', depth=1, agent='agy', unverified=True)}))
        native = self.base / 'gemini'; native.mkdir()
        (native / 'child.json').write_text(json.dumps({'stopped': False}))
        self.env['WK_MAX_ACTIVE_GLOBAL'] = '2'
        self.assertEqual(self.reserve('other').returncode, 3)

    def test_dead_screen_tree_row_does_not_hide_live_native_session(self):
        self.base.mkdir(parents=True)
        (self.base / 'tree.json').write_text(json.dumps({'child': dict(parent='', root='root', depth=1, agent='agy')}))
        native = self.base / 'gemini'; native.mkdir()
        (native / 'child.json').write_text(json.dumps({'stopped': False}))
        self.env['WK_MAX_ACTIVE_GLOBAL'] = '1'
        self.assertEqual(self.reserve('other').returncode, 3)

    def test_unverified_record_cannot_be_overwritten_by_new_launch(self):
        result = self.reserve('child')
        token = self.fields(result.stdout)['WK_ADMISSION_TOKEN']
        self.assertEqual(self.run_admission('unverified', '--token', token).returncode, 0)
        self.env.update(WK_MAX_ACTIVE='0', WK_MAX_ACTIVE_GLOBAL='0')
        self.assertNotEqual(self.reserve('child').returncode, 0)

    def test_screen_is_counted_when_tree_row_is_native(self):
        self.base.mkdir(parents=True)
        (self.base / 'tree.json').write_text(json.dumps({'child': dict(parent='', root='root', depth=1, agent='gemini')}))
        native = self.base / 'gemini'; native.mkdir()
        (native / 'child.json').write_text(json.dumps({'stopped': False}))
        (self.home / 'screens').write_text(f'{os.getpid()}.wk-child (Detached)\n')
        self.env['WK_MAX_ACTIVE_GLOBAL'] = '2'
        self.assertEqual(self.reserve('other').returncode, 3)

    def test_reservation_does_not_hide_same_name_native_tree_row(self):
        self.base.mkdir(parents=True)
        (self.base / 'tree.json').write_text(json.dumps({'child': dict(parent='', root='root', depth=1, agent='gemini')}))
        native = self.base / 'gemini'; native.mkdir()
        (native / 'child.json').write_text(json.dumps({'stopped': False}))
        result = self.reserve('child')
        self.assertEqual(result.returncode, 0)
        self.env['WK_MAX_ACTIVE_GLOBAL'] = '2'
        self.assertEqual(self.reserve('other').returncode, 3)

    def test_unverified_record_remains_counted_when_socket_disappears(self):
        result = self.reserve('child')
        self.assertEqual(result.returncode, 0)
        token = self.fields(result.stdout)["WK_ADMISSION_TOKEN"]
        self.assertEqual(self.run_admission('unverified', '--token', token).returncode, 0)
        record = json.loads((self.base / 'tree.json').read_text())['child']
        self.assertTrue(record['unverified'])
        self.env['WK_MAX_ACTIVE'] = '1'
        self.screen.write_text(f'#!/bin/sh\nprintf "{os.getpid()}.wk-child (Detached)\\n"\n')
        self.assertEqual(self.reserve('other').returncode, 3)
        self.screen.write_text('#!/bin/sh\nexit 0\n')
        self.assertEqual(self.reserve('other').returncode, 3)

    def test_concurrent_reservations_are_atomic_and_released(self):
        self.env['WK_MAX_ACTIVE'] = '3'
        processes = [subprocess.Popen(['python3', str(ADMISSION), 'reserve', '--name', f'child-{i}', '--owner', str(os.getpid())], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(12)]
        results = []
        for p in processes:
            out, err = p.communicate()
            results.append((p.returncode, out, err))
        self.assertEqual(sum(code == 0 for code, _, _ in results), 3, results)
        self.assertTrue(all(code in (0, 3) for code, _, _ in results), results)
        token = self.fields(next(out for code, out, _ in results if code == 0))['WK_ADMISSION_TOKEN']
        self.assertEqual(self.run_admission('release', '--token', token).returncode, 0)
        self.assertEqual(self.reserve('extra').returncode, 0)

    def test_tree_depth_screen_liveness_and_root_limit(self):
        first = self.reserve('child')
        self.assertEqual(first.returncode, 0, first.stderr)
        token = self.fields(first.stdout)['WK_ADMISSION_TOKEN']
        self.assertEqual(self.run_admission('commit', '--token', token).returncode, 0)
        (self.home / 'screens').write_text(f'{os.getpid()}.wk-child (Detached)\n')
        self.env.update(WK_SESSION_NAME='child', WK_DEPTH='0', WK_ROOT='forged', WK_MAX_DEPTH='2')
        result = self.reserve('grandchild')
        self.assertEqual(result.returncode, 3)
        self.assertIn('depth 3>2', result.stdout)
        self.env.update(WK_MAX_DEPTH='0', WK_MAX_ACTIVE='1')
        result = self.reserve('grandchild')
        self.assertEqual(result.returncode, 3)
        self.assertIn('root=root', result.stdout)
        (self.home / 'screens').write_text('')
        self.assertEqual(self.reserve('grandchild').returncode, 0)

    def test_context_precedence_and_request_file(self):
        self.env.update(STY='123.wk-other', CLAUDE_CODE_SESSION_ID='sid')
        context = json.loads(self.run_admission('context').stdout)
        self.assertEqual(context['parent'], 'parent')
        requests = self.base / 'requests'
        requests.mkdir(parents=True)
        context_file = requests / 'req-1.ctx'
        self.assertEqual(self.run_admission('context', '--file', str(context_file)).returncode, 0)
        self.assertEqual(context_file.stat().st_mode & 0o777, 0o600)
        daemon_env = self.env.copy()
        for k in ('WK_SESSION_NAME', 'WK_AGENT', 'WK_DEPTH', 'WK_ROOT', 'STY', 'CLAUDE_CODE_SESSION_ID'): daemon_env.pop(k, None)
        daemon_env['WK_SPAWN_REQUEST_ID'] = 'req-1'
        result = self.run_admission('reserve', '--name', 'child', '--owner', str(os.getpid()), env=daemon_env)
        self.assertEqual(result.returncode, 0, result.stderr)
        fields = self.fields(result.stdout)
        self.assertEqual(shlex.split(fields['WK_CHILD_ROOT'])[0], 'root')
        self.assertEqual(fields['WK_CHILD_DEPTH'], '2')
        self.assertEqual(shlex.split(fields['WK_CONTEXT_PARENT_SID'])[0], 'sid')

    def test_guard_dead_native_launcher_reservation_remains_counted(self):
        owner = subprocess.Popen(['/bin/sleep', '30'])
        try:
            result = self.run_admission('reserve', '--name', 'child', '--agent', 'gemini',
                                        '--owner', str(owner.pid))
            self.assertEqual(result.returncode, 0, result.stderr)
        finally:
            owner.terminate()
            owner.wait()
        self.env['WK_MAX_ACTIVE'] = '1'
        self.assertEqual(self.reserve('other').returncode, 3)
        self.assertEqual(self.run_admission('reclaim', '--name', 'child',
                                            '--confirmed-stopped').returncode, 0)
        self.assertEqual(self.reserve('other').returncode, 0)

    def test_global_limit_includes_existing_native_sessions(self):
        native = self.base / 'codex'
        native.mkdir(parents=True)
        (native / 'existing.json').write_text(json.dumps({'stopped': False}))
        self.env['WK_MAX_ACTIVE_GLOBAL'] = '1'
        result = self.reserve('child')
        self.assertEqual(result.returncode, 3)
        self.assertIn('active 1/1 global', result.stdout)
        (native / 'existing.json').write_text(json.dumps({'stopped': True}))
        self.assertEqual(self.reserve('child').returncode, 0)

    def test_reservation_and_same_name_screen_count_conservatively(self):
        self.env['WK_MAX_ACTIVE_GLOBAL'] = '2'
        self.assertEqual(self.reserve('child').returncode, 0)
        (self.home / 'screens').write_text(f'{os.getpid()}.wk-child (Detached)\n')
        self.assertEqual(self.reserve('other').returncode, 3)

    def test_global_limit_counts_preexisting_screen(self):
        (self.home / 'screens').write_text(f'{os.getpid()}.wk-existing (Detached)\n')
        self.env['WK_MAX_ACTIVE_GLOBAL'] = '1'
        result = self.reserve('child')
        self.assertEqual(result.returncode, 3)
        self.assertIn('active 1/1 global', result.stdout)

    def test_screen_and_top_level_claude_caller_detection(self):
        for key in ('WK_SESSION_NAME', 'WK_AGENT', 'WK_DEPTH', 'WK_ROOT'):
            self.env.pop(key, None)
        self.env.update(STY='42.wk-parent', CLAUDE_CODE_SESSION_ID='sid')
        self.assertEqual(json.loads(self.run_admission('context').stdout)['parent'], 'parent')
        self.env.pop('STY')
        self.assertEqual(json.loads(self.run_admission('context').stdout)['parent'], 'sid')
        self.env.pop('CLAUDE_CODE_SESSION_ID')
        self.assertEqual(json.loads(self.run_admission('context').stdout)['parent'], '')

    def test_stale_owner_and_zero_limits(self):
        self.env.update(WK_MAX_ACTIVE='0', WK_MAX_ACTIVE_GLOBAL='0', WK_MAX_DEPTH='0', WK_DEPTH='99')
        self.base.mkdir(parents=True)
        (self.base / 'reservations.json').write_text(json.dumps({'stale': {'owner': 99999999, 'start': 'old'}}))
        result = self.reserve('child')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('stale', json.loads((self.base / 'reservations.json').read_text()))

    def test_restart_preserves_record_at_depth_limit(self):
        self.base.mkdir(parents=True)
        (self.base / 'tree.json').write_text(json.dumps({'child': {'parent': 'parent', 'depth': 3, 'root': 'root', 'agent': 'claude'}}))
        self.env.update(WK_RESTART_NAME='child', WK_DEPTH='3')
        result = self.reserve('child')
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(self.fields(result.stdout)['WK_CHILD_DEPTH'], '3')
        self.assertEqual(shlex.split(self.fields(result.stdout)['WK_CHILD_ROOT'])[0], 'root')

    def test_shell_context_uses_launcher_limits(self):
        requests = self.base / 'requests'; requests.mkdir(parents=True)
        ctx = requests / 'r.ctx'
        env = dict(self.env, WK_SCRIPT_DIR=str(ROOT / 'bin'))
        env.pop('WK_MAX_ACTIVE_GLOBAL', None)
        shell = '. "$WK_SCRIPT_DIR/wk-common.sh"; wk_caller_context --file "$1"'
        result = subprocess.run(['/bin/bash', '-c', shell, 'test', str(ctx)], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        native = self.base / 'codex'; native.mkdir()
        (native / 'existing.json').write_text(json.dumps({'stopped': False}))
        env.update(WK_SPAWN_REQUEST_ID='r', WK_MAX_ACTIVE_GLOBAL='1')
        result = self.run_admission('reserve', '--name', 'child', '--owner', str(os.getpid()), env=env)
        self.assertEqual(result.returncode, 3, result.stderr + result.stdout)
        self.assertNotIn('limits', json.loads(ctx.read_text()))

    def test_old_context_limits_do_not_override_launcher(self):
        requests = self.base / 'requests'; requests.mkdir(parents=True)
        context = json.loads(self.run_admission('context').stdout)
        context['limits'] = {'WK_MAX_DEPTH': '7'}
        (requests / 'r.ctx').write_text(json.dumps(context))
        env = dict(self.env, WK_SPAWN_REQUEST_ID='r', WK_MAX_DEPTH='1')
        self.assertEqual(self.run_admission('check', '--name', 'child', env=env).returncode, 3)

    def test_unknown_socket_only_counts_if_relevant(self):
        self.base.mkdir(parents=True)
        (self.base / 'tree.json').write_text(json.dumps({'other': {'parent': '', 'root': 'other', 'depth': 1, 'agent': 'claude'}}))
        (self.home / 'screens').write_text(f'{os.getpid()}.wk-other (Remote or dead)\n')
        self.env.update(WK_MAX_ACTIVE='1', WK_MAX_ACTIVE_GLOBAL='0')
        self.assertEqual(self.reserve('child').returncode, 0)
        self.env['WK_ROOT'] = 'other'
        self.assertEqual(self.run_admission('check', '--name', 'second').returncode, 3)
        self.env.update(WK_ROOT='root', WK_MAX_ACTIVE_GLOBAL='1')
        self.assertEqual(self.run_admission('check', '--name', 'third').returncode, 3)

    def test_legacy_missing_context_and_promised_missing_context(self):
        env = dict(self.env, WK_SPAWN_REQUEST_ID='legacy')
        self.assertEqual(self.run_admission('check', '--name', 'child', env=env).returncode, 0)
        env['WK_SPAWN_CONTEXT_FILE'] = str(self.base / 'requests/legacy.ctx')
        result = self.run_admission('check', '--name', 'child', env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn('request context missing', result.stderr)
        env.pop('WK_SPAWN_CONTEXT_FILE')
        env['WK_SPAWN_REQUEST_ID'] = 'req-ctx1-123-456'
        result = self.run_admission('check', '--name', 'child', env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn('request context missing', result.stderr)

    def test_liveness_scan_batches_ps(self):
        bindir = self.home / 'bin'; bindir.mkdir()
        ps = bindir / 'ps'
        real_ps = shlex.quote(os.environ.get('WK_VERIFY_PS') or '/bin/ps')
        ps.write_text(f'#!/bin/sh\necho call >> "$HOME/ps-calls"\nexec {real_ps} "$@"\n')
        ps.chmod(0o700)
        self.env.update(PATH=str(bindir) + ':' + os.environ['PATH'], WK_MAX_ACTIVE_GLOBAL='0')
        self.base.mkdir(parents=True)
        (self.base / 'tree.json').write_text(json.dumps({'known': {'parent': '', 'root': 'root', 'depth': 1, 'agent': 'claude'}}))
        (self.home / 'screens').write_text(''.join(f'{os.getpid()}.wk-s{i} (Detached)\n' for i in range(200)))
        result = self.run_admission('check', '--name', 'child')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = (self.home / 'ps-calls').read_text().splitlines() if (self.home / 'ps-calls').exists() else []
        self.assertLessEqual(len(calls), 2, len(calls))

    def test_restart_rejects_malformed_inherited_parent_and_root(self):
        self.base.mkdir(parents=True)
        self.env['WK_RESTART_NAME'] = 'child'
        for field in ('parent', 'root'):
            record = {'parent': 'parent', 'root': 'root', 'depth': 2, 'agent': 'claude'}
            record[field] = None
            (self.base / 'tree.json').write_text(json.dumps({'child': record}))
            result = self.reserve('child')
            self.assertEqual(result.returncode, 1, field)
            self.assertFalse((self.base / 'reservations.json').exists())

    def test_managed_live_legacy_and_dead_screens(self):
        self.env['WK_MAX_ACTIVE_GLOBAL'] = '1'
        (self.home / 'screens').write_text(f'{os.getpid()}.rc-old (Detached)\n')
        self.assertEqual(self.reserve('child').returncode, 3)
        (self.home / 'screens').write_text('99999999.wk-dead (Remote or dead)\n')
        self.assertEqual(self.reserve('child').returncode, 0)

    def test_bad_ledgers_and_lock_timeout_fail_cleanly(self):
        self.base.mkdir(parents=True)
        (self.base / 'reservations.json').write_text('{"bad": 1}')
        result = self.reserve('child')
        self.assertEqual(result.returncode, 1); self.assertNotIn('Traceback', result.stderr)
        (self.base / 'reservations.json').write_text('{}')
        (self.base / 'tree.json').write_text('{"parent": {"depth": "bad"}}')
        result = self.reserve('child')
        self.assertEqual(result.returncode, 1); self.assertNotIn('Traceback', result.stderr)
        with (self.base / 'admission.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = subprocess.run(['python3', str(ADMISSION), 'check', '--name', 'x'], env=self.env, capture_output=True, text=True, timeout=8)
        self.assertEqual(result.returncode, 1); self.assertIn('lock', result.stderr)

    def test_screen_listing_timeout_fails_closed(self):
        self.screen.write_text('#!/bin/sh\nsleep 20\n')
        self.env['WK_MAX_ACTIVE_GLOBAL'] = '1'
        result = subprocess.run(['python3', str(ADMISSION), 'check', '--name', 'x'], env=self.env, capture_output=True, text=True, timeout=8)
        self.assertEqual(result.returncode, 1)
        self.assertIn('screen listing timed out', result.stderr)

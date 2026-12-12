"""Hub names and compatibility with existing installations."""
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]

class HubCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='sc-', dir=os.environ.get('TMPDIR'))
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('WK_', 'SC_', 'CLAUDE_'))}
        self.env.update(HOME=str(self.home), USER='test', WK_SCRATCH_CLEANUP='0')
        fakebin = self.home / 'default-fakebin'; fakebin.mkdir()
        fake = fakebin / 'launchctl'; fake.write_text('#!/bin/sh\nexit 1\n'); fake.chmod(0o700)
        self.env['PATH'] = str(fakebin) + os.pathsep + self.env['PATH']

    def test_entrypoints_and_legacy_aliases(self):
        for old, new in [('wk', 'sc'), ('wk-req', 'sc-req'), ('wk-spawn', 'sc-spawn'), ('wk-spawner.sh', 'sc-spawner.sh'), ('wk-admission.py', 'sc-admission.py')]:
            self.assertEqual(os.readlink(ROOT / 'bin' / old), new)
            self.assertFalse((ROOT / 'bin' / new).is_symlink())
        for exe in ['sc', 'wk', 'sc-req', 'wk-req']:
            r = subprocess.run([str(ROOT / 'bin' / exe), '--help'], env=self.env, capture_output=True, text=True)
            self.assertIn('sc', r.stdout + r.stderr)

    def test_config_ignores_legacy_and_reads_sc(self):
        old = self.home / '.config' / 'wk' / 'wk.conf'; old.parent.mkdir(parents=True)
        new = self.home / '.config/sc/sc.conf'; new.parent.mkdir(parents=True, exist_ok=True)
        old.write_text('SC_TEST_VALUE=old\n')
        script = '. "$1"; wk_load_hub_config; printf "%s" "${SC_TEST_VALUE:-unset}"'
        def read():
            return subprocess.check_output(['bash', '-c', script, 'bash', str(ROOT / 'bin/wk-common.sh')], env=self.env, text=True)
        self.assertEqual(read(), 'unset')
        new.write_text('SC_TEST_VALUE=new\n')
        self.assertEqual(read(), 'new')
        self.assertEqual(old.read_text(), 'SC_TEST_VALUE=old\n')
        old.unlink(); self.assertEqual(read(), 'new')

    def test_limit_old_and_new_priority(self):
        env = dict(self.env, WK_SESSION_NAME='parent', WK_AGENT='claude', WK_DEPTH='1', WK_MAX_DEPTH='1', WK_SCREEN='/usr/bin/false')
        cmd = ['python3', str(ROOT / 'bin/sc-admission.py'), 'check', '--name', 'child']
        self.assertEqual(subprocess.run(cmd, env=env, capture_output=True).returncode, 3)
        env['SC_MAX_DEPTH'] = '3'
        self.assertEqual(subprocess.run(cmd, env=env, capture_output=True).returncode, 0)
        env['SC_MAX_DEPTH'] = '1'; env['WK_MAX_DEPTH'] = '3'
        self.assertEqual(subprocess.run(cmd, env=env, capture_output=True).returncode, 3)

    def test_all_limits_prefer_sc_and_accept_wk(self):
        script = 'import runpy; m=runpy.run_path(__import__("sys").argv[1]); print(m["limit"](__import__("sys").argv[2], 9))'
        for suffix in ('DEPTH', 'ACTIVE', 'ACTIVE_GLOBAL'):
            old, new = 'WK_MAX_' + suffix, 'SC_MAX_' + suffix
            env = dict(self.env, **{old: '2'})
            cmd = ['python3', '-c', script, str(ROOT / 'bin/sc-admission.py'), new]
            self.assertEqual(subprocess.check_output(cmd, env=env, text=True).strip(), '2')
            env[new] = '5'
            self.assertEqual(subprocess.check_output(cmd, env=env, text=True).strip(), '5')

    def test_fresh_install_uses_sc_names(self):
        subprocess.run(['bash', str(ROOT / 'install.sh')], env=self.env, capture_output=True, check=True)
        self.assertTrue((self.home / '.config/sc/sc.conf').is_file())
        self.assertFalse((self.home / '.config' / 'wk' / 'wk.conf').exists())
        self.assertFalse((self.home / 'Library/LaunchAgents').exists())
        jobs = self.home / '.config/sc/launchagents'
        for name in ('sc-spawner', 'sc-archive', 'sc-stale-sweep'):
            self.assertTrue((jobs / ('com.test.' + name + '.plist')).is_file())

    def test_installer_keeps_old_config_and_job(self):
        old = self.home / '.config' / 'wk' / 'wk.conf'; old.parent.mkdir(parents=True); old.write_text('RC_NAME=legacy\n')
        jobs = self.home / 'Library/LaunchAgents'; jobs.mkdir(parents=True)
        job = jobs / 'com.test.wk-spawner.plist'; job.write_text('legacy job')
        (jobs / 'com.test.sc-spawner.plist').write_text('previous new job')
        (jobs / 'com.test.sc-spawner.plist.blocked').write_text('earlier backup')
        subprocess.run(['bash', str(ROOT / 'install.sh')], env=self.env, capture_output=True, check=True)
        self.assertEqual(job.read_text(), 'legacy job')
        self.assertEqual(old.read_text(), 'RC_NAME=legacy\n')
        self.assertTrue((self.home / '.config/sc/sc.conf').is_file())
        self.assertEqual((jobs / 'com.test.sc-spawner.plist').read_text(), 'previous new job')
        self.assertEqual((jobs / 'com.test.sc-spawner.plist.blocked').read_text(), 'earlier backup')
        self.assertFalse((jobs / 'com.test.sc-spawner.plist.blocked.1').exists())
        review = self.home / '.config/sc/launchagents'
        content = (review / 'com.test.sc-spawner.plist.new').read_text()
        self.assertIn('com.test.sc-spawner', content)
        self.assertIn('/sc-spawner.sh', content)
        job.unlink()
        subprocess.run(['bash', str(ROOT / 'install.sh')], env=self.env, capture_output=True, check=True)
        self.assertTrue((review / 'com.test.sc-spawner.plist').exists())
        subprocess.run(['bash', str(ROOT / 'install.sh'), '--link'], env=self.env, capture_output=True, check=True)
        self.assertTrue((self.home / '.local/bin/wk-spawner.sh').exists())
        self.assertTrue((self.home / '.local/bin/sc').exists())

    def test_review_installer_warns_existing_spawner_may_autoload(self):
        jobs = self.home / 'Library/LaunchAgents'; jobs.mkdir(parents=True)
        (jobs / 'com.test.wk-spawner.plist').write_text('old')
        (jobs / 'com.test.sc-spawner.plist').write_text('custom')
        result = subprocess.run(['bash', str(ROOT / 'install.sh')], env=self.env, capture_output=True, text=True, check=True)
        self.assertIn('次回ログイン', result.stdout)
        self.assertIn('手動', result.stdout)
        self.assertEqual((jobs / 'com.test.sc-spawner.plist').read_text(), 'custom')

    def test_existing_held_plist_requires_manual_restoration(self):
        jobs = self.home / 'Library/LaunchAgents'; jobs.mkdir(parents=True)
        held = jobs / 'com.test.sc-spawner.plist.blocked'; held.write_text('custom')
        result = subprocess.run(['bash', str(ROOT / 'install.sh'), '--load-agent'], env=self.env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(held.read_text(), 'custom')
        self.assertFalse((jobs / 'com.test.sc-spawner.plist').exists())
        self.assertIn('手動で復元', result.stdout)

    def test_load_agent_does_not_start_a_second_spawner(self):
        bindir = self.home / 'fakebin'; bindir.mkdir()
        launchctl = bindir / 'launchctl'
        launchctl.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$HOME/launchctl.log"\ncase "$*" in *wk-spawner*) exit 0;; *) exit 1;; esac\n')
        launchctl.chmod(0o700)
        env = dict(self.env, PATH=str(bindir) + os.pathsep + self.env['PATH'])
        result = subprocess.run(['bash', str(ROOT / 'install.sh'), '--load-agent'], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('wk-spawner', result.stdout)
        self.assertNotIn('bootstrap', (self.home / 'launchctl.log').read_text())

    def test_legacy_jobs_stage_and_block_bootstrap_in_both_domains(self):
        bindir = self.home / 'fakebin'; bindir.mkdir()
        launchctl = bindir / 'launchctl'
        launchctl.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$HOME/launchctl.log"\ncase "$*" in *"$FAKE_JOB"*) [ -n "$FAKE_JOB" ] && exit 0;; esac\nexit 1\n')
        launchctl.chmod(0o700)
        env = dict(self.env, PATH=str(bindir) + os.pathsep + self.env['PATH'])
        jobs = self.home / 'Library/LaunchAgents'; jobs.mkdir(parents=True)
        for old, new in [('wk-spawner', 'sc-spawner'), ('wk-archive', 'sc-archive'), ('wk-stale-sweep', 'sc-stale-sweep')]:
            (jobs / ('com.test.' + old + '.plist')).write_text('old')
        result = subprocess.run(['bash', str(ROOT / 'install.sh')], env=env, capture_output=True, text=True, check=True)
        for name in ('sc-spawner', 'sc-archive', 'sc-stale-sweep'):
            self.assertFalse((jobs / ('com.test.' + name + '.plist')).exists(), result.stdout)
            self.assertTrue((self.home / '.config/sc/launchagents' / ('com.test.' + name + '.plist.new')).exists())
        self.assertIn('旧', result.stdout)
        for job in ('gui/' + str(os.getuid()) + '/com.test.wk-spawner', 'system/com.test.wk-spawner', 'gui/' + str(os.getuid()) + '/com.test.wk-spawner-system', 'system/com.test.wk-spawner-system'):
            (jobs / 'com.test.wk-spawner.plist').unlink(missing_ok=True)
            (jobs / 'com.test.sc-spawner.plist').write_text('new')
            e = dict(env, FAKE_JOB=job)
            r = subprocess.run(['bash', str(ROOT / 'install.sh'), '--load-agent'], env=e, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(job.rsplit('.', 1)[-1], r.stdout)
            self.assertIn('print ' + job, (self.home / 'launchctl.log').read_text())
            self.assertNotIn('bootstrap', (self.home / 'launchctl.log').read_text())

    def test_sc_exports_configured_spawn_base_to_adapters(self):
        bindir = self.home / 'scripts'; bindir.mkdir()
        shutil.copy(ROOT / 'bin/sc', bindir / 'sc')
        (bindir / 'wk-common.sh').symlink_to(ROOT / 'bin/wk-common.sh')
        (bindir / 'wk-codex.py').write_text('import os; print(os.getenv("WK_SPAWN_BASE", "missing"))\n')
        conf = self.home / '.config/sc/sc.conf'; conf.parent.mkdir(parents=True)
        conf.write_text(f'WK_SPAWN_BASE="{self.home}/custom-state"\n')
        result = subprocess.run(['bash', str(bindir / 'sc'), 'probe'], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.stdout.strip(), str(self.home / 'custom-state'))

    def test_guard_preserves_hook_stdin(self):
        conf = self.home / '.config/sc/sc.conf'; conf.parent.mkdir(parents=True)
        conf.write_text('read swallowed\nRC_NAME=oldhost\n')
        script = 'import sys; d={}; exec(open(sys.argv[1]).read().rsplit("\\nmain()",1)[0],d); d["is_bridged"]=lambda: True; d["main"]()'
        result = subprocess.run(['python3', '-c', script, str(ROOT / 'hooks/guard-remote-control-host-kill.py')], env=self.env, input='{"tool_name":"Bash","tool_input":{"command":"pkill oldhost"}}', capture_output=True, text=True)
        self.assertIn('deny', result.stdout)

    def test_guard_uses_running_host_identity(self):
        conf = self.home / '.config/sc/sc.conf'; conf.parent.mkdir(parents=True); conf.write_text('RC_NAME=newhost\n')
        state = self.home / '.local/share/claude-remote-control/host-current'; state.parent.mkdir(parents=True)
        state.write_text(f'pid={os.getpid()}\nhost=oldhost\n')
        fakebin = self.home / 'psbin'; fakebin.mkdir()
        fake = fakebin / 'ps'; fake.write_text('#!/bin/sh\nprintf "claude remote-control --name oldhost\\n"\n'); fake.chmod(0o700)
        env = dict(self.env, PATH=str(fakebin) + os.pathsep + self.env['PATH'])
        script = 'import sys; d={}; exec(open(sys.argv[1]).read().rsplit("\\nmain()",1)[0],d); print(d["RC_NAME"])'
        result = subprocess.check_output(['python3', '-c', script, str(ROOT / 'hooks/guard-remote-control-host-kill.py')], env=env, text=True)
        self.assertEqual(result.strip(), 'oldhost')
        state.write_text(f'pid={os.getpid()}\nhost=Office Mac\n')
        fake.write_text('#!/bin/sh\nprintf "claude remote-control --name Office Mac --debug-file /tmp/log\\n"\n')
        result = subprocess.check_output(['python3', '-c', script, str(ROOT / 'hooks/guard-remote-control-host-kill.py')], env=env, text=True)
        self.assertEqual(result.strip(), 'Office Mac')
        state.write_text(f'pid={os.getpid()}\nhost=OldHost\n')
        fake.write_text('#!/bin/sh\nprintf "claude remote-control --name OldHost\\n"\n')
        script = 'import sys; d={}; exec(open(sys.argv[1]).read().rsplit("\\nmain()",1)[0],d); print(d["targets_host"]("pkill OldHost"))'
        result = subprocess.check_output(['python3', '-c', script, str(ROOT / 'hooks/guard-remote-control-host-kill.py')], env=env, text=True)
        self.assertEqual(result.strip(), 'True')

    def test_installer_preserves_active_custom_plist_and_reports_system_job(self):
        jobs = self.home / 'Library/LaunchAgents'; jobs.mkdir(parents=True)
        job = jobs / 'com.test.sc-spawner.plist'; job.write_text('custom')
        system = self.home / 'daemons'; system.mkdir()
        (system / 'com.test.wk-spawner-system.plist').write_text('old')
        env = dict(self.env, WK_LAUNCHDAEMONS_DIR=str(system))
        result = subprocess.run(['bash', str(ROOT / 'install.sh')], env=env, capture_output=True, text=True, check=True)
        self.assertEqual(job.read_text(), 'custom')
        self.assertIn('旧ジョブ wk-spawner-system が存在', result.stdout)
        (system / 'com.test.wk-spawner-system.plist').unlink()
        subprocess.run(['bash', str(ROOT / 'install.sh')], env=env, capture_output=True, check=True)
        self.assertEqual(job.read_text(), 'custom')

    def test_guard_config_precedence(self):
        old = self.home / '.config' / 'wk' / 'wk.conf'; old.parent.mkdir(parents=True); old.write_text('RC_NAME=old\n')
        new = self.home / '.config/sc/sc.conf'; new.parent.mkdir(parents=True)
        script = 'import sys; d={}; exec(open(sys.argv[1]).read().rsplit("\\nmain()",1)[0],d); print(d["RC_NAME"])'
        cmd = ['python3', '-c', script, str(ROOT / 'hooks/guard-remote-control-host-kill.py')]
        def read(): return subprocess.check_output(cmd, env=self.env, text=True).strip()
        self.assertNotEqual(read(), 'old')
        old.unlink(); new.write_text('RC_NAME=new\n'); self.assertEqual(read(), 'new')
        old.write_text('RC_NAME=old\n'); self.assertEqual(read(), 'new')
        new.write_text('PREFIX=from_config\nRC_NAME=first\nRC_NAME="$PREFIX"\n'); self.assertEqual(read(), 'from_config')
        custom = self.home / 'custom'; custom.write_text('RC_NAME=custom\n')
        self.env['SC_CONF_FILE'] = str(custom); self.assertEqual(read(), 'custom')

    def test_config_directory_initialized_before_source(self):
        old = self.home / '.config/sc/sc.conf'; old.parent.mkdir(parents=True)
        old.write_text('WK_PROJECTS_CONF="$WK_CONF_DIR/projects.conf"\n')
        script = 'set -u; . "$1"; wk_load_hub_config; printf %s "$WK_PROJECTS_CONF"'
        cmd = ['bash', '-c', script, 'bash', str(ROOT / 'bin/wk-common.sh')]
        self.assertEqual(subprocess.check_output(cmd, env=self.env, text=True), str(old.parent / 'projects.conf'))

    def test_empty_legacy_limits_use_defaults_and_sc_empty_is_preserved(self):
        fake = self.home / 'sc-admission.py'; fake.write_text('import os\nprint(" ".join(os.environ[k] for k in ("SC_MAX_DEPTH", "SC_MAX_ACTIVE", "SC_MAX_ACTIVE_GLOBAL")))\n')
        script = '. "$1"; WK_SCRIPT_DIR="$2"; wk_admission'
        cmd = ['bash', '-c', script, 'bash', str(ROOT / 'bin/wk-common.sh'), str(self.home)]
        env = dict(self.env, WK_MAX_DEPTH='', WK_MAX_ACTIVE='', WK_MAX_ACTIVE_GLOBAL='')
        self.assertEqual(subprocess.check_output(cmd, env=env, text=True).strip(), '3 8 0')
        only_new = dict(self.env, SC_MAX_DEPTH='2', SC_MAX_ACTIVE='5', SC_MAX_ACTIVE_GLOBAL='6')
        self.assertEqual(subprocess.check_output(cmd, env=only_new, text=True).strip(), '2 5 6')
        env.update(SC_MAX_DEPTH='', SC_MAX_ACTIVE='5', SC_MAX_ACTIVE_GLOBAL='6')
        self.assertEqual(subprocess.check_output(cmd, env=env, text=True).rstrip('\n'), ' 5 6')

    def test_timeout_fallback_recognizes_both_names(self):
        text = (ROOT / 'bin/sc-req').read_text()
        import re
        expr = re.search(r"awk '([^']+)'", text[text.index('wk_req_spawner_state()'):]).group(1)
        for name in ('sc-spawner.sh', 'wk-spawner.sh'):
            output = subprocess.check_output(['awk', expr], input='123 /bin/bash /x/' + name + '\n', text=True)
            self.assertEqual(output.strip(), '123')

    def test_missing_hub_reports_failure_without_current_marker(self):
        source = (ROOT / 'bin/sc-spawner.sh').read_text()
        function = source[source.index('run_wk_new()'):source.index('\nspawner_stop()')]
        script = function + '\ncommand() { return 1; }\nrun_wk_new req name ""; printf "%s|%s|%s" "$WK_NEW_RC" "$WK_NEW_OUT" "$(test -e "$CURRENT" && echo stale || echo clean)"'
        env = dict(self.env, OUT_DIR=str(self.home), CURRENT=str(self.home / 'current'))
        result = subprocess.check_output(['bash', '-c', script], env=env, text=True)
        self.assertEqual(result, '127|sc: command not found|clean')

    def test_legacy_spawner_path_processes_requests_with_old_wk_only(self):
        bindir = self.home / '.local/bin'; bindir.mkdir(parents=True)
        fake = bindir / 'wk'; fake.write_text('#!/bin/sh\necho invoked > "$HOME/invoked"\nexit 1\n'); fake.chmod(0o700)
        base = self.home / '.local/share/wk-spawn'; req = base / 'requests'; req.mkdir(parents=True)
        (req / 'old.req').write_text('test\t\n')
        legacy = self.home / 'legacy'; legacy.mkdir()
        shutil.copy2(ROOT / 'bin/sc-spawner.sh', legacy / 'wk-spawner.sh')
        shutil.copy2(ROOT / 'bin/wk-common.sh', legacy / 'wk-common.sh')
        proc = subprocess.Popen([str(legacy / 'wk-spawner.sh')], env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and not (self.home / 'invoked').exists(): time.sleep(.05)
            self.assertTrue((self.home / 'invoked').exists())
        finally:
            proc.terminate(); proc.wait(timeout=5)

if __name__ == '__main__': unittest.main()

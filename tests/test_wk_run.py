import json, os, pathlib, subprocess, tempfile, unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
class StructuredRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='scr-', dir=os.environ.get('TMPDIR'))
        self.p = pathlib.Path(self.tmp.name)
        (self.p/'home').mkdir()
        self.env = dict(os.environ, HOME=str(self.p/'home'), WK_SPAWN_BASE=str(self.p/'base'), WK_SCREEN=str(self.p/'screen'), SC_MAX_ACTIVE='0', SC_MAX_ACTIVE_GLOBAL='0')
        screen = self.p/'screen'; screen.write_text('#!/bin/sh\necho "No Sockets found"\nexit 1\n'); screen.chmod(0o700)
        cli = self.p/'fake'; cli.write_text('#!/bin/sh\ncat "$FAKE_OUTPUT"\nexit "${FAKE_RC:-0}"\n'); cli.chmod(0o700)
        for agent in ('CLAUDE','CODEX','GEMINI','AGY'): self.env['WK_'+agent+'_BIN']=str(cli)
        self.addCleanup(self.tmp.cleanup)
    def run_sc(self,*args,input='hello'):
        return subprocess.run([str(ROOT/'bin/sc'),*args],input=input,text=True,capture_output=True,env=self.env,timeout=15,cwd=self.p)
    def test_agents(self):
        for agent,fixture,answer in [('claude','claude-success.json','2'),('codex','codex-success.jsonl','2'),('agy','agy-success.json','2\n')]:
            with self.subTest(agent=agent):
                self.env['FAKE_OUTPUT']=str(ROOT/'tests/fixtures/run'/fixture)
                p=self.run_sc('run',agent,'-'); self.assertEqual(p.returncode,0,p.stderr+p.stdout)
                result=json.loads(p.stdout); self.assertEqual(result['status'],'ok'); self.assertEqual(result['result'],answer)
        f=self.p/'gemini.json'; f.write_text('{"response":"yes","session_id":"s"}'); self.env['FAKE_OUTPUT']=str(f)
        p=self.run_sc('run','gemini','-'); self.assertEqual(json.loads(p.stdout)['result'],'yes')
    def test_error_and_result(self):
        f=self.p/'bad'; f.write_text('bad'); self.env['FAKE_OUTPUT']=str(f)
        p=self.run_sc('run','claude','-'); self.assertEqual(p.returncode,1); result=json.loads(p.stdout); self.assertEqual(result['status'],'error')
        q=self.run_sc('result',result['id']); self.assertEqual(json.loads(q.stdout)[0],result)
        f.write_text('[]'); p=self.run_sc('run','claude','-'); self.assertEqual(json.loads(p.stdout)['status'],'error')
    def test_timeout_and_environment(self):
        fake=self.p/'fake'; fake.write_text('#!/bin/sh\nprintf "%s %s %s %s" "$WK_SESSION_NAME" "$WK_AGENT" "$WK_DEPTH" "$WK_ROOT" > "$RECORD"\nsleep 10\n'); self.env['RECORD']=str(self.p/'env')
        p=self.run_sc('run','claude','--timeout','1.5','-'); self.assertEqual(p.returncode,124,p.stdout+p.stderr)
        obj=json.loads(p.stdout); self.assertEqual(obj['status'],'timeout'); self.assertIn(' claude 1 ',(self.p/'env').read_text())
        self.assertEqual(json.loads((self.p/'base/reservations.json').read_text()),{})
    def test_limit(self):
        self.env.update(SC_MAX_ACTIVE='1',SC_MAX_ACTIVE_GLOBAL='0')
        fake=self.p/'fake'; fake.write_text('#!/bin/sh\nsleep 2\ncat "$FAKE_OUTPUT"\n'); self.env['FAKE_OUTPUT']=str(ROOT/'tests/fixtures/run/claude-success.json')
        p=subprocess.Popen([str(ROOT/'bin/sc'),'run','claude','-'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=self.env); p.stdin.write('test'); p.stdin.close()
        import time
        for _ in range(100):
            if (self.p/'base/reservations.json').exists() and json.loads((self.p/'base/reservations.json').read_text()): break
            time.sleep(.05)
        q=self.run_sc('run','claude','-'); self.assertEqual(q.returncode,3,q.stdout+q.stderr); self.assertEqual(json.loads(q.stdout)['status'],'limit')
        p.wait(timeout=10); p.stdout.close(); p.stderr.close()
    def test_detach_spawner(self):
        import time
        self.env.update(FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/agy-success.json'),WK_SPAWN_CANCEL_GRACE_SEC='0')
        sp=subprocess.Popen(['bash',str(ROOT/'bin/sc-spawner.sh')],env=self.env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            p=self.run_sc('run','agy','--detach','-'); self.assertEqual(p.returncode,0,p.stderr); rid=json.loads(p.stdout)['id']
            q=self.run_sc('result',rid,'--wait','8'); self.assertEqual(q.returncode,0,q.stdout+q.stderr); self.assertEqual(json.loads(q.stdout)[0]['result'],'2\n')
        finally:
            sp.terminate(); sp.wait(timeout=5)
    def test_review_config_base_spawner(self):
        import time
        conf=self.p/'config'; conf.write_text('WK_SPAWN_BASE="'+str(self.p/'custom')+'"\n')
        self.env.pop('WK_SPAWN_BASE'); self.env.update(SC_CONF_FILE=str(conf), FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'))
        sp=subprocess.Popen(['bash',str(ROOT/'bin/sc-spawner.sh')],env=self.env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            rid=json.loads(self.run_sc('run','claude','--detach','-').stdout)['id']
            q=self.run_sc('result',rid,'--wait','5')
            self.assertEqual(json.loads(q.stdout)[0]['status'],'ok',q.stdout+q.stderr)
        finally:
            sp.terminate(); sp.wait(timeout=5)
    def test_review_run_request_retained_until_worker_finishes(self):
        import time
        fake=self.p/'fake'; fake.write_text('#!/bin/sh\nsleep 3\ncat "$FAKE_OUTPUT"\n')
        self.env['FAKE_OUTPUT']=str(ROOT/'tests/fixtures/run/claude-success.json')
        sp=subprocess.Popen(['bash',str(ROOT/'bin/sc-spawner.sh')],env=self.env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            rid=json.loads(self.run_sc('run','claude','--detach','-').stdout)['id']
            time.sleep(1.5)
            self.assertTrue((self.p/'base/requests'/(rid+'.req')).exists())
            q=self.run_sc('result',rid,'--wait','8'); self.assertEqual(json.loads(q.stdout)[0]['status'],'ok')
        finally:
            sp.terminate(); sp.wait(timeout=5)
    def test_review_worker_crash_does_not_repeat_job(self):
        p=self.run_sc('run','claude','--detach','-'); rid=json.loads(p.stdout)['id']
        folder=self.p/'base/runs'/rid; (folder/'worker-started').touch()
        self.env['FAKE_OUTPUT']=str(ROOT/'tests/fixtures/run/claude-success.json')
        sp=subprocess.Popen(['bash',str(ROOT/'bin/sc-spawner.sh')],env=self.env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            q=self.run_sc('result',rid,'--wait','8'); row=json.loads(q.stdout)[0]
            self.assertEqual(row['status'],'error')
            self.assertIn('worker',row['result'])
        finally:
            sp.terminate(); sp.wait(timeout=5)
    def test_detach_spawner_failures(self):
        import time
        ids=[]
        for agent in ('claude', 'codex', 'agy'):
            p=self.run_sc('run',agent,'--detach','-')
            self.assertEqual(p.returncode,0,p.stderr)
            ids.append(json.loads(p.stdout)['id'])
        results=self.p/'base/results'; results.mkdir()
        for rid, message in zip(ids, ('FAIL bad-name', 'FAIL launch denied', 'FAIL cancelled: shutdown')):
            (results/(rid+'.result')).write_text(message+'\n')
        start=time.monotonic()
        q=self.run_sc('result',*ids,'--wait','2')
        self.assertLess(time.monotonic()-start,1.5)
        self.assertEqual(q.returncode,1)
        rows=json.loads(q.stdout)
        self.assertEqual([r['status'] for r in rows],['error']*3)
        for row, message in zip(rows, ('FAIL bad-name', 'FAIL launch denied', 'FAIL cancelled: shutdown')):
            self.assertIn(message,row['result'])
        self.assertIn('spawner',rows[0]['result'].lower())
        self.assertRegex(rows[0]['result'].lower(),r'updat|upgrad|migrat|移行|更新')
        ledger=self.p/'base/reservations.json'
        self.assertEqual(json.loads(ledger.read_text()) if ledger.exists() else {},{})
        # Retrieved failures remain available after the spawner cleans its result files.
        for rid in ids: (results/(rid+'.result')).unlink()
        self.assertEqual(json.loads(self.run_sc('result',*ids).stdout),rows)
    def test_detach_spawner_success_is_not_completion(self):
        p=self.run_sc('run','agy','--detach','-'); rid=json.loads(p.stdout)['id']
        results=self.p/'base/results'; results.mkdir()
        (results/(rid+'.result')).write_text('OK spawned\n')
        self.assertEqual(json.loads(self.run_sc('result',rid).stdout)[0]['status'],'running')
    def test_old_spawner_rejection_after_result_cleanup(self):
        p=self.run_sc('run','claude','--detach','-'); rid=json.loads(p.stdout)['id']
        (self.p/'base/spawner.log').write_text(f"[2026-11-28 00:00:00] reject id={rid} bad-name='@run-v1'\n")
        q=self.run_sc('result',rid)
        row=json.loads(q.stdout)[0]
        self.assertEqual(row['status'],'error')
        self.assertIn('bad-name',row['result'])
        self.assertIn('spawner',row['result'].lower())
    def test_gemini_auth_error(self):
        fake=self.p/'fake'; fake.write_text('#!/bin/sh\ncat "$FAKE_OUTPUT" >&2\nexit 41\n'); self.env['FAKE_OUTPUT']=str(ROOT/'tests/fixtures/run/gemini-auth-error.stderr.json')
        p=self.run_sc('run','gemini','-'); obj=json.loads(p.stdout); self.assertEqual(obj['status'],'error'); self.assertIn('Auth method',obj['result'])
    def test_signal_releases_reservation(self):
        import signal, time
        fake=self.p/'fake'; fake.write_text('#!/bin/sh\nsleep 20\n')
        p=subprocess.Popen([str(ROOT/'bin/sc'),'run','claude','-'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=self.env); p.stdin.write('test'); p.stdin.close()
        for _ in range(100):
            ledger=self.p/'base/reservations.json'
            if ledger.exists() and json.loads(ledger.read_text()): break
            time.sleep(.05)
        time.sleep(.2); p.send_signal(signal.SIGTERM); p.wait(timeout=8)
        data=json.loads(p.stdout.read()); p.stdout.close(); p.stderr.close()
        self.assertEqual(data['status'],'interrupted'); self.assertEqual(json.loads(ledger.read_text()),{})
    def test_schema(self):
        schema=self.p/'schema'; schema.write_text('{"type":"object"}')
        f=self.p/'output.json'; f.write_text(json.dumps({'response':json.dumps({'value':1})})); self.env['FAKE_OUTPUT']=str(f)
        p=self.run_sc('run','gemini','--schema',str(schema),'-'); self.assertEqual(p.returncode,0,p.stdout+p.stderr); self.assertEqual(json.loads(p.stdout)['structured'],{'value':1})
    def test_review_schema_prompt_and_agy_privacy(self):
        schema=self.p/'schema'; schema.write_text('{"type":"object"}')
        fake=self.p/'fake'; fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$RECORD"\ncat > "$INPUT"\ncat "$FAKE_OUTPUT"\n')
        f=self.p/'output'; f.write_text('{"response":"{}","status":"SUCCESS"}')
        self.env.update(RECORD=str(self.p/'args'), INPUT=str(self.p/'input'), FAKE_OUTPUT=str(f))
        p=self.run_sc('run','gemini','--schema',str(schema),'-',input='private-prompt')
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        self.assertIn(schema.read_text(),(self.p/'input').read_text())
        p=self.run_sc('run','agy','-',input='private-prompt')
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        self.assertNotIn('private-prompt',(self.p/'args').read_text())
        self.assertIn('--add-dir',(self.p/'args').read_text())
    def test_review_worker_setup_failure_has_result(self):
        rid='run-'+'a'*32; folder=self.p/'base/runs'/rid; folder.mkdir(parents=True)
        (folder/'request.json').write_text('invalid')
        subprocess.run(['python3',str(ROOT/'bin/sc-run.py'),'worker',rid],env=self.env,capture_output=True)
        self.assertEqual(json.loads((folder/'result.json').read_text())['status'],'error')
    def test_review_empty_base_and_native_defaults(self):
        home=self.p/'home'; self.env.update(HOME=str(home),WK_SPAWN_BASE='',FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'))
        p=self.run_sc('run','claude','--detach','-'); self.assertEqual(p.returncode,0,p.stderr)
        rid=json.loads(p.stdout)['id']; self.assertTrue((home/'.local/share/wk-spawn/requests'/(rid+'.req')).exists())
        self.env['WK_SPAWN_BASE']=str(self.p/'base')
        native=home/'.local/share/wk-spawn/codex'; native.mkdir(parents=True); (native/'old.json').write_text('{"stopped":false}')
        self.env['SC_MAX_ACTIVE_GLOBAL']='1'
        p=self.run_sc('run','claude','-'); self.assertEqual(p.returncode,3,p.stdout+p.stderr)
    def test_review_hup_and_bounded_signal(self):
        import signal, time
        fake=self.p/'fake'; fake.write_text('#!/bin/sh\ntrap "" TERM\necho $$ > "$RECORD"\nwhile :; do sleep 1; done\n')
        self.env['RECORD']=str(self.p/'ready')
        p=subprocess.Popen([str(ROOT/'bin/sc'),'run','claude','--timeout','10','-'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=self.env)
        p.stdin.write('x'); p.stdin.close()
        for _ in range(100):
            if (self.p/'ready').exists(): break
            time.sleep(.05)
        try:
            start=time.monotonic(); p.send_signal(signal.SIGHUP)
            p.wait(timeout=7); out=p.stdout.read(); p.stdout.close(); p.stderr.close()
            self.assertLess(time.monotonic()-start,6); self.assertEqual(json.loads(out)['status'],'interrupted')
        finally:
            if (self.p/'ready').exists():
                try: os.killpg(int((self.p/'ready').read_text()),signal.SIGKILL)
                except ProcessLookupError: pass
    def test_review_descendants_stopped_before_release(self):
        import signal, time
        fake=self.p/'fake'
        fake.write_text('#!/bin/sh\n(trap "" TERM; while :; do sleep 1; done) &\necho $! > "$RECORD"\nsleep .3\ncat "$FAKE_OUTPUT"\n')
        self.env.update(RECORD=str(self.p/'pid'),FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'))
        try:
            p=self.run_sc('run','claude','-'); self.assertEqual(p.returncode,0,p.stdout+p.stderr)
            pid=int((self.p/'pid').read_text())
            state=subprocess.run(['ps','-o','stat=','-p',str(pid)],capture_output=True,text=True).stdout.strip()
            self.assertTrue(not state or state.startswith('Z'),state)
            self.assertEqual(json.loads((self.p/'base/reservations.json').read_text()),{})
        finally:
            if (self.p/'pid').exists():
                try: os.kill(int((self.p/'pid').read_text()),signal.SIGKILL)
                except ProcessLookupError: pass
    def test_review_foreground_config_is_exported(self):
        conf=self.p/'sc.conf'; native=self.p/'configured-codex'; native.mkdir()
        (native/'old.json').write_text('{"stopped":false}')
        conf.write_text('WK_CODEX_STATE_DIR="'+str(native)+'"\nSC_MAX_ACTIVE_GLOBAL=1\n')
        self.env.update(SC_CONF_FILE=str(conf),FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'))
        p=self.run_sc('run','claude','-'); self.assertEqual(p.returncode,3,p.stdout+p.stderr)
    def test_review_detached_uses_configured_binary(self):
        conf=self.p/'sc.conf'; conf.write_text('WK_CLAUDE_BIN="'+str(self.p/'fake')+'"\n')
        spenv=dict(self.env,SC_CONF_FILE=str(conf),WK_SPAWN_CANCEL_GRACE_SEC='0',FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'))
        spenv['WK_CLAUDE_BIN']='/nonexistent/claude'
        sp=subprocess.Popen(['bash',str(ROOT/'bin/sc-spawner.sh')],env=spenv,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            p=self.run_sc('run','claude','--detach','-'); rid=json.loads(p.stdout)['id']
            q=self.run_sc('result',rid,'--wait','8'); self.assertEqual(json.loads(q.stdout)[0]['status'],'ok',q.stdout)
        finally:
            sp.terminate(); sp.wait(timeout=5)
    def test_review_detached_config_and_missing_worker_result(self):
        conf=self.p/'sc.conf'; conf.write_text('WK_PYTHON3=/nonexistent/python\n')
        spenv=dict(self.env,SC_CONF_FILE=str(conf),WK_SPAWN_CANCEL_GRACE_SEC='0', FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'))
        sp=subprocess.Popen(['bash',str(ROOT/'bin/sc-spawner.sh')],env=spenv,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            p=self.run_sc('run','claude','--detach','-'); rid=json.loads(p.stdout)['id']
            q=self.run_sc('result',rid,'--wait','8')
            self.assertIn('worker exited without result',json.loads(q.stdout)[0]['result'],q.stdout)
        finally:
            sp.terminate(); sp.wait(timeout=5)
    def test_review_cleanup_pins_group_leader_until_signals_finish(self):
        source=(ROOT/'bin/sc-run.py').read_text()
        section=source[source.index('child = subprocess.Popen'):source.index('group_clean = True',source.index('child = subprocess.Popen'))]
        self.assertIn('child_exited_unreaped(child.pid)',section)
        self.assertIn('WNOWAIT',source)
        self.assertLess(section.rindex('os.killpg('),section.index('child.wait('))
        self.assertNotIn('child.poll()',section)
        self.assertNotIn('child.communicate(',section)
    def test_review_cleanup_failure_gives_reclaim_command(self):
        self.env['FAKE_OUTPUT']=str(ROOT/'tests/fixtures/run/claude-success.json')
        rid=json.loads(self.run_sc('run','claude','--detach','-').stdout)['id']
        script='''import importlib.util, json, subprocess, sys
s=importlib.util.spec_from_file_location('runner',sys.argv[1]); m=importlib.util.module_from_spec(s); s.loader.exec_module(m)
original=subprocess.Popen; children=[]
def spawn(*a,**kw):
    p=original(*a,**kw); children.append(p); return p
def fail(_): raise RuntimeError('simulated ps failure')
m.subprocess.Popen=spawn; m.group_has_live_members=fail
r=m.execute(sys.argv[2]); print(json.dumps(r))
for p in children:
    if p.poll() is None: p.wait(timeout=5)
'''
        p=subprocess.run(['python3','-c',script,str(ROOT/'bin/sc-run.py'),rid],env=self.env,capture_output=True,text=True,timeout=10)
        self.assertEqual(p.returncode,0,p.stderr)
        row=json.loads(p.stdout)
        self.assertEqual(row['status'],'error')
        self.assertIn(f'sc admission-reclaim {rid} --confirmed-stopped',row['result'])
        self.assertTrue(json.loads((self.p/'base/reservations.json').read_text()))
    def test_review_observation_failure_still_stops_group(self):
        import signal
        fake=self.p/'fake'; fake.write_text('#!/bin/sh\ntrap "" TERM\necho $$ > "$RECORD"\nwhile :; do sleep 1; done\n')
        self.env['RECORD']=str(self.p/'pid')
        rid=json.loads(self.run_sc('run','claude','--detach','-').stdout)['id']
        script="""import importlib.util, json, pathlib, sys, time
s=importlib.util.spec_from_file_location('runner',sys.argv[1]); m=importlib.util.module_from_spec(s); s.loader.exec_module(m)
def fail(pid):
    while not pathlib.Path(m.os.environ['RECORD']).exists(): time.sleep(.01)
    raise RuntimeError('observation failed')
m.child_exited_unreaped=fail
print(json.dumps(m.execute(sys.argv[2])))
"""
        try:
            p=subprocess.run(['python3','-c',script,str(ROOT/'bin/sc-run.py'),rid],env=self.env,capture_output=True,text=True,timeout=10)
            self.assertEqual(p.returncode,0,p.stderr)
            self.assertIn('observation failed',json.loads(p.stdout)['result'])
            self.assertEqual(json.loads((self.p/'base/reservations.json').read_text()),{})
            state=subprocess.run(['ps','-o','stat=','-p',(self.p/'pid').read_text().strip()],capture_output=True,text=True).stdout.strip()
            self.assertTrue(not state or state.startswith('Z'),state)
        finally:
            if (self.p/'pid').exists():
                try: os.killpg(int((self.p/'pid').read_text()),signal.SIGKILL)
                except ProcessLookupError: pass
    def test_review_late_interrupt_does_not_signal_in_handler(self):
        self.env['FAKE_OUTPUT']=str(ROOT/'tests/fixtures/run/claude-success.json')
        rid=json.loads(self.run_sc('run','claude','--detach','-').stdout)['id']
        script="""import importlib.util, json, os, signal, sys, time
s=importlib.util.spec_from_file_location('runner',sys.argv[1]); m=importlib.util.module_from_spec(s); s.loader.exec_module(m)
original=m.child_exited_unreaped
sent=False
inside=False
killpg=m.os.killpg
def observe(pid):
    global sent, inside
    if original(pid) and not sent:
        sent=True; inside=True; os.kill(os.getpid(),signal.SIGINT); inside=False
        return True
    return False
def kill(pid,sig):
    if inside: raise PermissionError('zombie group')
    return killpg(pid,sig)
m.child_exited_unreaped=observe; m.os.killpg=kill
print(json.dumps(m.execute(sys.argv[2])))
"""
        p=subprocess.run(['python3','-c',script,str(ROOT/'bin/sc-run.py'),rid],env=self.env,capture_output=True,text=True,timeout=10)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertEqual(json.loads(p.stdout)['status'],'interrupted')
        self.assertEqual(json.loads((self.p/'base/reservations.json').read_text()),{})
    def test_review_failed_fallback_write_is_not_published(self):
        import time
        conf=self.p/'sc.conf'; conf.write_text('WK_PYTHON3=/nonexistent/python\n')
        bashenv=self.p/'bashenv'; bashenv.write_text("printf() { case \"$1\" in '{\"v\":1,'*) builtin printf partial; return 1;; *) builtin printf \"$@\";; esac; }\n")
        spenv=dict(self.env,SC_CONF_FILE=str(conf),BASH_ENV=str(bashenv),WK_SPAWN_CANCEL_GRACE_SEC='0')
        sp=subprocess.Popen(['bash',str(ROOT/'bin/sc-spawner.sh')],env=spenv,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            rid=json.loads(self.run_sc('run','claude','--detach','-').stdout)['id']
            log=self.p/'base/spawner.log'
            for _ in range(120):
                if log.exists() and 'failed to save' in log.read_text(): break
                time.sleep(.05)
            self.assertFalse((self.p/'base/runs'/rid/'result.json').exists())
            self.assertIn('failed to save',log.read_text())
        finally:
            sp.terminate(); sp.wait(timeout=5)
    def test_review_system_python_can_observe_child_without_reaping(self):
        if not pathlib.Path('/usr/bin/python3').exists(): self.skipTest('system Python unavailable')
        self.env.update(WK_PYTHON3='/usr/bin/python3',FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'))
        p=self.run_sc('run','claude','-')
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
    def test_review_relative_base_agy_paths(self):
        self.env['WK_SPAWN_BASE']='base'
        other=self.p/'other'; other.mkdir()
        fake=self.p/'fake'; fake.write_text('''#!/usr/bin/env python3
import json, pathlib, sys
p = json.loads(sys.argv[sys.argv.index('-p') + 1].split(' in ', 1)[1].split(' and follow', 1)[0])
assert pathlib.Path(p).read_text() == 'hello'
assert pathlib.Path(sys.argv[sys.argv.index('--add-dir') + 1]).is_absolute()
print('{"status":"SUCCESS","response":"ok"}')
''')
        p=self.run_sc('run','agy','--dir',str(other),'-')
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
    def test_review_empty_binary_override(self):
        binary=self.p/'home/.local/bin/claude'; binary.parent.mkdir(parents=True)
        binary.write_text('#!/bin/sh\ncat "$FAKE_OUTPUT"\n'); binary.chmod(0o700)
        self.env.update(WK_CLAUDE_BIN='',FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'))
        p=self.run_sc('run','claude','-'); self.assertEqual(p.returncode,0,p.stdout+p.stderr)
    def test_review_worker_failure_survives_cleanup(self):
        import time
        conf=self.p/'sc.conf'; conf.write_text('WK_PYTHON3=/nonexistent/python\n')
        spenv=dict(self.env,SC_CONF_FILE=str(conf),WK_SPAWN_CANCEL_GRACE_SEC='0')
        sp=subprocess.Popen(['bash',str(ROOT/'bin/sc-spawner.sh')],env=spenv,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            rid=json.loads(self.run_sc('run','claude','--detach','-').stdout)['id']
            folder=self.p/'base/runs'/rid
            for _ in range(120):
                if (folder/'result.json').exists(): break
                time.sleep(.05)
            self.assertTrue((folder/'result.json').exists())
            for f in (self.p/'base/results').glob('*.result'): f.unlink()
            row=json.loads(self.run_sc('result',rid).stdout)[0]
            self.assertIn('worker exited without result',row['result'])
        finally:
            sp.terminate(); sp.wait(timeout=5)
    def test_review_worker_config_cannot_override_base_or_results(self):
        conf=self.p/'sc.conf'; conf.write_text('WK_PYTHON3=/nonexistent/python\nBASE="'+str(self.p/'wrong')+'"\nRES="'+str(self.p/'wrong-results')+'"\n')
        spenv=dict(self.env,SC_CONF_FILE=str(conf),WK_SPAWN_CANCEL_GRACE_SEC='0')
        sp=subprocess.Popen(['bash',str(ROOT/'bin/sc-spawner.sh')],env=spenv,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            rid=json.loads(self.run_sc('run','claude','--detach','-').stdout)['id']
            row=json.loads(self.run_sc('result',rid,'--wait','8').stdout)[0]
            self.assertIn('worker exited without result',row.get('result',''))
            self.assertFalse((self.p/'wrong').exists())
        finally:
            sp.terminate(); sp.wait(timeout=5)
    def test_dead_owner_reservation_is_conservative(self):
        base=self.p/'base'; base.mkdir(); (base/'reservations.json').write_text(json.dumps({'old':{'name':'run-old','agent':'run-claude','parent':'','root':'sc-run-human','depth':1,'owner':99999999,'start':'old'}}))
        self.env.update(SC_MAX_ACTIVE='1', WK_SESSION_NAME='', WK_AGENT='', WK_ROOT='', STY='', CLAUDE_CODE_SESSION_ID='', FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'))
        p=self.run_sc('run','claude','-'); self.assertEqual(p.returncode,3,p.stdout+p.stderr); self.assertEqual(json.loads(p.stdout)['status'],'limit')
    def test_unknown_root_counts_conservatively(self):
        native=self.p/'base/codex'; self.env['WK_CODEX_STATE_DIR']=str(native); native.mkdir(parents=True); (native/'old.json').write_text('{"stopped":false}')
        self.env.update(SC_MAX_ACTIVE='1', WK_SESSION_NAME='', WK_AGENT='', WK_ROOT='', STY='', CLAUDE_CODE_SESSION_ID='', FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'))
        p=self.run_sc('run','claude','-'); self.assertEqual(p.returncode,3,p.stdout+p.stderr)
    def test_unknown_screen_counts_globally_without_tree(self):
        self.env.update(SC_MAX_ACTIVE='1', WK_SESSION_NAME='', WK_AGENT='', WK_ROOT='', STY='', CLAUDE_CODE_SESSION_ID='', FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'))
        screen=self.p/'screen'; screen.write_text(f'#!/bin/sh\necho "{os.getpid()}.wk-old (Detached)"\n')
        p=self.run_sc('run','claude','-'); self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        self.env['SC_MAX_ACTIVE_GLOBAL']='1'
        p=self.run_sc('run','claude','-'); self.assertEqual(p.returncode,3,p.stdout+p.stderr)

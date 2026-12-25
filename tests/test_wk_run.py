import json, os, pathlib, subprocess, tempfile, unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
class StructuredRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='scr-', dir=os.environ.get('TMPDIR'))
        self.p = pathlib.Path(self.tmp.name)
        (self.p/'home').mkdir()
        # sc-spawner resets PATH, starting with the fixture's ~/.local/bin.
        if os.environ.get("WK_VERIFY_PS"):
            ps = self.p / "home/.local/bin/ps"
            ps.parent.mkdir(parents=True)
            ps.symlink_to(os.environ["WK_VERIFY_PS"])
        self.env = dict(os.environ, HOME=str(self.p/'home'), WK_SPAWN_BASE=str(self.p/'base'), WK_SCREEN=str(self.p/'screen'), SC_MAX_ACTIVE='0', SC_MAX_ACTIVE_GLOBAL='0')
        # The caller's configuration could send real notifications for these runs.
        for key in ('SC_CONF_FILE', 'WK_CONF_DIR', 'WK_NOTIFY_EVENTS'): self.env.pop(key, None)
        screen = self.p/'screen'; screen.write_text('#!/bin/sh\necho "No Sockets found"\nexit 1\n'); screen.chmod(0o700)
        cli = self.p/'fake'; cli.write_text('#!/bin/sh\ncat "$FAKE_OUTPUT"\nexit "${FAKE_RC:-0}"\n'); cli.chmod(0o700)
        for agent in ('CLAUDE','CODEX','GEMINI','AGY'): self.env['WK_'+agent+'_BIN']=str(cli)
        self.addCleanup(self.tmp.cleanup)
    def run_sc(self,*args,input='hello',timeout=15):
        return subprocess.run([str(ROOT/'bin/sc'),*args],input=input,text=True,capture_output=True,env=self.env,timeout=timeout,cwd=self.p)
    def project(self):
        project=self.p/'project'; project.mkdir()
        for args in (('init','-q'),('add','-A'),('-c','user.name=t','-c','user.email=t@example.invalid','-c','commit.gpgsign=false','commit','-q','--allow-empty','-m','initial')):
            subprocess.run(['git',*args],cwd=project,env=self.env,check=True,capture_output=True)
        return project
    def test_agents(self):
        for agent,fixture,answer in [('claude','claude-success.json','2'),('codex','codex-success.jsonl','2'),('agy','agy-success.json','2\n')]:
            with self.subTest(agent=agent):
                self.env['FAKE_OUTPUT']=str(ROOT/'tests/fixtures/run'/fixture)
                p=self.run_sc('run',agent,'-'); self.assertEqual(p.returncode,0,p.stderr+p.stdout)
                result=json.loads(p.stdout); self.assertEqual(result['status'],'ok'); self.assertEqual(result['result'],answer)
        f=self.p/'gemini.json'; f.write_text('{"response":"yes","session_id":"s"}'); self.env['FAKE_OUTPUT']=str(f)
        p=self.run_sc('run','gemini','-'); self.assertEqual(json.loads(p.stdout)['result'],'yes')
    def test_verify_repairs_in_same_session_for_each_agent(self):
        fake=self.p/'fake'
        fake.write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys
p=pathlib.Path(os.environ['RECORD'])
rows=json.loads(p.read_text()) if p.exists() else []
rows.append({'args':sys.argv[1:], 'input':sys.stdin.read()})
p.write_text(json.dumps(rows))
pathlib.Path('count').write_text(str(len(rows)))
agent=os.environ['TEST_AGENT']
if agent == 'claude': print(json.dumps({'subtype':'success','result':'ok','session_id':'session-1'}))
elif agent == 'codex':
 print(json.dumps({'type':'thread.started','thread_id':'session-1'}))
 print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'ok'}}))
 print(json.dumps({'type':'turn.completed'}))
elif agent == 'gemini': print(json.dumps({'response':'ok','session_id':'session-1'}))
else: print(json.dumps({'status':'SUCCESS','response':'ok','conversation_id':'session-1'}))
''')
        project=self.project()
        verify='n=$(cat count); echo "failure marker $n"; test "$n" = 3'
        for agent in ('claude','codex','gemini','agy'):
            with self.subTest(agent=agent):
                (self.p/'record').unlink(missing_ok=True)
                self.env.update(RECORD=str(self.p/'record'),TEST_AGENT=agent)
                p=self.run_sc('run',agent,'--auto','--dir',str(project),'--verify',verify,'-',timeout=60)
                self.assertEqual(p.returncode,0,p.stdout+p.stderr)
                row=json.loads(p.stdout)
                self.assertEqual([r['exit_code'] for r in row['verify']],[1,1,0])
                self.assertEqual(json.loads(self.run_sc('result',row['id']).stdout)[0],row)
                if agent == 'agy':
                    self.assertIn('failure marker', (self.p/'base/runs'/row['id']/'fix-prompt').read_text())
                calls=json.loads((self.p/'record').read_text())
                self.assertEqual(len(calls),3)
                flag={'claude':'--resume','codex':'resume','gemini':'--resume','agy':'--conversation'}[agent]
                for call in calls[1:]:
                    self.assertIn(flag,call['args'])
                    self.assertIn('session-1',call['args'])
                    if agent != 'agy':
                        self.assertIn('failure marker',call['input'])
                        self.assertIn('Exit code: 1. Timed out: False',call['input'])
    def test_verify_limit_and_missing_session(self):
        f=self.p/'output'; f.write_text('{"response":"ok"}'); self.env['FAKE_OUTPUT']=str(f)
        f.write_text('{"status":"SUCCESS","response":"ok"}')
        p=self.run_sc('run','agy','--verify','exit 4','-',timeout=60)
        row=json.loads(p.stdout)
        self.assertEqual(row['status'],'verify_failed')
        self.assertIn('session ID',row['result'])
        self.assertEqual([x['exit_code'] for x in row['verify']],[4])
        f.write_text('{"status":"SUCCESS","response":"ok","session_id":"s"}')
        p=self.run_sc('run','agy','--verify','exit 4','--fix-rounds','0','-',timeout=60)
        self.assertEqual(json.loads(p.stdout)['status'],'verify_failed')
        self.assertEqual(len(json.loads(p.stdout)['verify']),1)
        p=self.run_sc('run','agy','--verify','exit 4','-',timeout=60)
        self.assertEqual(p.returncode,1)
        self.assertEqual([x['exit_code'] for x in json.loads(p.stdout)['verify']],[4,4,4])
        p=self.run_sc('run','gemini','--verify','true','--fix-rounds','3','-')
        self.assertNotEqual(p.returncode,0)
    def test_verify_holds_without_a_possible_fix(self):
        fake=self.p/'fake'; fake.write_text('#!/bin/sh\necho call >> "$RECORD"\ncat "$FAKE_OUTPUT"\n')
        f=self.p/'output'; f.write_text('{"status":"SUCCESS","response":"ok","session_id":"s"}')
        codex=ROOT/'tests/fixtures/run/codex-success.jsonl'
        for agent,command,code in (('agy','no-such-command-for-sc',127),('agy','sh -c \'kill -9 $$\'; exit $?',137),
                                   ('gemini','exit 4',4),('codex','exit 4',4)):
            with self.subTest(agent=agent,command=command):
                record=self.p/'calls'; record.unlink(missing_ok=True)
                self.env.update(RECORD=str(record),FAKE_OUTPUT=str(codex if agent == 'codex' else f))
                row=json.loads(self.run_sc('run',agent,'--verify',command,'-',timeout=60).stdout)
                self.assertEqual(row['status'],'verify_failed',row)
                self.assertEqual([(v['exit_code'],v['decision']) for v in row['verify']],[(code,'hold')])
                self.assertTrue(row['verify'][0]['problem'])
                if code == 127: self.assertIn('the change calls a command',row['verify'][0]['problem'])
                self.assertEqual(record.read_text().splitlines(),['call'])
    def test_verify_codex_usage_is_cumulative(self):
        fake=self.p/'fake'; fake.write_text('''#!/usr/bin/env python3
import json, os, pathlib
p=pathlib.Path(os.environ['RECORD']); n=int(p.read_text())+1 if p.exists() else 1; p.write_text(str(n))
print(json.dumps({'type':'thread.started','thread_id':'s'}))
print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'ok'}}))
print(json.dumps({'type':'turn.completed','usage':{'input_tokens':100*n,'output_tokens':10*n}}))
''')
        self.env['RECORD']=str(self.p/'calls')
        row=json.loads(self.run_sc('run','codex','--auto','--dir',str(self.project()),'--verify','exit 7','-',timeout=60).stdout)
        turn={'input_tokens':100,'output_tokens':10}
        self.assertEqual(row['turn_usage'],[turn]*3,row)
        self.assertEqual(row['usage'],turn)
        self.assertEqual(row['usage_total'],{'input_tokens':300,'output_tokens':30})
    def test_verify_cleanup_failure_keeps_result(self):
        self.env['FAKE_OUTPUT']=str(ROOT/'tests/fixtures/run/claude-success.json')
        rid=json.loads(self.run_sc('run','claude','--detach','--verify','true','-').stdout)['id']
        script="""import importlib.util, json, sys, tempfile
s=importlib.util.spec_from_file_location('runner',sys.argv[1]); m=importlib.util.module_from_spec(s); s.loader.exec_module(m)
cleanup=tempfile.TemporaryDirectory.cleanup
def fail(self):
    cleanup(self); raise OSError(66,'Directory not empty')
tempfile.TemporaryDirectory.cleanup=fail
print(json.dumps(m.execute(sys.argv[2])))
"""
        p=subprocess.run(['python3','-c',script,str(ROOT/'bin/sc-run.py'),rid],env=self.env,capture_output=True,text=True,timeout=30)
        self.assertEqual(p.returncode,0,p.stderr)
        row=json.loads(p.stdout)
        self.assertEqual(row['status'],'ok',row)
        self.assertTrue(row['verify_scratch'])
        self.assertEqual(json.loads(self.run_sc('result',rid).stdout)[0],row)
    def test_verify_timeout_records_failure(self):
        f=self.p/'output'; f.write_text('{"response":"ok","session_id":"s"}'); self.env['FAKE_OUTPUT']=str(f)
        p=self.run_sc('run','gemini','--verify','sleep 10','--timeout','2','-',timeout=60)
        row=json.loads(p.stdout)
        self.assertEqual(row['status'],'verify_failed')
        self.assertEqual(row['verify'][0]['exit_code'],124)
        self.assertEqual(len(row['verify']),1)
        self.assertTrue(row['verify'][0]['timed_out'])
        self.assertEqual(row['verify'][0]['decision'],'hold')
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
    def test_detached_verification_protocol_and_old_spawner(self):
        p=self.run_sc('run','claude','--detach','--verify','exit 7','-')
        rid=json.loads(p.stdout)['id']
        request=(self.p/'base/requests'/(rid+'.req')).read_text()
        self.assertEqual(request, '@run-v3\t'+rid+'\n')
        (self.p/'base/spawner.log').write_text(f"[2026-11-28 00:00:00] reject id={rid} bad-name='@run-v3'\n")
        row=json.loads(self.run_sc('result',rid).stdout)[0]
        self.assertEqual(row['status'],'error')
    def test_detached_verification_runs(self):
        self.env.update(FAKE_OUTPUT=str(ROOT/'tests/fixtures/run/claude-success.json'),WK_SPAWN_CANCEL_GRACE_SEC='0')
        sp=subprocess.Popen(['bash',str(ROOT/'bin/sc-spawner.sh')],env=self.env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            rid=json.loads(self.run_sc('run','claude','--detach','--verify','exit 7','--fix-rounds','0','-').stdout)['id']
            q=self.run_sc('result',rid,'--wait','8')
            row=json.loads(q.stdout)[0]
            self.assertEqual(row['status'],'verify_failed',q.stdout+q.stderr)
            self.assertEqual(row['verify'][0]['exit_code'],7)
        finally:
            sp.terminate(); sp.wait(timeout=5)
    def test_detached_verification_rejects_old_worker(self):
        wrapper=self.p/'python-wrapper'
        wrapper.write_text('#!/bin/sh\ncase "$1" in */sc-run.py) [ "$#" -le 3 ] || exit 2;; esac\nexec python3 "$@"\n')
        wrapper.chmod(0o700)
        conf=self.p/'sc.conf'; conf.write_text('WK_PYTHON3="'+str(wrapper)+'"\n')
        spenv=dict(self.env,SC_CONF_FILE=str(conf),WK_SPAWN_CANCEL_GRACE_SEC='0')
        sp=subprocess.Popen(['bash',str(ROOT/'bin/sc-spawner.sh')],env=spenv,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            rid=json.loads(self.run_sc('run','claude','--detach','--verify','exit 7','-').stdout)['id']
            q=self.run_sc('result',rid,'--wait','8')
            row=json.loads(q.stdout)[0]
            self.assertEqual(row['status'],'error',q.stdout+q.stderr)
            self.assertIn('worker exited without result',row['result'])
        finally:
            sp.terminate(); sp.wait(timeout=5)
    def test_interruption_between_phases(self):
        self.env['FAKE_OUTPUT']=str(ROOT/'tests/fixtures/run/agy-success.json')
        fake=self.p/'fake'; fake.write_text('#!/bin/sh\necho call >> "$RECORD"\ncat "$FAKE_OUTPUT"\n')
        for phase in ('parse','repair','verify-open','repair-input'):
            with self.subTest(phase=phase):
                record=self.p/('calls-'+phase); self.env['RECORD']=str(record)
                command='echo verified; exit 1'
                rid=json.loads(self.run_sc('run','agy','--detach','--verify',command,'-').stdout)['id']
                script="""import builtins, importlib.util, json, os, pathlib, signal, sys, tempfile
s=importlib.util.spec_from_file_location('runner',sys.argv[1]); m=importlib.util.module_from_spec(s); s.loader.exec_module(m)
open_file=builtins.open
def open_wrapped(path,*a,**kw):
    result=open_file(path,*a,**kw)
    if sys.argv[3] == 'verify-open' and pathlib.Path(path).name == 'verify-output': os.kill(os.getpid(),signal.SIGTERM)
    return result
builtins.open=open_wrapped
temporary_file=tempfile.TemporaryFile
calls=0
def temporary_wrapped(*a,**kw):
    global calls
    result=temporary_file(*a,**kw); calls+=1
    if sys.argv[3] == 'repair-input' and calls == 2: os.kill(os.getpid(),signal.SIGTERM)
    return result
tempfile.TemporaryFile=temporary_wrapped
loads=m.json.loads
def parse(value,*a,**kw):
    result=loads(value,*a,**kw)
    if sys.argv[3] == 'parse' and isinstance(result,dict) and result.get('status') == 'SUCCESS': os.kill(os.getpid(),signal.SIGTERM)
    return result
m.json.loads=parse
write=pathlib.Path.write_text
def wrapped(path,*a,**kw):
    result=write(path,*a,**kw)
    if sys.argv[3] == 'repair' and path.name == 'fix-prompt': os.kill(os.getpid(),signal.SIGTERM)
    return result
pathlib.Path.write_text=wrapped
print(json.dumps(m.execute(sys.argv[2])))
"""
                p=subprocess.run(['python3','-c',script,str(ROOT/'bin/sc-run.py'),rid,phase],env=self.env,capture_output=True,text=True,timeout=15)
                self.assertEqual(p.returncode,0,p.stderr)
                row=json.loads(p.stdout)
                self.assertEqual(row['status'],'interrupted',p.stdout)
                verification=self.p/'base/runs'/rid/'verify-output'
                self.assertEqual(verification.exists() and 'verified' in verification.read_text(),phase in ('repair','repair-input'))
                self.assertEqual(len(row['verify']),1 if phase in ('repair','repair-input') else 0)
                self.assertEqual(record.read_text().splitlines(),['call'])
    def test_spawner_notifies_when_it_publishes_worker_failure(self):
        import shutil, time
        localbin = self.p/'bin'; localbin.mkdir()
        for name in ('sc-spawner.sh', 'wk-common.sh'):
            shutil.copy(ROOT/'bin'/name, localbin/name)
        (localbin/'wk-notify-event.sh').write_text('printf "%s\\n" "$1" >> "$NOTIFY_RECORD"\n')
        record = self.p/'notifications'
        rid=json.loads(self.run_sc('run','claude','--detach','-').stdout)['id']
        self.env.update(WK_PYTHON3='/nonexistent/python', NOTIFY_RECORD=str(record))
        sp=subprocess.Popen(['bash',str(localbin/'sc-spawner.sh')],env=self.env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            result_env = self.env.pop('WK_PYTHON3')
            q=self.run_sc('result',rid,'--wait','8')
            self.env['WK_PYTHON3'] = result_env
            self.assertEqual('error',json.loads(q.stdout)[0]['status'])
            for _ in range(50):
                if record.exists(): break
                time.sleep(.05)
            self.assertEqual([f'{rid}: error — sc result {rid}'],record.read_text().splitlines())
            time.sleep(1.2)
            self.assertEqual(1,len(record.read_text().splitlines()))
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
        binary=self.p/'home/.local/bin/claude'; binary.parent.mkdir(parents=True, exist_ok=True)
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

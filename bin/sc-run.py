#!/usr/bin/env python3
"""Headless runs and durable result retrieval for sc."""
import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

BIN = Path(__file__).resolve().parent
BASE = Path(os.environ.get('WK_SPAWN_BASE') or str(Path.home()/'.local/share/wk-spawn')).resolve()
RUNS = BASE/'runs'
_log_version = None
_old_rejections = set()

def old_spawner_rejected(run_id):
    global _log_version, _old_rejections
    try:
        path = BASE/'spawner.log'
        stat = path.stat()
        version = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
        if version != _log_version:
            pattern = re.compile(r"\] reject id=(run-[0-9a-f]{32}) bad-name='@run-v1'$")
            with path.open(errors='replace') as f:
                _old_rejections = {m.group(1) for line in f if (m := pattern.search(line.rstrip('\n')))}
            _log_version = version
    except FileNotFoundError:
        return False
    return run_id in _old_rejections

def save(path, data):
    tmp = path.with_name(path.name + '.tmp')
    with open(tmp, 'w') as f:
        os.chmod(tmp, 0o600)
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)

def admission(*args, env=None):
    env = dict(os.environ if env is None else env)
    env['WK_SPAWN_BASE'] = str(BASE)
    for agent in ('CODEX', 'GEMINI'):
        key = 'WK_'+agent+'_STATE_DIR'
        env[key] = env.get(key) or str(Path.home()/'.local/share/wk-spawn'/agent.lower())
    return subprocess.run([sys.executable, str(BIN/'sc-admission.py'), *args], capture_output=True, text=True, env=env)

def output(obj):
    print(json.dumps(obj, ensure_ascii=False))

def spawner_failure(folder, run_id):
    try:
        message = (BASE/'results'/(run_id+'.result')).read_text()
    except FileNotFoundError:
        if not old_spawner_rejected(run_id): return None
        message = 'FAIL bad-name\n'
    # The spawner writes directly to the file; wait for its complete line.
    if not message.endswith('\n') or not message.startswith('FAIL'):
        return None
    message = message.rstrip('\n')
    if message == 'FAIL bad-name':
        message += ' (spawner may be too old to support sc run; update/migrate the spawner)'
    result = dict(v=1,id=run_id,status='error',exit_code=1,result=message)
    # Do not overwrite a result from a worker or another result reader.
    fd, tmp = tempfile.mkstemp(prefix='.spawner-result-', dir=folder)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(result, f, ensure_ascii=False)
        try: os.link(tmp, folder/'result.json')
        except FileExistsError: pass
    finally:
        os.unlink(tmp)
    return json.loads((folder/'result.json').read_text())

def group_has_live_members(pgid):
    # On macOS killpg(..., 0) can return EPERM for zombie-only groups.
    ps = subprocess.run(['ps', '-axo', 'pgid=,stat='], capture_output=True, text=True, check=True)
    for line in ps.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0].isdigit() and int(fields[0]) == pgid and not fields[1].startswith('Z'):
            return True
    return False

def child_exited_unreaped(pid):
    if hasattr(os, 'waitid'):
        return bool(os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT))
    # macOS system Python may lack waitid; ps can observe a zombie without
    # consuming its wait status. Missing or unreadable state is not proof.
    ps = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True, check=True)
    state = ps.stdout.strip()
    if not state: raise RuntimeError('cannot observe process group leader')
    return state.startswith('Z')

def execute(run_id):
    folder = RUNS/run_id
    env = dict(os.environ, WK_SPAWN_CONTEXT_FILE=str(folder/'context.json'))
    start = time.monotonic(); token = None; child = None; interrupted = None; group_clean = True
    result = dict(v=1,id=run_id,agent=None,status='error',exit_code=1,result='',structured=None,session_id=None,usage=None,duration_s=0,raw=str(folder/'stdout'))
    def stop(sig, frame):
        nonlocal interrupted
        interrupted = sig
    old = {s: signal.signal(s, stop) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    try:
        cfg = json.loads((folder/'request.json').read_text())
        agent = cfg['agent']; result['agent'] = agent
        prompt = (folder/'prompt').read_text()
        for key, requested in cfg.get('limits', {}).items():
            current = env.get(key, env.get('WK_'+key[3:]))
            if not requested.isdigit() or (current is not None and not current.isdigit()):
                raise ValueError(key+' must be a nonnegative integer')
            candidates=[int(x) for x in (requested,current) if x is not None and int(x)>0]
            env[key]=str(min(candidates) if candidates else 0)
        res = admission('reserve','--name',run_id,'--agent','run-'+agent,'--owner',str(os.getpid()),env=env)
        if res.returncode:
            result.update(status='limit' if res.returncode == 3 else 'error', exit_code=3 if res.returncode == 3 else 1, result=(res.stdout+res.stderr).strip())
        else:
            values = dict(line.split('=',1) for line in res.stdout.splitlines() if '=' in line)
            values = {k: shlex.split(v)[0] if v else '' for k,v in values.items()}
            token=values['WK_ADMISSION_TOKEN']
            if interrupted: raise ValueError('run interrupted before launch')
            for k in list(env):
                if k.startswith('CLAUDE_CODE_'): env.pop(k)
            env.update(WK_SESSION_NAME=run_id, WK_AGENT=agent, WK_DEPTH=values['WK_CHILD_DEPTH'], WK_ROOT=values['WK_CHILD_ROOT'])
            env.pop('WK_SPAWN_CONTEXT_FILE',None); env.pop('WK_SPAWN_REQUEST_ID',None)
            model = cfg['model']; schema = cfg['schema']; auto = cfg['auto']
            default = {'claude':str(Path.home()/'.local/bin/claude'),'codex':'codex','gemini':str(Path.home()/'.local/bin/gemini'),'agy':'agy'}[agent]
            binary = os.environ.get('WK_'+agent.upper()+'_BIN') or default
            # npm / Homebrew installs land outside ~/.local/bin; fall back to PATH
            # (the spawner LaunchAgent sets one) instead of failing on the fixed path.
            if binary == default and default.startswith('/') and not os.access(default, os.X_OK):
                binary = shutil.which(agent) or default
            if agent == 'claude':
                cmd=[binary,'-p','--output-format','json','--permission-prompts','none','--session-id',str(uuid.uuid4())]
                if schema: cmd += ['--json-schema',schema]
                if auto: cmd += ['--dangerously-skip-permissions']
            elif agent == 'codex':
                cmd=[binary,'exec','--json','-o',str(folder/'last.txt'),'-C',cfg['dir'],'-s','workspace-write' if auto else 'read-only','--skip-git-repo-check']
                for k in ('WK_SESSION_NAME','WK_AGENT','WK_DEPTH','WK_ROOT'): cmd += ['-c',f'shell_environment_policy.set.{k}={json.dumps(env[k])}']
                if schema: cmd += ['--output-schema',str(folder/'schema.json')]
                cmd += ['-']
            elif agent == 'gemini':
                cmd=[binary,'-p','','-o','json','--skip-trust','--approval-mode','yolo' if auto else 'plan']
            else:
                cmd=[binary,'-p',f'Read the instructions in {json.dumps(str(folder / "prompt"))} and follow them.', '--add-dir',str(folder),'--output-format','json']
                if schema: cmd += ['--json-schema',schema]
                if auto: cmd += ['--dangerously-skip-permissions']
            if agent == 'gemini' and schema:
                prompt += '\n\nReturn only a JSON value conforming to this JSON Schema:\n' + schema
            if model: cmd += ['--model',model]
            with open(folder/'stdout','wb') as out, open(folder/'stderr','wb') as err, tempfile.TemporaryFile() as inp:
                os.chmod(folder/'stdout',0o600); os.chmod(folder/'stderr',0o600)
                inp.write(prompt.encode() if agent != 'agy' else b''); inp.seek(0)
                child = subprocess.Popen(cmd,cwd=cfg['dir'],env=env,stdin=inp,stdout=out,stderr=err,start_new_session=True)
                group_clean = False
                deadline = time.monotonic() + cfg['timeout']
                timed_out = False
                try:
                    while True:
                        # Observe exit without reaping: the leader pins its PID/PGID
                        # until all signals and membership checks have finished.
                        if child_exited_unreaped(child.pid):
                            break
                        if interrupted: break
                        if time.monotonic() >= deadline:
                            timed_out = True
                            break
                        time.sleep(.05)
                finally:
                    # A CLI can exit while descendants retain its process group. Stop
                    # every member before returning the admission slot, even on success.
                    try: os.killpg(child.pid, signal.SIGTERM)
                    except ProcessLookupError: pass
                    except PermissionError:
                        if group_has_live_members(child.pid): raise
                    grace = time.monotonic() + 3
                    while time.monotonic() < grace and group_has_live_members(child.pid):
                        time.sleep(.05)
                    if group_has_live_members(child.pid):
                        try: os.killpg(child.pid, signal.SIGKILL)
                        except ProcessLookupError: pass
                        except PermissionError:
                            if group_has_live_members(child.pid): raise
                    deadline = time.monotonic() + 3
                    while group_has_live_members(child.pid):
                        if time.monotonic() >= deadline:
                            raise RuntimeError('process group still running after SIGKILL')
                        time.sleep(.05)
                    child.wait()
                    group_clean = True
                if interrupted:
                    result.update(status='interrupted',exit_code=1,result='run interrupted')
                elif timed_out:
                    result.update(status='timeout',exit_code=124,result='run timed out')
                elif result['status'] != 'timeout':
                    stdout=(folder/'stdout').read_text(errors='replace'); stderr=(folder/'stderr').read_text(errors='replace')
                    if child.returncode != 0:
                        result['result'] = (stderr or stdout or f'CLI exited {child.returncode}')[-4000:]
                    else:
                        try:
                            if agent == 'codex':
                                events=[json.loads(line) for line in stdout.splitlines() if line.strip()]
                                messages=[e['item']['text'] for e in events if e.get('type')=='item.completed' and e.get('item',{}).get('type')=='agent_message']
                                complete=[e for e in events if e.get('type')=='turn.completed']
                                if not messages or not complete: raise ValueError('missing completed turn or agent message')
                                result.update(result=messages[-1],session_id=next((e.get('thread_id') for e in events if e.get('type')=='thread.started'),None),usage=complete[-1].get('usage'))
                            else:
                                data=json.loads(stdout)
                                if agent == 'claude':
                                    if data.get('is_error') or data.get('subtype') != 'success': raise ValueError('Claude reported error: '+str(data.get('result','')))
                                    result.update(result=data['result'],session_id=data.get('session_id'),usage=data.get('usage'),structured=data.get('structured_output'))
                                else:
                                    if agent == 'agy' and data.get('status') != 'SUCCESS': raise ValueError('agy reported error: '+str(data))
                                    result.update(result=data['response'],session_id=data.get('conversation_id') or data.get('session_id'),usage=data.get('usage') or data.get('stats'))
                            if schema and result['structured'] is None: result['structured']=json.loads(result['result'])
                            result.update(status='ok',exit_code=0)
                        except (ValueError, KeyError, TypeError, AttributeError) as e:
                            result['result'] = 'invalid or unsuccessful CLI output: '+str(e)+'; '+stdout[-2000:]
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as e:
        result['result']=str(e)
        if interrupted: result['status']='interrupted'
    finally:
        if token and not group_clean:
            result.update(status='error',exit_code=1,result=f'process group cleanup failed; reservation retained; after confirming it has stopped, run sc admission-reclaim {run_id} --confirmed-stopped')
        if token and group_clean:
            release=admission('release','--token',token,env=env)
            if release.returncode: result.update(status='error',exit_code=1,result='admission release failed: '+release.stderr)
        result['duration_s']=round(time.monotonic()-start,3)
        save(folder/'result.json',result)
        for s,handler in old.items(): signal.signal(s,handler)
    return result

def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(prog='sc')
    subs=parser.add_subparsers(dest='command',required=True)
    run=subs.add_parser('run'); run.add_argument('agent',choices=['claude','codex','gemini','agy']); run.add_argument('stdin',nargs='?',choices=['-']); run.add_argument('--prompt-file'); run.add_argument('--dir',default=os.getcwd()); run.add_argument('--schema'); run.add_argument('--timeout',type=float,default=1800); run.add_argument('--model'); run.add_argument('--auto',action='store_true'); run.add_argument('--detach',action='store_true')
    get=subs.add_parser('result'); get.add_argument('ids',nargs='+'); get.add_argument('--wait',type=float,default=0)
    worker=subs.add_parser('worker'); worker.add_argument('id')
    a=parser.parse_args()
    if a.command=='worker':
        if not re.fullmatch(r'run-[0-9a-f]{32}',a.id): parser.error('invalid id')
        with (RUNS/a.id/'worker.lock').open('a') as lock:
            try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError: return 75
            folder = RUNS/a.id
            if (folder/'result.json').exists(): return 0
            marker = folder/'worker-started'
            try:
                marker.touch(exist_ok=False)
            except FileExistsError:
                save(folder/'result.json', dict(v=1,id=a.id,status='error',exit_code=1,
                    result='worker stopped without a result; inspect the previous run before retrying'))
                return 1
            return execute(a.id)['exit_code']
    if a.command=='result':
        if not math.isfinite(a.wait) or a.wait < 0: parser.error('invalid wait')
        if any(not re.fullmatch(r'run-[0-9a-f]{32}',i) for i in a.ids): parser.error('invalid id')
        deadline=time.monotonic()+a.wait
        while True:
            rows=[]
            for i in a.ids:
                folder=RUNS/i
                if (folder/'result.json').exists(): rows.append(json.loads((folder/'result.json').read_text()))
                elif (folder/'request.json').exists(): rows.append(spawner_failure(folder,i) or dict(v=1,id=i,status='running'))
                else: rows.append(dict(v=1,id=i,status='error',result='unknown run id'))
            if all(r['status'] != 'running' for r in rows) or time.monotonic() >= deadline: break
            time.sleep(min(.2,max(0,deadline-time.monotonic())))
        output(rows); return 0 if all(r['status']=='ok' for r in rows) else 1
    if bool(a.stdin)==bool(a.prompt_file): parser.error('specify exactly one of - or --prompt-file')
    if not math.isfinite(a.timeout) or a.timeout <= 0: parser.error('timeout must be positive')
    prompt=Path(a.prompt_file).read_text() if a.prompt_file else sys.stdin.read()
    directory=str(Path(a.dir).resolve(strict=True))
    schema=Path(a.schema).read_text() if a.schema else None
    if schema: json.loads(schema)
    RUNS.mkdir(parents=True,exist_ok=True,mode=0o700)
    run_id='run-'+uuid.uuid4().hex; folder=RUNS/run_id; folder.mkdir(mode=0o700)
    (folder/'prompt').write_text(prompt); os.chmod(folder/'prompt',0o600)
    if schema: (folder/'schema.json').write_text(schema); os.chmod(folder/'schema.json',0o600)
    limits={}
    for key in ('SC_MAX_DEPTH','SC_MAX_ACTIVE','SC_MAX_ACTIVE_GLOBAL'):
        value=os.environ.get(key,os.environ.get('WK_'+key[3:]))
        if value is not None: limits[key]=value
    save(folder/'request.json',dict(agent=a.agent,dir=directory,schema=schema,model=a.model,auto=a.auto,timeout=a.timeout,limits=limits))
    context=admission('context','--file',str(folder/'context.json'))
    if context.returncode: raise ValueError(context.stderr)
    context_path=folder/'context.json'
    context_data=json.loads(context_path.read_text())
    if not context_data['parent'] and not context_data['root']:
        context_data['root']='sc-run-human'
        save(context_path,context_data)
    if a.detach:
        requests=BASE/'requests'; requests.mkdir(parents=True,exist_ok=True,mode=0o700)
        tmp=requests/(run_id+'.tmp'); tmp.write_text('@run-v1\t'+run_id+'\n'); os.chmod(tmp,0o600); os.replace(tmp,requests/(run_id+'.req'))
        output(dict(v=1,id=run_id,agent=a.agent,status='queued')); return 0
    result=execute(run_id); output(result); return result['exit_code']

if __name__=='__main__':
    try: sys.exit(main())
    except (OSError, ValueError, json.JSONDecodeError) as e:
        print('sc: '+str(e),file=sys.stderr); sys.exit(1)

#!/usr/bin/env python3
"""Atomic admission and ancestry for sc-managed sessions."""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
import uuid

BASE = Path(os.environ.get('WK_SPAWN_BASE') or str(Path.home() / '.local/share/wk-spawn'))

def start(pid):
    try:
        env = dict(os.environ, LC_ALL='C', TZ='UTC')
        return subprocess.check_output(['ps', '-o', 'lstart=', '-p', str(pid)], env=env, stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return ''

def caller(env=None):
    env = os.environ if env is None else env
    name, agent = env.get('WK_SESSION_NAME', ''), env.get('WK_AGENT', '')
    sty = env.get('STY', '')
    if name and agent:
        parent = name
    elif re.match(r'^(?:\d+\.)?wk-[A-Za-z0-9_-]+$', sty):
        parent = sty.split('wk-', 1)[1]
    else:
        parent = env.get('CLAUDE_CODE_SESSION_ID', '') or ''
    try:
        depth = max(0, int(env.get('WK_DEPTH', '0'))) if name and agent else 0
    except ValueError:
        depth = 0
    return {'parent': parent, 'depth': depth, 'root': env.get('WK_ROOT', '') if name and agent else '',
            'parent_session_id': env.get('CLAUDE_CODE_SESSION_ID', ''),
            'restart_name': env.get('WK_RESTART_NAME', '')}

def read(path, default):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default

@contextmanager
def stage_write(path, data):
    fd, tmp = tempfile.mkstemp(prefix='.admission-', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(data, f, sort_keys=True)
        yield tmp
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def write(path, data):
    with stage_write(path, data) as tmp:
        os.replace(tmp, path)

def screen_names(include_gemini=False):
    screen = os.environ.get('WK_SCREEN', '/usr/bin/screen')
    try:
        p = subprocess.run([screen, '-ls'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=5)
    except subprocess.TimeoutExpired:
        raise RuntimeError('screen listing timed out')
    # System Screen 4 can return 1 for a successful, nonempty listing.
    listing = p.stdout
    valid_listing = (re.search(r'^There (?:is a screen|are screens) on:\s*$', listing, re.M)
                     and re.search(r'^\s*\d+\.[^\s]+\s+.*$', listing, re.M)
                     and re.search(r'^\d+ Sockets? in .+\.\s*$', listing, re.M))
    if p.returncode not in (0, 1) or (p.returncode == 1 and not (valid_listing or re.search(r'No Sockets found\b', p.stdout + p.stderr, re.I))):
        raise RuntimeError('screen listing failed')
    sessions = set()
    helper = Path(__file__).with_name('wk-common.sh')
    try:
        managed = subprocess.run(['/bin/bash', '-c', '. "$1"; wk_managed_session_filter', 'bash', str(helper)], input=p.stdout, capture_output=True, text=True, timeout=5, check=True).stdout
    except subprocess.SubprocessError as e:
        raise RuntimeError('managed screen filter failed: ' + str(e))
    try:
        output = subprocess.check_output(['ps', '-A', '-o', 'pid=', '-o', 'stat='], text=True, timeout=5)
        states = {int(parts[0]): parts[1] for line in output.splitlines()
                  if len(parts := line.split()) >= 2 and parts[0].isdigit()}
    except (OSError, subprocess.SubprocessError):
        states = None
    lines = managed.splitlines()
    if include_gemini:
        lines += [line for line in p.stdout.splitlines() if re.match(r'^\s*\d+\.wkg-[A-Za-z0-9_-]+(?=\s|$)', line)]
    for line in lines:
        match = re.match(r'^\s*(\d+)\.(?:wk|rc|wkg)-([A-Za-z0-9._-]+)(?=\s|$)', line)
        if not match: continue
        pid, name = int(match.group(1)), match.group(2)
        if include_gemini and re.match(r'^\s*\d+\.wkg-', line):
            sessions.add((pid, name))
            continue
        if states is not None and states.get(pid, '').startswith('Z'): continue
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            if states is not None and pid not in states: continue
        except (PermissionError, OSError):
            pass
        # Alive and uncertain sockets both count when a relevant limit is enabled.
        sessions.add((pid, name))
    return sessions

def limit(key, default):
    value = os.environ.get(key, os.environ.get('WK_' + key[3:], str(default)))
    if not isinstance(value, str): raise ValueError(key + ' must be a nonnegative integer')
    if not re.fullmatch(r'[0-9]+', value):
        raise ValueError(key + ' must be a nonnegative integer')
    return int(value)

def ctx():
    context_file = os.environ.get('WK_SPAWN_CONTEXT_FILE', '')
    request = os.environ.get('WK_SPAWN_REQUEST_ID', '')
    if context_file or request:
        if request and not re.fullmatch(r'[A-Za-z0-9_-]+', request): raise ValueError('invalid request id')
        path = Path(context_file) if context_file else BASE / 'requests' / (request + '.ctx')
        if path.exists():
            data = read(path, {})
            if not isinstance(data, dict) or not isinstance(data.get('parent'), str) or not isinstance(data.get('root'), str) or not isinstance(data.get('depth'), int) or data['depth'] < 0 or not isinstance(data.get('parent_session_id'), str):
                raise ValueError('invalid request context')
            if not isinstance(data.get('restart_name', ''), str):
                raise ValueError('invalid request context settings')
            return data
        if context_file or request.startswith('req-ctx1-'): raise ValueError('request context missing')
        return caller()
    return caller()

def rename(tree_path, tree, reservations, lock, old, new):
    if not old or old == new or not re.fullmatch(r'[A-Za-z0-9._-]+', new):
        raise ValueError('rename requires distinct valid names')
    if new in tree or any(r['name'].casefold() in (old.casefold(), new.casefold()) for r in reservations.values()):
        print('REFUSED: admission ledger already has the target name or a pending launch', file=sys.stderr)
        return 2
    command = ['/bin/bash', '-c', sys.stdin.read(), 'sc rename', str(Path(__file__).with_name('wk-common.sh')), old, new]
    # Keep the lock held until the shell finishes, even if this process is interrupted.
    def run(staged):
        result = subprocess.run([*command, staged, str(tree_path)], stdin=subprocess.DEVNULL,
                                pass_fds=(lock.fileno(),))
        return result.returncode if result.returncode >= 0 else 128 - result.returncode

    if old not in tree:
        return run('')
    tree[new] = tree.pop(old)
    with stage_write(tree_path, tree) as staged:
        return run(staged)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['context', 'check', 'reserve', 'commit', 'release', 'unverified', 'mark-unverified', 'reclaim', 'unverified-names', 'rename'])
    parser.add_argument('--name', default='')
    parser.add_argument('--new-name', default='')
    parser.add_argument('--agent', default='claude')
    parser.add_argument('--owner', type=int, default=0)
    parser.add_argument('--token', default='')
    parser.add_argument('--file', default='')
    parser.add_argument('--confirmed-stopped', action='store_true')
    args = parser.parse_args()
    if args.action == 'context':
        data = caller()
        if args.file:
            fd = os.open(args.file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as f: json.dump(data, f)
        else: print(json.dumps(data))
        return 0
    BASE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (BASE / 'admission.lock').open('a') as lock:
        deadline = time.monotonic() + 5
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline: raise RuntimeError('admission lock timed out')
                time.sleep(0.05)
        tree_path, reservations_path = BASE / 'tree.json', BASE / 'reservations.json'
        tree = read(tree_path, {})
        reservations = read(reservations_path, {})
        if not isinstance(tree, dict) or not isinstance(reservations, dict): raise ValueError('invalid admission ledger')
        for record in reservations.values():
            if not isinstance(record, dict): raise ValueError('invalid reservation record')
        for record in tree.values():
            if not isinstance(record, dict) or type(record.get('depth')) is not int or record['depth'] < 0:
                raise ValueError('invalid tree depth or record')
        # A dead launcher may have started a screen before it could record it.
        # Keep complete screen reservations when ownership cannot be recovered.
        reservations = {k: v for k, v in reservations.items()
                        if v.get('start') and (start(v.get('owner')) == v['start']
                            or ((v.get('agent') in ('claude', 'agy', 'codex', 'gemini') or str(v.get('agent', '')).startswith('run-'))
                                and all(isinstance(v.get(key), str) for key in ('name', 'parent', 'root'))
                                and type(v.get('depth')) is int and v['depth'] >= 0))}
        for record in reservations.values():
            if (not all(isinstance(record.get(k), str) for k in ('name', 'agent', 'parent', 'root'))
                    or type(record.get('depth')) is not int or record['depth'] < 0):
                raise ValueError('invalid reservation record')
        if args.action == 'rename':
            return rename(tree_path, tree, reservations, lock, args.name, args.new_name)
        if args.action == 'unverified-names':
            for name, record in tree.items():
                if record.get('unverified') is True: print(name)
            for record in reservations.values(): print(record['name'])
            return 0
        if args.action == 'reclaim':
            if not args.confirmed_stopped or not re.fullmatch(r'[A-Za-z0-9._-]+', args.name):
                raise ValueError('reclaim requires a valid name and --confirmed-stopped')
            if any(name == args.name for _, name in screen_names(include_gemini=True)):
                raise ValueError('screen still present; reclaim refused')
            matching = [v for v in reservations.values() if v['name'] == args.name]
            if any(v.get('start') and start(v.get('owner')) == v['start'] for v in matching):
                raise ValueError('launcher still active; reclaim refused')
            if not matching and not tree.get(args.name, {}).get('unverified'):
                raise ValueError('no unverified record or reservation for name')
            reservations = {k: v for k, v in reservations.items() if v['name'] != args.name}
            if tree.get(args.name, {}).get('unverified'):
                tree[args.name].pop('unverified')
                write(tree_path, tree)
            write(reservations_path, reservations)
            return 0
        if args.action == 'mark-unverified':
            if args.name not in tree: raise ValueError('tree record missing')
            tree[args.name]['unverified'] = True
            write(tree_path, tree)
            return 0
        if args.action in ('commit', 'release', 'unverified'):
            record = reservations.pop(args.token, None)
            if args.action in ('commit', 'unverified'):
                if record is None: raise ValueError('reservation missing')
                tree[record['name']] = {k: record[k] for k in ('parent', 'depth', 'root', 'agent')}
                if args.action == 'unverified': tree[record['name']]['unverified'] = True
                elif record['agent'] in ('claude', 'agy'):
                    matches = [pid for pid, name in screen_names() if name == record['name']]
                    if len(matches) == 1:
                        tree[record['name']]['screen_pid'] = matches[0]
                        tree[record['name']]['screen_start'] = start(matches[0])
                write(tree_path, tree)
            write(reservations_path, reservations)
            return 0
        context = ctx()
        if args.action == 'reserve' and (tree.get(args.name, {}).get('unverified') is True or any(v['name'].casefold() == args.name.casefold() for v in reservations.values())):
            raise ValueError('unverified launch for this name cannot be safely replaced; inspect the admission ledger')
        parent = context['parent']
        parent_record = tree.get(parent, {})
        old = tree.get(args.name) if context.get('restart_name') == args.name else None
        if old:
            if not isinstance(old.get('parent'), str) or not isinstance(old.get('root'), str):
                raise ValueError('invalid restart ancestry')
            parent, depth, root = old.get('parent', ''), old['depth'], old.get('root') or args.name
        else:
            depth = max(context['depth'], parent_record.get('depth', 0)) + 1
            root = parent_record.get('root') or context['root'] or parent or args.name
        max_depth, max_active, max_global = limit('SC_MAX_DEPTH', 3), limit('SC_MAX_ACTIVE', 8), limit('SC_MAX_ACTIVE_GLOBAL', 0)
        if max_depth and depth > max_depth:
            print(f'FAIL {args.name} - limit: depth {depth}>{max_depth} parent={parent or "human"}')
            return 3
        active = list(reservations.values())
        reserved_names = {record['name'] for record in active}
        screens = screen_names() if max_global or (max_active and (tree or reservations or args.agent.startswith('run-'))) else set()
        screen_counts = {}
        for _, name in screens:
            screen_counts[name] = screen_counts.get(name, 0) + 1
        for name, record in tree.items():
            if name in reserved_names:
                if record.get('unverified') is True:
                    active.append(record)
                elif record.get('agent') in ('codex', 'gemini'):
                    native_agent = record['agent']
                    state_dir = Path(os.environ.get('WK_' + native_agent.upper() + '_STATE_DIR', str(BASE / native_agent)))
                    reservation = next(r for r in reservations.values() if r['name'] == name)
                    if not reservation.get('reuses_native_slot') and not read(state_dir / (name + '.json'), {'stopped': True}).get('stopped', True):
                        active.append(record)
                for pid, screen_name in screens:
                    if screen_name != name: continue
                    verified = record.get('screen_pid') == pid and record.get('screen_start') and record['screen_start'] == start(pid)
                    reservation = next(r for r in reservations.values() if r['name'] == name)
                    active.append({'root': record.get('root') if verified else reservation['root']})
                continue
            agent = record.get('agent')
            if agent in ('claude', 'agy'):
                # Legacy rows without identity remain conservatively attributed.
                has_identity = bool(record.get('screen_pid') and record.get('screen_start'))
                matched = sum(1 for pid, screen_name in screens if screen_name == name and
                              (not has_identity or (record['screen_pid'] == pid and record['screen_start'] == start(pid))))
                alive = bool(matched) or record.get('unverified') is True
            elif agent in ('codex', 'gemini'):
                state_dir = Path(os.environ.get('WK_' + agent.upper() + '_STATE_DIR', str(BASE / agent)))
                state = read(state_dir / (name + '.json'), {'stopped': True})
                alive = record.get('unverified') is True or not state.get('stopped', True)
            else: alive = False
            if alive: active.append(record)
            if agent in ('claude', 'agy'):
                # An unverified row may refer to a hidden, different server.
                represented = 0 if record.get('unverified') is True else min(1, matched)
                active.extend(record for _ in range(max(0, matched - represented)))
                active.extend({'root': None, 'uncertain': True} for _ in range(screen_counts.get(name, 0) - matched))
            else:
                active.extend({'root': None, 'uncertain': True} for _ in range(screen_counts.get(name, 0)))
        # Screens created before admission have no known ancestry but count globally.
        for name, count in screen_counts.items():
            if name not in tree:
                # A reservation may refer to a different, hidden screen.
                reservation = next((r for r in reservations.values() if r['name'] == name), None)
                active.extend({'root': reservation['root'] if reservation else None}
                              for _ in range(count))
        # Existing native sessions predate tree.json; they still count globally.
        # Their root is unknown until those adapters participate in admission.
        for agent in ('codex', 'gemini'):
            state_dir = Path(os.environ.get('WK_' + agent.upper() + '_STATE_DIR', str(BASE / agent)))
            for path in state_dir.glob('*.json'):
                if tree.get(path.stem, {}).get('agent') == agent:
                    continue
                state = read(path, {'stopped': True})
                if isinstance(state, dict) and state.get('stopped') is False:
                    active.append({'root': None, 'uncertain': True})
        reuse_native_slot = bool(old and old.get('agent') == args.agent and args.agent == 'codex' and any(item is old for item in active) and not old.get('unverified'))
        if reuse_native_slot:
            active.pop(next(i for i, item in enumerate(active) if item is old))
        root_count = sum(r.get('root') == root or (args.agent.startswith('run-') and r.get('uncertain', False)) for r in active)
        if max_active and root_count >= max_active:
            print(f'FAIL {args.name} - limit: active {root_count}/{max_active} root={root} (sc status / sc kill; 未検証枠は停止確認後 sc admission-reclaim)')
            return 3
        if max_global and len(active) >= max_global:
            print(f'FAIL {args.name} - limit: active {len(active)}/{max_global} global (sc status / sc kill; 未検証枠は停止確認後 sc admission-reclaim)')
            return 3
        if args.action == 'reserve':
            owner_start = start(args.owner)
            if not owner_start: raise ValueError('reservation owner is not alive')
            token = uuid.uuid4().hex
            reservations[token] = dict(name=args.name, agent=args.agent, parent=parent, depth=depth, root=root, owner=args.owner, start=owner_start, reuses_native_slot=reuse_native_slot)
            write(reservations_path, reservations)
            for key, value in {'WK_ADMISSION_TOKEN': token, 'WK_CHILD_DEPTH': depth, 'WK_CHILD_ROOT': root, 'WK_CONTEXT_PARENT_SID': context.get('parent_session_id', '')}.items():
                print(key + '=' + shlex.quote(str(value)))
        return 0

if __name__ == '__main__':
    try: sys.exit(main())
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as e:
        print('FAIL admission - ' + str(e), file=sys.stderr)
        sys.exit(1)

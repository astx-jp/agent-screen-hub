#!/usr/bin/env python3
"""Gemini CLI adapter for wk. Each session is an interactive `gemini` in a screen window.

Gemini CLI has no daemon or RPC, so state is a small ledger file per session
(~/.local/share/wk-spawn/gemini/<name>.json) plus the screen window `wkg-<name>`.
The window prefix differs from Claude's `wk-` so the Claude adapter never sees it.

Exit 75 means the shell should continue through the next adapter (Claude).
"""
import argparse
import contextlib
import datetime
import fcntl
import fnmatch
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

PASS = 75
ROOT = Path(__file__).resolve().parent
BASE = Path(os.environ.get('WK_GEMINI_STATE_DIR', str(Path.home() / '.local/share/wk-spawn/gemini')))
SCREEN_PREFIX = 'wkg-'
READY_TEXT = 'Type your message'
BUSY_TEXT = '(esc to cancel'
UNSUPPORTED = {'url', 'select', 'archive', 'usage', 'mobile'}


def _load_codex():
    spec = importlib.util.spec_from_file_location('wk_codex', ROOT / 'wk-codex.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


codex = _load_codex()
validate_name = codex.validate_name


def records():
    result = {}
    if BASE.exists():
        for path in BASE.glob('*.json'):
            value = json.loads(path.read_text())
            validate_name(path.stem)
            if value['name'] != path.stem or value['agent'] != 'gemini':
                raise ValueError(f'invalid Gemini binding: {path}')
            result[path.stem] = value
    return result


def save(record):
    BASE.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix='.binding-', dir=BASE)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(record, f, ensure_ascii=False)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, BASE / (validate_name(record['name']) + '.json'))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@contextlib.contextmanager
def lock(name):
    BASE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (BASE / ('.' + validate_name(name) + '.lock')).open('a') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f'{name}: another wk operation is in progress')
        yield


def screen_bin():
    for candidate in (os.environ.get('WK_SCREEN'), '/opt/homebrew/bin/screen',
                      '/usr/local/bin/screen', shutil.which('screen'), '/usr/bin/screen'):
        if candidate and os.access(candidate, os.X_OK):
            return candidate
    raise ValueError('screen binary not found')


def screen_env():
    env = dict(os.environ, TERM='xterm-256color')
    for key in ('WK_STATE_FILE', 'WK_LAUNCH_ID'):
        env.pop(key, None)
    return env


def window(name):
    return SCREEN_PREFIX + name


def live_windows():
    out = subprocess.run([screen_bin(), '-ls'], text=True, capture_output=True, env=screen_env()).stdout
    return set(re.findall(r'\d+\.' + re.escape(SCREEN_PREFIX) + r'(\S+)', out))


def alive(name):
    return name in live_windows()


def hardcopy(name, history=False):
    BASE.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix='.hardcopy-', dir=BASE)
    os.close(fd)
    try:
        cmd = [screen_bin(), '-S', window(name), '-p', '0', '-X', 'hardcopy']
        if history:
            cmd.append('-h')
        result = subprocess.run([*cmd, tmp], capture_output=True, text=True, env=screen_env())
        if result.returncode:
            raise ValueError(f'{name}: screen window is not reachable')
        for _ in range(20):  # screen writes the file asynchronously
            if os.path.getsize(tmp):
                break
            time.sleep(.1)
        return Path(tmp).read_text(errors='replace')
    finally:
        os.unlink(tmp)


def observe(name):
    """Return (state, detail). state: idle / busy / stopped / starting / unknown."""
    if not alive(name):
        return 'stopped', 'gemini_window_missing'
    try:
        text = hardcopy(name)
    except ValueError as error:
        return 'unknown', str(error)
    if BUSY_TEXT in text:
        return 'busy', 'gemini_busy'
    if READY_TEXT in text:
        return 'idle', 'gemini_idle'
    return 'starting', 'gemini_not_ready'


def wait_ready(name, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not alive(name):
            return False
        try:
            if READY_TEXT in hardcopy(name):
                return True
        except ValueError:
            pass
        time.sleep(.5)
    return False


def gemini_bin():
    if os.environ.get('WK_GEMINI_BIN'):
        return os.environ['WK_GEMINI_BIN']
    local = Path.home() / '.local/bin/gemini'
    # npm / Homebrew installs land outside ~/.local/bin; fall back to PATH.
    if os.access(local, os.X_OK):
        return str(local)
    return shutil.which('gemini') or str(local)


class ScreenLaunchError(ValueError):
    """screen itself failed, so no Gemini process was started."""


def launch(record, resume):
    name, cwd = record['name'], record['cwd']
    args = ['--skip-trust', '--resume' if resume else '--session-id', record['session_id']]
    if record['approval_mode'] != 'default':
        args += ['--approval-mode', record['approval_mode']]
    child = record.get('wk_child', {})
    assignments = ' '.join(shlex_quote(k + '=' + v) for k, v in child.items())
    git_unsets = ' '.join('-u ' + key for key in codex.auto_worktree_module().GIT_OVERRIDES) if record['approval_mode'] == 'yolo' else ''
    cmdline = 'cd ' + shlex_quote(cwd) + ' && exec env -u WK_STATE_FILE -u WK_LAUNCH_ID -u WK_SPAWN_REQUEST_ID -u WK_SPAWN_CONTEXT_FILE -u WK_SPAWN_CHECKOUT_DONE -u WK_RESTART_NAME ' + git_unsets + ' ' + assignments + ' ' + ' '.join(shlex_quote(x) for x in [gemini_bin(), *args])
    result = subprocess.run([screen_bin(), '-U', '-dmS', window(name), 'bash', '-lc', cmdline],
                            capture_output=True, text=True, env=screen_env())
    if result.returncode:
        if alive(name):
            raise ValueError(f'screen launch failed: {result.stderr.strip()}')
        raise ScreenLaunchError(f'screen launch failed: {result.stderr.strip()}')
    timeout = float(os.environ.get('WK_GEMINI_LAUNCH_TIMEOUT', '60'))
    if not wait_ready(name, timeout):
        diagnostics = ''
        with contextlib.suppress(ValueError):
            diagnostics = ' | ' + ' / '.join(l.strip() for l in hardcopy(name).splitlines() if l.strip())[-300:]
        # The window is deliberately left running and counted as unverified
        # (docs/internal/nesting-guard-design.md); tell the user how to recover.
        raise ValueError(f'gemini did not become ready within {timeout:g}s{diagnostics}'
                         f' | screen {window(name)} was left running and still holds the name {name};'
                         f' check it with `screen -r {window(name)}`, end it, then run'
                         f' `sc admission-reclaim {name} --confirmed-stopped`')


def shlex_quote(value):
    import shlex
    return shlex.quote(str(value))


QUIT_GRACE = 5   # `screen -X quit` の後、gemini が自分で終わるのを待つ秒数


def window_pids(name):
    """PIDs of the screen server for this window and all of its descendants (gemini node processes)."""
    out = subprocess.run(['ps', '-axo', 'pid=,ppid=,args='], capture_output=True, text=True, errors='replace').stdout
    children, roots = {}, []
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        pid, ppid, args = int(parts[0]), int(parts[1]), parts[2]
        children.setdefault(ppid, []).append(pid)
        if ('-dmS ' + window(name) + ' ') in (args + ' ') and 'SCREEN' in args.upper():
            roots.append(pid)
    found, stack = [], list(roots)
    while stack:
        pid = stack.pop()
        if pid not in found:
            found.append(pid)
            stack.extend(children.get(pid, []))
    return found


def quit_window(name):
    """Close the screen window, then end any gemini process that outlived it.

    `screen -X quit` only hangs up the window; gemini can survive as an orphan
    (parent 1) and would run next to the process `sc restart` starts.
    """
    pids = window_pids(name)
    subprocess.run([screen_bin(), '-S', window(name), '-X', 'quit'], capture_output=True, env=screen_env())
    for sig, wait in ((signal.SIGTERM, QUIT_GRACE), (signal.SIGKILL, 2)):
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            survivors = [p for p in pids if pid_alive(p)]
            if not survivors:
                return
            time.sleep(.2)
        for pid in survivors:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, sig)


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stop_window(name):
    quit_window(name)
    deadline = time.monotonic() + 10
    while alive(name):
        if time.monotonic() > deadline:
            raise ValueError('screen window did not exit; binding left active')
        time.sleep(.2)


def send_text(name, text):
    """Type text into the Gemini prompt and submit. Multi-line text goes as a bracketed paste."""
    screen = screen_bin()
    payload = text.replace('\r', '')
    if '\n' in payload:
        payload = '\x1b[200~' + payload + '\x1b[201~'
    result = subprocess.run([screen, '-S', window(name), '-p', '0', '-X', 'stuff', payload],
                            capture_output=True, text=True, env=screen_env())
    if result.returncode:
        raise ValueError(f'could not type into {window(name)}: {result.stderr.strip()}')
    time.sleep(.5)  # Gemini ignores Enter that arrives in the same read as the text.
    subprocess.run([screen, '-S', window(name), '-p', '0', '-X', 'stuff', '\r'],
                   capture_output=True, text=True, env=screen_env(), check=True)
    # Gemini shows no busy marker for a moment after Enter. Wait for it so a following
    # sc cmd / sc status does not see the stale idle state and type into a running turn.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if observe(name)[0] == 'busy':
            return True
        time.sleep(.3)
    return False


def last_reply(text):
    lines = text.splitlines()
    start = max((i for i, l in enumerate(lines) if l.lstrip().startswith('✦')), default=None)
    if start is None:
        return ''
    out = []
    for line in lines[start:]:
        if line.lstrip().startswith(('─', '? for shortcuts')) or READY_TEXT in line:
            break
        out.append(line.rstrip())
    return '\n'.join(out).strip()


def start(args):
    parser = argparse.ArgumentParser(prog='sc new / sc-req')
    parser.add_argument('name')
    parser.add_argument('directory', nargs='?')
    parser.add_argument('--agent', choices=['claude', 'codex', 'gemini'])
    parser.add_argument('--suffix', default='')
    parser.add_argument('--exact-name', action='store_true')
    parser.add_argument('--auto', action='store_true')
    parser.add_argument('--resume', '-r')
    parser.add_argument('--continue', '-c', dest='cont', action='store_true')
    parser.add_argument('--fork', action='store_true')
    parser.add_argument('--plain', action='store_true')
    parser.add_argument('--sandbox')
    parser.add_argument('--replace-sid', action='store_true')
    parser.add_argument('--config-dir')
    a = parser.parse_intermixed_args(args)
    validate_name(a.name)
    configured_dir, _, config_dir, _ = codex.project(a.name)
    if a.config_dir:
        raise ValueError('--config-dir is not supported for Gemini: Gemini CLI keeps a saved API key in a fixed Keychain item, so a separate directory does not switch accounts')
    if config_dir:
        print(f'WARNING {a.name}: Gemini ignores projects.conf config_dir; using the default account', file=sys.stderr)
    if a.sandbox:
        raise ValueError('--sandbox is not supported for Gemini')
    if a.cont or a.fork:
        raise ValueError('Gemini requires an exact --resume <session-id> or sc restart <name>; '
                         '--continue and --fork are not supported')
    cwd = str(Path(a.directory or configured_dir or str(Path(os.environ.get(
        'WK_PROJECTS_BASE', str(Path.home() / 'workspace/GitHub'))) / a.name)).expanduser().resolve())
    if not Path(cwd).is_dir():
        raise ValueError(f'directory does not exist: {cwd}')
    if a.auto:
        if a.resume:
            raise ValueError('--auto cannot start a resumed session in a fresh worktree; use sc restart for an existing session')
    if a.resume:
        uuid.UUID(a.resume)
    with contextlib.ExitStack() as allocation, contextlib.ExitStack() as locks:
        allocation.enter_context(lock('allocation'))
        locks.enter_context(codex.shared_lock(a.name, base=True))
        existing = records()
        sid_dir = Path.home() / '.local/share/wk-spawn/sid'
        def taken():
            return (codex.screen_names() | live_windows() | set(existing) | set(codex.records()) | codex.unverified_names()
                    | {p.stem for p in sid_dir.glob('*.sid')})
        name = codex.allocate(a.name, taken(), a.suffix, a.exact_name)
        locks.enter_context(codex.shared_lock(name))
        existing = records()
        if name.casefold() in {n.casefold() for n in taken()}:
            raise ValueError(f'{name} is already registered; use sc restart or choose another name')
        if a.resume and any(r['session_id'] == a.resume for r in existing.values()):
            raise ValueError('resume ID is already bound; use sc restart for its registered name')
        with codex.Admission(name, 'gemini') as admission, codex.UnusedCheckout(
                admission, ScreenLaunchError, name, cwd) as checkout:
            if a.auto:
                # As in the Codex adapter: the name stays reserved without this lock.
                allocation.close()
                cwd = checkout.create(cwd)
            record = {'agent': 'gemini', 'name': name, 'session_id': a.resume or str(uuid.uuid4()),
                      'cwd': cwd, 'project_name': a.name, 'approval_mode': 'yolo' if a.auto else 'default', 'stopped': False}
            record['wk_child'] = admission.child
            admission.attempted = True
            launch(record, resume=bool(a.resume))
            save(record)
            admission.commit()
        print(f'OK {name} {cwd} agent=gemini session={record["session_id"]}')
    return 0


def status_record(record):
    name = record['name']
    state, detail = ('stopped', 'gemini_stopped') if record['stopped'] else observe(name)
    return {'name': name, 'agent': 'gemini', 'session_id': record['session_id'], 'cwd': record['cwd'],
            'state': state, 'confidence': 'medium' if state in {'idle', 'busy'} else 'low',
            'attention_required': state in {'unknown', 'starting'} or (state == 'stopped' and not record['stopped']),
            'work_active': state == 'busy' if state in {'idle', 'busy'} else None,
            'command_gate': {'decision': 'allow' if state == 'idle' else 'refuse'},
            'reason_codes': [detail]}


def list_status(command, args, saved):
    if command == 'ls':
        old = shell(['ls'])
        if old.returncode:
            raise ValueError(old.stderr or old.stdout)
        if old.stdout.strip() and '(no ' not in old.stdout:
            print(old.stdout.rstrip())
        chosen = {n: r for n, r in saved.items() if not r['stopped']}
        for row in [status_record(r) for r in chosen.values()]:
            print(f"{window(row['name'])}\t(gemini: {row['state']})")
        return 0
    parser = argparse.ArgumentParser(prog='sc status')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--pretty', action='store_true')
    parser.add_argument('--match')
    parser.add_argument('names', nargs='*')
    a = parser.parse_args(args)
    if a.names and a.match:
        parser.error('--match and explicit names cannot be combined')
    chosen = {n: r for n, r in saved.items() if
              (n in a.names if a.names else not r['stopped']) and (not a.match or fnmatch.fnmatchcase(n, a.match))}
    rows = [status_record(r) for r in chosen.values()]
    other = [n for n in a.names if n not in saved]
    if not a.names or other:
        legacy = shell(['status', '--json', *other, *(['--match', a.match] if a.match else [])])
        if legacy.returncode:
            raise ValueError(legacy.stderr or legacy.stdout)
        rows = json.loads(legacy.stdout)['sessions'] + rows
    if a.json or a.pretty:
        print(json.dumps({'schema_version': 1, 'observed_at': datetime.datetime.now().astimezone().isoformat(),
                          'sessions': rows}, ensure_ascii=False, indent=2 if a.pretty else None))
    else:
        print('NAME\tSTATE\tCONFIDENCE\tATTENTION\tWORK\tCOMMAND_GATE\tDETAIL')
        for row in rows:
            print('\t'.join([row['name'], row['state'], row['confidence'], str(row['attention_required']),
                             str(row['work_active']), row['command_gate']['decision'],
                             ','.join(row['reason_codes'])]))
    return 0


def shell(args, capture=True):
    # Our own records are already handled; the rest of the chain must not re-enter this adapter.
    env = dict(os.environ, WK_SKIP_GEMINI='1')
    return subprocess.run([str(ROOT / 'wk'), *args], env=env, text=True, capture_output=capture)


def operate(command, args, record):
    name = record['name']
    if command in UNSUPPORTED:
        raise ValueError(f'Gemini {command} is not supported; use sc attach / sessions / capture')
    if command == 'attach':
        if len(args) != 1:
            raise ValueError('usage: sc attach <name>')
        if record['stopped'] or not alive(name):
            raise ValueError('session is stopped; use sc restart first')
        os.execv(screen_bin(), [screen_bin(), '-r', window(name)])
    with lock(name):
        if command in {'sessions', 'sess'}:
            if len(args) != 1:
                raise ValueError('usage: sc sessions <gemini-name>')
            print(f'{name}\tgemini\t{record["session_id"]}\t{record["cwd"]}')
        elif command == 'capture':
            if args[1:] not in ([], ['--history']):
                raise ValueError('usage: sc capture <gemini-name> [--history]')
            if not alive(name):
                raise ValueError('session is stopped; use sc restart first')
            text = hardcopy(name, history=args[1:] == ['--history'])
            print('\n'.join(l.rstrip() for l in text.splitlines()).strip())
        elif command == 'restart':
            if len(args) != 1:
                raise ValueError('usage: sc restart <gemini-name> (registered cwd is retained)')
            if alive(name):
                raise ValueError('Gemini is running; sc kill it before restarting')
            project_names = {name, record.get('project_name', name)}
            if 'project_name' not in record:
                # Older records did not retain the allocation name. Check a
                # possible numbered base conservatively instead of ignoring it.
                base = re.fullmatch(r'(.+)-[0-9]+(?:_.+)?', name)
                if base:
                    project_names.add(base.group(1))
            for project_name in project_names:
                if codex.project(project_name)[2]:
                    print(f'WARNING {name}: Gemini ignores projects.conf config_dir; using the recorded account', file=sys.stderr)
                    break
            if record['approval_mode'] == 'yolo' and not codex.dedicated_auto_worktree(record['cwd']):
                print(f'WARNING {name}: not verified as a dedicated --auto worktree; '
                      'restarting with the default approval mode', file=sys.stderr)
                record['approval_mode'] = 'default'
            with codex.Admission(name, 'gemini', restart=True) as admission:
                record['wk_child'] = admission.child
                admission.attempted = True
                launch(record, resume=True)
                record['stopped'] = False
                save(record)
                admission.commit()
            print(f'OK {name} {record["cwd"]} agent=gemini session={record["session_id"]}')
        elif command == 'kill':
            if args[1:] not in ([], ['--hard']):
                raise ValueError('usage: sc kill <name> [--hard]')
            if alive(name):
                stop_window(name)
            record['stopped'] = True
            save(record)
            print(f'stopped {name} (gemini; history retained)')
        elif command in {'cmd', 'send'}:
            parser = argparse.ArgumentParser(prog='sc cmd')
            parser.add_argument('name')
            parser.add_argument('message')
            parser.add_argument('--wait', type=float, default=30)
            parser.add_argument('--no-queue', action='store_true')
            a = parser.parse_args(args)
            if a.wait < 0:
                raise ValueError('--wait must be nonnegative')
            if not a.message.strip():
                raise ValueError('empty input is not a status probe; use sc status')
            if a.message.startswith('/'):
                raise ValueError('Gemini slash commands require sc attach; sc cmd accepts text instructions')
            if record['stopped'] or not alive(name):
                raise ValueError('session is stopped; use sc restart first')
            state, _ = observe(name)
            if state != 'idle':
                raise ValueError(f'Gemini is {state}; message was not sent')
            seen_busy = send_text(name, a.message)
            print(f'SENT {name} session={record["session_id"]}', flush=True)
            deadline = time.monotonic() + a.wait
            while a.wait and time.monotonic() < deadline:
                time.sleep(.5)
                state, _ = observe(name)
                seen_busy = seen_busy or state == 'busy'
                if state == 'idle' and seen_busy:
                    print(last_reply(hardcopy(name)))
                    return 0
            if a.wait:
                print(f'RUNNING {name}; use sc status / sc capture to follow up')
        else:
            raise ValueError(f'unsupported Gemini operation: {command}')
    return 0


def main(args):
    if not args or os.environ.get('WK_SKIP_GEMINI') == '1':
        return PASS
    command, *args = args
    if command == 'kill' and args[:1] == ['--hard'] and len(args) == 2:
        args = [args[1], '--hard']
    if '-h' in args or '--help' in args:
        return PASS
    if command == 'sid':
        if len(args) == 2 and args[0] == 'recover' and args[1] in records():
            raise ValueError(f'sc sid recover is Claude-only; {args[1]} is registered '
                             f'to Gemini; use sc sessions {args[1]}')
        return PASS
    if command == 'launch-log':
        return PASS
    saved = records()
    if command in {'new', 'req'} and args and args[0] not in {'-h', '--help'}:
        name = args[0]
        agent = codex.project(name)[1] or 'claude'
        if '--agent' in args:
            idx = args.index('--agent')
            if idx + 1 == len(args):
                raise ValueError('--agent requires claude, codex, gemini or agy')
            agent = args[idx + 1]
        if agent not in {'claude', 'codex', 'gemini', 'agy'}:
            raise ValueError('agent must be claude, codex, gemini or agy')
        if agent == 'gemini':
            return start(args)
        if name in saved:
            raise ValueError(f'{name} is registered to Gemini; use sc restart or a different name')
        return PASS
    if command == 'archive' and any(arg in saved for arg in args):
        raise ValueError('Gemini archive summaries are not supported; use sc capture / sc kill')
    if command in {'ls', 'status'} and saved:
        return list_status(command, args, saved)
    if command == 'killall' and saved:
        if args not in ([], ['--hard']):
            raise ValueError('usage: sc killall [--hard]')
        for record in saved.values():
            if not record['stopped']:
                operate('kill', [record['name'], *args], record)
        return shell(['killall', *args], capture=False).returncode
    if args and args[0] in saved:
        return operate(command, args, saved[args[0]])
    return PASS


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except codex.AdmissionError as error:
        print(f'sc gemini: {error}', file=sys.stderr)
        sys.exit(error.returncode)
    except (Exception, KeyboardInterrupt) as error:
        print(f'sc gemini: {error}', file=sys.stderr)
        sys.exit(1)

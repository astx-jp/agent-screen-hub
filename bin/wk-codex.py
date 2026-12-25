#!/usr/bin/env python3
"""Codex adapter for wk. Native daemon threads; never parse Claude transcripts.

Exit 75 means the shell should continue through the screen adapter.
"""
import argparse
import contextlib
import datetime
import fcntl
import fnmatch
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import signal
import subprocess
import sys
import tempfile
import time

PASS = 75
ROOT = Path(__file__).resolve().parent
BASE = Path(os.environ.get('WK_CODEX_STATE_DIR', str(Path.home() / '.local/share/wk-spawn/codex')))
NAME = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_-]*\Z')


def auto_worktree_module():
    spec = importlib.util.spec_from_file_location('wk_auto_worktree', ROOT / 'wk_auto_worktree.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def create_auto_worktree(cwd, validate=None):
    module = auto_worktree_module()
    # The checkout runs in its own session, so a closed terminal reaches only this process.
    # interrupt() also changes SIGINT, which already raises KeyboardInterrupt here.
    old = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    try:
        for signum in (signal.SIGTERM, signal.SIGHUP):
            if old[signum] != signal.SIG_IGN:  # keep nohup working
                signal.signal(signum, module.interrupt)
        return module.create(cwd, validate, module.checkout_limit())
    finally:
        for signum, handler in old.items():
            signal.signal(signum, handler)


def dedicated_auto_worktree(cwd):
    """Whether sc restart may keep unattended permissions in this directory."""
    try:
        auto_worktree_module().dedicated(cwd)
    except (OSError, ValueError):
        return False
    return True


class UnusedCheckout:
    """Record the launch directory until the session is registered, and remove the --auto worktree
    when the launch ends before an agent can use it."""
    def __init__(self, admission, rejected, name, cwd):
        self.admission, self.rejected, self.name, self.cwd = admission, rejected, name, cwd
        self.source = self.path = None
        self.started = False

    def create(self, cwd, validate=None):
        self.source, self.path = cwd, create_auto_worktree(cwd, validate)
        auto_worktree_module().record_launch(self.name, self.path)
        return self.path

    def __enter__(self):
        auto_worktree_module().record_launch(self.name, self.cwd)
        return self

    def __exit__(self, typ, value, tb):
        unused = typ and not self.started and (not self.admission.attempted or issubclass(typ, self.rejected))
        if not typ or unused:
            auto_worktree_module().launching_file(self.name).unlink(missing_ok=True)
        if unused and self.path:
            try:
                auto_worktree_module().remove(self.source, self.path)
            except (OSError, ValueError) as exc:
                print(f'NOTE: --auto worktree was left in place: {self.path}: {exc}', file=sys.stderr)
        return False


class RPCError(ValueError):
    """The daemon answered the request with an error."""


class AdmissionError(ValueError):
    def __init__(self, message, returncode):
        super().__init__(message)
        self.returncode = returncode


class Admission:
    def __init__(self, name, agent, restart=False):
        self.name, self.agent, self.restart = name, agent, restart
        self.token = None
        self.attempted = False

    def call(self, action, *args):
        env = dict(os.environ)
        for agent in ('CODEX', 'GEMINI'):
            key = 'WK_' + agent + '_STATE_DIR'
            env[key] = env.get(key) or str(Path.home() / '.local/share/wk-spawn' / agent.lower())
        if self.restart:
            env['WK_RESTART_NAME'] = self.name
        result = subprocess.run([sys.executable, str(ROOT / 'sc-admission.py'), action, *args],
                                env=env, capture_output=True, text=True)
        if result.returncode:
            raise AdmissionError((result.stdout + result.stderr).strip() or 'admission failed', result.returncode)
        return result.stdout

    def __enter__(self):
        output = self.call('reserve', '--name', self.name, '--agent', self.agent,
                           '--owner', str(os.getpid()))
        fields = dict(line.split('=', 1) for line in output.splitlines())
        self.token = shlex.split(fields['WK_ADMISSION_TOKEN'])[0]
        self.child = {'WK_SESSION_NAME': self.name, 'WK_AGENT': self.agent,
                      'WK_DEPTH': shlex.split(fields['WK_CHILD_DEPTH'])[0],
                      'WK_ROOT': shlex.split(fields['WK_CHILD_ROOT'])[0]}
        return self

    def commit(self):
        self.call('commit', '--token', self.token)
        self.token = None

    def __exit__(self, typ, value, tb):
        if self.token:
            try:
                self.call('unverified' if self.attempted else 'release', '--token', self.token)
            except Exception as exc:
                print(f'FAIL {self.name}: admission reservation retained: {exc}', file=sys.stderr)
        return False


def child_config(child):
    clean = {'WK_SPAWN_REQUEST_ID': '', 'WK_SPAWN_CONTEXT_FILE': '', 'WK_RESTART_NAME': ''}
    clean.update(child)
    return {'shell_environment_policy.set.' + key: value for key, value in clean.items()}


def protect_auto_env(config, cwd):
    excluded = []
    for layer in user_config_layers(cwd) or []:
        excluded.extend(layer.get('shell_environment_policy', {}).get('exclude', []))
    config['shell_environment_policy.exclude'] = list(dict.fromkeys(excluded + list(auto_worktree_module().GIT_OVERRIDES)))


def validate_name(name):
    if not NAME.fullmatch(name):
        raise ValueError('invalid session name: use letters, numbers, _ or -')
    return name


def unverified_names():
    base = Path(os.environ.get('WK_SPAWN_BASE') or str(Path.home() / '.local/share/wk-spawn'))
    path = base / 'tree.json'
    try:
        tree = json.loads(path.read_text())
    except FileNotFoundError:
        tree = {}
    if not isinstance(tree, dict) or any(not isinstance(v, dict) for v in tree.values()):
        raise ValueError('invalid admission ledger')
    names = {name for name, record in tree.items() if record.get('unverified') is True}
    try:
        reservations = json.loads((base / 'reservations.json').read_text())
    except FileNotFoundError:
        reservations = {}
    if not isinstance(reservations, dict) or any(not isinstance(v, dict) or not isinstance(v.get('name'), str) for v in reservations.values()):
        raise ValueError('invalid admission reservations')
    return names | {record['name'] for record in reservations.values()}


def records():
    result = {}
    if BASE.exists():
        for path in BASE.glob('*.json'):
            value = json.loads(path.read_text())
            validate_name(path.stem)
            if value['name'] != path.stem or value['agent'] != 'codex':
                raise ValueError(f'invalid Codex binding: {path}')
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


def _load_scratch():
    import importlib.util
    spec = importlib.util.spec_from_file_location('wk_scratch', ROOT / 'wk_scratch.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scratch = _load_scratch()


def user_config_layers(cwd):
    """Parsed ~/.codex/config.toml and <cwd>/.codex/config.toml; None if any is unreadable."""
    try:
        import tomllib
    except ImportError:
        return None
    home = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex')))
    layers = []
    for path in (home / 'config.toml', Path(cwd) / '.codex/config.toml'):
        try:
            with path.open('rb') as f:
                layers.append(tomllib.load(f))
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            return None
    return layers


def scratch_params(name, cwd, sandbox):
    """Per-thread scratch settings for thread/start, resume and fork.

    Codex applies `config` like `-c` overrides: each dotted key is set on a layer that is
    deep-merged over config.toml (tables merge, arrays and strings are replaced). So the env
    entries are set one key at a time (other shell_environment_policy.set entries survive),
    while writable_roots and developer_instructions, which would be replaced, are merged
    with the user's configured values here.
    """
    path = str(scratch.codex_prepare(cwd, name))
    config = {f'shell_environment_policy.set.{key}': path
              for key in ('TMPDIR', 'TMP', 'TEMP', 'WK_SCRATCH')}
    config.update({f'shell_environment_policy.set.{key}': ''
                   for key in ('WK_STATE_FILE', 'WK_LAUNCH_ID')})
    instructions = scratch.codex_instructions(path)
    layers = user_config_layers(cwd)
    if layers is not None:
        existing = [layer.get('developer_instructions') for layer in layers]
        existing = [value for value in existing if isinstance(value, str) and value.strip()]
        if existing:
            instructions = existing[-1].rstrip() + '\n\n' + instructions
    if sandbox == 'workspace-write' and layers is not None:
        roots = []
        for layer in layers:
            value = (layer.get('sandbox_workspace_write') or {}).get('writable_roots') or []
            roots = [str(v) for v in value] if isinstance(value, list) else roots
        config['sandbox_workspace_write.writable_roots'] = roots + ([path] if path not in roots else [])
    return {'developerInstructions': instructions, 'config': config}


def scratch_cli_args(params):
    """`codex resume -c key=value` equivalents; JSON strings/arrays are valid TOML values."""
    args = ['-c', 'developer_instructions=' + json.dumps(params['developerInstructions'])]
    for key, value in params['config'].items():
        args += ['-c', f'{key}={json.dumps(value)}']
    return args


def not_loaded(thread):
    return thread.get('status', {}).get('type') == 'notLoaded'


@contextlib.contextmanager
def lock(name):
    BASE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (BASE / ('.' + validate_name(name) + '.lock')).open('a') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f'{name}: another wk operation is in progress')
        yield


@contextlib.contextmanager
def shared_lock(name, base=False):
    """Share the existing shell adapter's mkdir lock namespace."""
    validate_name(name)
    key = '__base_' + hashlib.sha256(name.encode()).hexdigest() if base else name
    parent = Path.home() / '.local/share/wk-spawn/sid/.locks'
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = parent / (key + '.lock')
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        raise ValueError(f'{name}: wk lifecycle lock is busy; retry after the other operation')
    try:
        env = dict(os.environ, LC_ALL='C', TZ='UTC')
        start = subprocess.check_output(['ps', '-o', 'lstart=', '-p', str(os.getpid())],
                                        text=True, env=env).strip()
        (path / 'owner').write_text(f'{os.getpid()}\t{int(time.time())}\t{start}\n')
        yield
    finally:
        (path / 'owner').unlink(missing_ok=True)
        path.rmdir()


def project(name):
    conf_dir = Path(os.environ.get('WK_CONF_DIR') or Path.home() / '.config/sc')
    conf = Path(os.environ.get('WK_PROJECTS_CONF') or conf_dir / 'projects.conf')
    if conf.exists():
        for line in conf.read_text().splitlines():
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            fields = line.split('|') + [''] * 5
            if name in [x.strip() for x in fields[0].split(',')]:
                return fields[1:5]
    return ['', '', '', '']



def config_directory(explicit, configured, allowed, cwd):
    config = explicit or configured
    if not config:
        return None
    config = os.path.abspath(os.path.expanduser(config))
    patterns = [p.strip() for p in allowed.split(',') if p.strip()]
    if patterns and not any(fnmatch.fnmatchcase(part, pat) for part in Path(cwd).parts for pat in patterns):
        raise ValueError('config_dir: working directory does not match allowed_dirs')
    return config


@contextlib.contextmanager
def codex_home(config):
    previous = os.environ.get('CODEX_HOME')
    if config:
        if os.environ.get('WK_CODEX_SOCKET'):
            raise ValueError('--config-dir cannot be combined with WK_CODEX_SOCKET')
        os.environ['CODEX_HOME'] = config
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop('CODEX_HOME', None)
        else:
            os.environ['CODEX_HOME'] = previous

def allocate(base, names, suffix='', exact=False):
    validate_name(base)
    if suffix:
        validate_name(suffix)
    if exact and suffix:
        raise ValueError('--exact-name and --suffix cannot be combined')
    if exact or (not suffix and (re.search(r'\d+$', base) or re.search(r'-\d+_.+$', base))):
        return base
    numbers = [int(m[1]) for n in names if (m := re.fullmatch(re.escape(base) + r'-(\d+)(?:_.*)?', n, re.IGNORECASE))]
    return f'{base}-{max(numbers, default=0)+1}' + ('_' + suffix if suffix else '')


def shell(args, capture=True):
    env = dict(os.environ, WK_SKIP_CODEX='1')
    return subprocess.run([str(ROOT / 'wk'), *args], env=env, text=True,
                          capture_output=capture)


def gemini_names():
    """Names held by the Gemini adapter's ledger (kept after stop, like Codex)."""
    base = Path(os.environ.get('WK_GEMINI_STATE_DIR', str(Path.home() / '.local/share/wk-spawn/gemini')))
    return {p.stem for p in base.glob('*.json')} if base.exists() else set()


def screen_names():
    screen = os.environ.get('WK_SCREEN') or shutil.which('screen')
    if not screen:
        return set()
    out = subprocess.run([screen, '-ls'], text=True, capture_output=True).stdout
    return set(re.findall(r'\d+\.(?:wk|rc)-([^\s]+)', out))


class RPC:
    def __init__(self, start=False):
        try:
            from websockets.sync.client import unix_connect
        except ImportError:
            raise ValueError('Codex adapter requires Python websockets >= 12 (python3 -m pip install websockets)')
        self.codex = os.environ.get('WK_CODEX_BIN') or shutil.which('codex')
        if not self.codex:
            raise ValueError('codex CLI is not installed')
        if start:
            result = subprocess.run([self.codex, 'app-server', 'daemon', 'start'],
                                    stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=30)
            if result.returncode:
                raise ValueError('Codex daemon start failed: ' + result.stderr.strip())
        home = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex')))
        sock = os.environ.get('WK_CODEX_SOCKET', str(home / 'app-server-control/app-server-control.sock'))
        self._stack = contextlib.ExitStack()
        try:
            # max_size=None: thread/resume returns the whole history in one frame, which grows without
            # bound (3.2MB seen) and overran websockets' 1MiB default (close 1009). The peer is the
            # local codex daemon over a user-owned unix socket, so no cap is needed.
            self.ws = self._stack.enter_context(unix_connect(sock, open_timeout=10, max_size=None))
            self.seq = 0
            self.call('initialize', {'clientInfo': {'name': 'wk', 'version': '1.0'},
                                    'capabilities': {'experimentalApi': True}})
            self.ws.send(json.dumps({'method': 'initialized', 'params': {}}))
        except BaseException:
            self._stack.close()
            raise

    def call(self, method, params):
        self.seq += 1
        request_id = self.seq
        self.ws.send(json.dumps({'id': request_id, 'method': method, 'params': params}))
        deadline = time.monotonic() + 60
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError(f'{method}: response timed out')
            msg = json.loads(self.ws.recv(timeout=max(.01, deadline - time.monotonic())))
            if msg.get('id') == request_id and 'method' not in msg:
                if 'error' in msg:
                    raise RPCError(f"{method}: {msg['error'].get('message', msg['error'])}")
                return msg['result']
            # No implicit approval or fabricated user input in a headless client.
            if 'id' in msg and 'method' in msg:
                self.ws.send(json.dumps({'id': msg['id'], 'error': {
                    'code': -32601, 'message': 'Use sc attach for interactive requests'}}))

    def close(self):
        self._stack.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def read(rpc, record, turns=False):
    t = rpc.call('thread/read', {'threadId': record['thread_id'], 'includeTurns': turns})['thread']
    if Path(t['cwd']).resolve() != Path(record['cwd']).resolve():
        raise ValueError('Codex cwd differs from registered binding; refusing')
    return t


class SandboxNotApplied(ValueError):
    """Codex resumed the thread but kept a different sandbox."""


SANDBOX_TYPES = {'read-only': 'readOnly', 'workspace-write': 'workspaceWrite',
                 'danger-full-access': 'dangerFullAccess'}


def refuse_wider_sandbox(resumed, record):
    """Refuse to send when another client has given the loaded thread more access than the record."""
    order = list(SANDBOX_TYPES.values())
    actual = (resumed.get('sandbox') or {}).get('type')
    if actual not in order or order.index(actual) > order.index(SANDBOX_TYPES[record['sandbox']]):
        raise ValueError(f"Codex reports sandbox {actual or 'unknown'} but this session is registered with "
                         f"{record['sandbox']}; message was not sent. Another client may have this thread open "
                         'with other permissions: change them back or close it (sc attach, phone) and retry')


def resume_thread(rpc, params):
    """Resume and confirm the sandbox. Codex ignores overrides while another client has the thread loaded."""
    result = rpc.call('thread/resume', params)
    actual = (result.get('sandbox') or {}).get('type')
    if actual != SANDBOX_TYPES[params['sandbox']]:
        raise SandboxNotApplied(f"Codex reports sandbox {actual or 'unknown'} instead of the requested "
                                f"{params['sandbox']}; the session record was not changed. Another client may "
                                'have this thread open: close it (sc attach, phone) and retry')
    return result


def active_turn(thread):
    return next((t for t in reversed(thread.get('turns', [])) if t['status'] == 'inProgress'), None)


def queue_message(thread_id, message):
    """Queue text for an active native Codex thread and return the queue ID."""
    codex = os.environ.get('WK_CODEX_BIN') or shutil.which('codex')
    if not codex:
        raise ValueError('Codex is working; message was not sent (codex CLI is not installed)')
    try:
        result = subprocess.run([codex, 'queue', '--thread', thread_id, '--message', message],
                                stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f'Codex is working; message was not sent (codex queue failed: {error})')
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise ValueError('Codex is working; message was not sent'
                         + (f' (codex queue failed: {detail})' if detail else ' (codex queue failed)'))
    queued = re.search(r'^Queued message (\S+) for thread (\S+)\.$', result.stdout, re.MULTILINE)
    if not queued or queued.group(2) != thread_id:
        raise ValueError('Codex is working; message was not sent '
                         '(codex queue returned an unexpected confirmation)')
    return queued.group(1)


def start(args):
    parser = argparse.ArgumentParser(prog='sc new / sc-req')
    parser.add_argument('name')
    parser.add_argument('directory', nargs='?')
    parser.add_argument('--agent', choices=['claude', 'codex', 'gemini', 'agy'])
    parser.add_argument('--suffix', default='')
    parser.add_argument('--exact-name', action='store_true')
    parser.add_argument('--auto', action='store_true')
    parser.add_argument('--resume', '-r')
    parser.add_argument('--continue', '-c', dest='cont', action='store_true')
    parser.add_argument('--fork', action='store_true')
    parser.add_argument('--plain', action='store_true')
    parser.add_argument('--sandbox', choices=['read-only', 'workspace-write', 'danger-full-access'])
    parser.add_argument('--replace-sid', action='store_true')
    parser.add_argument('--config-dir')
    a = parser.parse_intermixed_args(args)
    validate_name(a.name)
    configured_dir, _, configured_config, allowed = project(a.name)
    if a.cont:
        raise ValueError('Codex requires an exact --resume ID or sc restart <name>; --continue is ambiguous')
    if a.fork and not a.resume:
        raise ValueError('--fork requires --resume <id>')
    cwd = str(Path(a.directory or configured_dir or str(Path(os.environ.get('WK_PROJECTS_BASE', str(Path.home() / 'workspace/GitHub'))) / a.name)).expanduser().resolve())
    if not Path(cwd).is_dir():
        raise ValueError(f'directory does not exist: {cwd}')
    config_dir = config_directory(a.config_dir, configured_config, allowed, cwd)
    if a.auto:
        if a.resume:
            raise ValueError('--auto cannot start a resumed session in a fresh worktree; use sc restart for an existing session')
    with codex_home(config_dir), contextlib.ExitStack() as allocation, contextlib.ExitStack() as locks:
        allocation.enter_context(lock('allocation'))
        locks.enter_context(shared_lock(a.name, base=True))
        existing = records()
        names = screen_names() | set(existing) | gemini_names() | unverified_names()
        sid_dir = Path.home() / '.local/share/wk-spawn/sid'
        names |= {p.stem for p in sid_dir.glob('*.sid')}
        name = allocate(a.name, names, a.suffix, a.exact_name)
        locks.enter_context(shared_lock(name))
        names |= set(records()) | screen_names() | gemini_names() | unverified_names() | {p.stem for p in sid_dir.glob('*.sid')}
        if name.casefold() in {n.casefold() for n in names}:
            raise ValueError(f'{name} is already registered; use sc restart or choose another name')
        with Admission(name, 'codex') as admission, UnusedCheckout(
                admission, RPCError, name, cwd) as checkout, RPC(start=True) as rpc:
            if a.auto:
                # The name is reserved by its own lock and the admission entry. Do not make
                # launches of other projects fail while a large checkout or a hook runs.
                allocation.close()
                cwd = checkout.create(cwd, lambda path: config_directory(a.config_dir, configured_config, allowed, path))
            params = {'cwd': cwd, 'approvalPolicy': 'never',
                      'sandbox': a.sandbox or ('danger-full-access' if a.auto else 'workspace-write')}
            if not a.resume:
                # A new conversation must not see a leftover scratch of an earlier same name.
                scratch.codex_retire(cwd, name)
            try:
                scratch.lineage_record(name)
            except Exception as exc:  # never block a launch on the rm-guard ledger
                print(f'WARN lineage record failed for {name}: {exc}', file=sys.stderr)
            params.update(scratch_params(name, cwd, params['sandbox']))
            params['config'].update(child_config(admission.child))
            if a.auto:
                protect_auto_env(params['config'], cwd)
            if a.resume:
                original = rpc.call('thread/read', {'threadId': a.resume, 'includeTurns': True})['thread']
                if Path(original['cwd']).resolve() != Path(cwd):
                    raise ValueError('resume ID belongs to a different cwd')
                if active_turn(original):
                    raise ValueError('resume source is running; wait or interrupt it first')
                if not a.fork and any(r['thread_id'] == a.resume for r in existing.values()):
                    raise ValueError('resume ID is already bound; use sc restart for its registered name')
                params['threadId'] = a.resume
                admission.attempted = True
                if a.fork:
                    result = rpc.call('thread/fork', params)
                else:
                    try:
                        result = resume_thread(rpc, params)
                    except SandboxNotApplied:
                        admission.attempted = False  # the thread stays with its other client
                        raise
            else:
                admission.attempted = True
                result = rpc.call('thread/start', params)
            checkout.started = True  # a thread now uses the directory
            tid = result['thread']['id']
            rpc.call('thread/name/set', {'threadId': tid, 'name': 'wk-' + name})
            record = {'agent': 'codex', 'name': name, 'thread_id': tid, 'cwd': cwd,
                      'sandbox': params['sandbox'], 'stopped': False, 'wk_child': admission.child, 'config_dir': config_dir,
                      'project_name': a.name, 'auto': a.auto, 'sandbox_explicit': a.sandbox is not None}
            # Publish the exact ID returned by Codex, never infer the most recent log.
            read(rpc, record)
            save(record)
            admission.commit()
            print(f'OK {name} {cwd} agent=codex thread={tid}')
    return 0


def status_record(rpc, record):
    try:
        thread = read(rpc, record)
        status = thread.get('status', {}).get('type', 'unknown')
        state = {'idle': 'idle', 'active': 'busy', 'notLoaded': 'stopped', 'systemError': 'error'}.get(status, status)
        if record['stopped']:
            state = 'stopped'
        return {'name': record['name'], 'agent': 'codex', 'session_id': record['thread_id'],
                'cwd': record['cwd'], 'state': state, 'confidence': 'high',
                'attention_required': state in {'error', 'unknown'}, 'work_active': status == 'active',
                'command_gate': {'decision': 'allow' if state == 'idle' else 'refuse'},
                'reason_codes': ['codex_' + status]}
    except Exception as error:
        return {'name': record['name'], 'agent': 'codex', 'state': 'unknown', 'confidence': 'low',
                'attention_required': True, 'work_active': None, 'command_gate': {'decision': 'refuse'},
                'reason_codes': [str(error)]}


def list_status(command, args, saved):
    if command == 'ls':
        old = shell(['ls'])
        if old.returncode:
            raise ValueError(old.stderr or old.stdout)
        if old.stdout.strip() and '(no ' not in old.stdout:
            print(old.stdout.rstrip())
        chosen = {n: r for n, r in saved.items() if not r['stopped']}
    else:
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
    rows = []
    for n, record in chosen.items():
        try:
            with codex_home(record.get('config_dir')), RPC() as rpc:
                rows.append(status_record(rpc, record))
        except Exception as error:
            rows.append({'name': n, 'agent': 'codex', 'state': 'unknown', 'confidence': 'low',
                         'attention_required': True, 'work_active': None,
                         'command_gate': {'decision': 'refuse'}, 'reason_codes': [str(error)]})
    if command == 'ls':
        for row in rows:
            print(f"wk-{row['name']}\t(codex: {row['state']})")
    else:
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
                print('\t'.join([row['name'], row['state'], row['confidence'],
                                 str(row['attention_required']), str(row['work_active']),
                                 row['command_gate']['decision'], ','.join(row['reason_codes'])]))
    return 0


def mobile(args, record):
    parser = argparse.ArgumentParser(prog='sc mobile')
    parser.add_argument('name')
    parser.add_argument('--status', action='store_true', help='observe without enabling remote control')
    parser.add_argument('--json', action='store_true')
    a = parser.parse_args(args)
    if record['stopped']:
        raise ValueError('session is stopped; use sc restart first')
    with RPC() as rpc:
        thread = read(rpc, record)
        if not a.status:
            rpc.call('remoteControl/enable', None)
        remote = rpc.call('remoteControl/status/read', {})
        deadline = time.monotonic() + 10
        while not a.status and remote['status'] == 'connecting' and time.monotonic() < deadline:
            time.sleep(.2)
            remote = rpc.call('remoteControl/status/read', {})
    ready = remote['status'] == 'connected' and bool(remote.get('environmentId'))
    result = {'name': record['name'], 'thread_id': record['thread_id'],
              'title': thread.get('name') or 'wk-' + record['name'],
              'server_name': remote.get('serverName'),
              'environment_id': remote.get('environmentId'),
              'remote_status': remote['status'], 'remote_ready': ready,
              'phone_verified': False}
    if a.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(f"{result['title']}\nthread: {result['thread_id']}\n"
              f"host: {result['server_name']}\nenvironment: {result['environment_id']}\n"
              f"remote: {result['remote_status']}")
        if ready:
            print('スマホでこの接続先の上記会話を開いてください。スマホでの送受信は未確認です。')
        else:
            print('この wk サーバーへのスマホ接続は未成立です。'
                  'アプリ側の接続成功は、このサーバーの接続成功を意味しません。')
    return 0 if ready else 2


def operate(command, args, record):
    name = record['name']
    if command == 'mobile':
        return mobile(args, record)
    if command == 'attach':
        if len(args) != 1:
            raise ValueError('usage: sc attach <name>')
        if record['stopped']:
            raise ValueError('session is stopped; use sc restart first')
        with RPC() as rpc:
            thread = read(rpc, record, turns=True)
            area = scratch_params(name, record['cwd'], record['sandbox'])
            if record.get('auto'):
                protect_auto_env(area['config'], record['cwd'])
            if record.get('wk_child'):
                area['config'].update(child_config(record['wk_child']))
            if not active_turn(thread):
                params = {'threadId': record['thread_id'], 'cwd': record['cwd'],
                          'sandbox': record['sandbox'], 'approvalPolicy': 'never'}
                # Overrides on an already loaded idle thread make Codex unload and reload it;
                # pass them only when the thread is not loaded and is loaded here anyway.
                if not_loaded(thread):
                    params.update(area)
                rpc.call('thread/resume', params)
        codex = os.environ.get('WK_CODEX_BIN') or shutil.which('codex')
        if os.environ.get('WK_CODEX_SOCKET'):
            raise ValueError('sc attach requires the default local Codex daemon')
        os.chdir(record['cwd'])
        os.execvp(codex, [codex, 'resume', '-C', record['cwd'],
                          '-s', record['sandbox'], '-a', 'never', *scratch_cli_args(area),
                          record['thread_id']])
    if command in {'url', 'select', 'archive', 'usage'}:
        raise ValueError(f'Codex {command} is not supported; use sc attach / sessions / capture')
    with contextlib.ExitStack() as operation, RPC(start=command == 'restart') as rpc:
        operation.enter_context(lock(name))
        # The record was read before the lock; another kill/restart may have finished since.
        if records().get(name) != record:
            raise ValueError(f'{name}: session changed while waiting for the operation; retry')
        thread = read(rpc, record, turns=True)
        tid = record['thread_id']
        if command in {'sessions', 'sess'}:
            if len(args) != 1:
                raise ValueError('usage: sc sessions <codex-name>')
            print(f'{name}\tcodex\t{tid}\t{record["cwd"]}')
        elif command == 'capture':
            if args[1:] not in ([], ['--history']):
                raise ValueError('usage: sc capture <codex-name>')
            for turn in thread.get('turns', []):
                for item in turn.get('items', []):
                    if item['type'] == 'agentMessage':
                        print(item.get('text', ''))
                    elif item['type'] == 'userMessage':
                        print('> ' + '\n'.join(c.get('text', '') for c in item.get('content', []) if c.get('type') == 'text'))
        elif command == 'restart':
            if len(args) != 1:
                raise ValueError('usage: sc restart <codex-name> (registered cwd is retained)')
            project_names = {name, record.get('project_name', name)}
            if 'project_name' not in record:
                base = re.fullmatch(r'(.+)-[0-9]+(?:_.+)?', name)
                if base:
                    project_names.add(base.group(1))
            for project_name in project_names:
                configured = project(project_name)[2]
                if configured and os.path.abspath(os.path.expanduser(configured)) != record.get('config_dir'):
                    print(f'WARNING {name}: projects.conf config_dir differs from the recorded account; using the recorded account', file=sys.stderr)
                    break
            if active_turn(thread):
                raise ValueError('Codex is working; wait or sc kill before restarting')
            # Only access that --auto granted is lowered, never a --sandbox the user chose.
            # Records without 'auto' predate dedicated worktrees and may come from either.
            if (record['sandbox'] == 'danger-full-access' and record.get('auto', True)
                    and not record.get('sandbox_explicit')
                    and not dedicated_auto_worktree(record['cwd'])):
                reason = ('not verified as a dedicated --auto worktree' if 'auto' in record else
                          'this older record does not show whether --auto or --sandbox granted danger-full-access')
                print(f'WARNING {name}: {reason}; restarting with workspace-write', file=sys.stderr)
                record.update(sandbox='workspace-write', auto=False)
            with Admission(name, 'codex', restart=True) as admission:
                if record['stopped']:
                    rpc.call('thread/unarchive', {'threadId': tid})
                area = scratch_params(name, record['cwd'], record['sandbox'])
                if record.get('auto'):
                    protect_auto_env(area['config'], record['cwd'])
                area['config'].update(child_config(admission.child))
                admission.attempted = True
                try:
                    resume_thread(rpc, {'threadId': tid, 'cwd': record['cwd'],
                                        'approvalPolicy': 'never', 'sandbox': record['sandbox'], **area})
                except SandboxNotApplied:
                    if record['stopped']:
                        rpc.call('thread/archive', {'threadId': tid})
                    # The previous state is known and still recorded, so a retry must stay possible.
                    admission.attempted = False
                    raise
                record['stopped'] = False
                record['wk_child'] = admission.child
                save(record)
                admission.commit()
            print(f'OK {name} {record["cwd"]} agent=codex thread={tid}')
        elif command == 'kill':
            if args[1:] not in ([], ['--hard']):
                raise ValueError('usage: sc kill <name> [--hard]')
            turn = active_turn(thread)
            if turn:
                rpc.call('turn/interrupt', {'threadId': tid, 'turnId': turn['id']})
                deadline = time.monotonic() + 15
                while active_turn(read(rpc, record, turns=True)):
                    if time.monotonic() > deadline:
                        raise ValueError('interruption not confirmed; binding left active')
                    time.sleep(.2)
            # Archiving unloads this thread only; never stop the shared daemon.
            rpc.call('thread/archive', {'threadId': tid})
            record['stopped'] = True
            save(record)
            print(f'stopped {name} (codex; history retained)')
        elif command in {'cmd', 'send'}:
            parser = argparse.ArgumentParser(prog='sc cmd')
            parser.add_argument('name')
            parser.add_argument('message')
            parser.add_argument('--wait', type=float, default=30)
            parser.add_argument('--no-queue', action='store_true',
                                help='refuse instead of queueing while Codex is working')
            a = parser.parse_args(args)
            if a.wait < 0:
                raise ValueError('--wait must be nonnegative')
            if not a.message.strip():
                raise ValueError('empty input is not a status probe; use sc status')
            if a.message.startswith('/'):
                raise ValueError('Codex slash commands require sc attach; sc cmd accepts text instructions')
            if record['stopped']:
                raise ValueError('session is stopped; use sc restart first')
            if active_turn(thread):
                if a.no_queue:
                    raise ValueError('Codex is working; message was not sent')
                refuse_wider_sandbox(rpc.call('thread/resume', {'threadId': tid}), record)
                message_id = queue_message(tid, a.message)
                operation.close()
                # codex queue only registers work; --wait never waits for a queued message.
                print(f'QUEUED {name} thread={tid} message={message_id}', flush=True)
                return 0
            params = {'threadId': tid, 'cwd': record['cwd'],
                      'sandbox': record['sandbox'], 'approvalPolicy': 'never'}
            if not_loaded(thread):
                params.update(scratch_params(name, record['cwd'], record['sandbox']))
                if record.get('auto'):
                    protect_auto_env(params['config'], record['cwd'])
                if record.get('wk_child'):
                    params['config'].update(child_config(record['wk_child']))
            refuse_wider_sandbox(rpc.call('thread/resume', params), record)
            turn = rpc.call('turn/start', {'threadId': tid, 'input': [{'type': 'text', 'text': a.message}]})['turn']
            # Waiting must not prevent a separate sc kill from interrupting this turn.
            operation.close()
            print(f'SENT {name} thread={tid} turn={turn["id"]}', flush=True)
            deadline = time.monotonic() + a.wait
            while a.wait and time.monotonic() < deadline:
                current = read(rpc, record, turns=True)
                done = next((t for t in current.get('turns', []) if t['id'] == turn['id']), None)
                if done and done['status'] != 'inProgress':
                    for item in done.get('items', []):
                        if item['type'] == 'agentMessage':
                            print(item.get('text', ''))
                    if done['status'] != 'completed':
                        raise ValueError(f"turn {done['status']}: {done.get('error')}")
                    return 0
                time.sleep(.3)
            print(f'RUNNING {name}; use sc status / sc capture to follow up')
        else:
            raise ValueError(f'unsupported Codex operation: {command}')
    return 0


def main(args):
    if not args or os.environ.get('WK_SKIP_CODEX') == '1':
        return PASS
    command, *args = args
    if command == 'kill' and args[:1] == ['--hard'] and len(args) == 2:
        args = [args[1], '--hard']
    if '-h' in args or '--help' in args:
        return PASS
    # Parse the nested command before considering any positional session name.
    # In particular, an existing Codex named "recover" must not intercept it.
    if command == 'sid':
        if len(args) == 2 and args[0] == 'recover' and args[1] in records():
            raise ValueError(f'sc sid recover is Claude-only; {args[1]} is registered '
                             f'to Codex; use sc sessions {args[1]}')
        return PASS
    # Read-only view of `sc new` launch diagnostics for screen sessions,
    # and the Claude Remote Control archiver (handles its own targeting).
    if command in {'launch-log', 'rc-archive'}:
        return PASS
    saved = records()
    if command in {'new', 'req'} and args and args[0] not in {'-h', '--help'}:
        name = args[0]
        agent = project(name)[1] or 'claude'
        if '--agent' in args:
            idx = args.index('--agent')
            if idx + 1 == len(args):
                raise ValueError('--agent requires claude, codex, gemini or agy')
            agent = args[idx + 1]
        if agent not in {'claude', 'codex', 'gemini', 'agy'}:
            raise ValueError('agent must be claude, codex, gemini or agy')
        if agent == 'codex':
            return start(args)
        if name in saved:
            raise ValueError(f'{name} is registered to Codex; use sc restart or a different name')
        return PASS
    if command == 'archive' and any(arg in saved for arg in args):
        raise ValueError('Codex archive summaries are not supported; use sc capture / sc kill')
    if command in {'ls', 'status'} and saved:
        return list_status(command, args, saved)
    if command == 'killall' and saved:
        if args not in ([], ['--hard']):
            raise ValueError('usage: sc killall [--hard]')
        for record in saved.values():
            if not record['stopped']:
                with codex_home(record.get('config_dir')):
                    operate('kill', [record['name'], *args], record)
        return shell(['killall', *args], capture=False).returncode
    if args and args[0] in saved:
        with codex_home(saved[args[0]].get('config_dir')):
            return operate(command, args, saved[args[0]])
    return PASS


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except AdmissionError as error:
        print(f'sc codex: {error}', file=sys.stderr)
        sys.exit(error.returncode)
    except (Exception, KeyboardInterrupt) as error:
        print(f'sc codex: {error}', file=sys.stderr)
        sys.exit(1)

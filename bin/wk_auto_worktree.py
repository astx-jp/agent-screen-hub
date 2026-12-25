#!/usr/bin/env python3
"""Create a fresh detached working copy for an unattended launch."""
import base64
import contextlib
import fcntl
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
import unicodedata
import uuid


GIT_OVERRIDES = ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR', 'GIT_INDEX_FILE',
                 'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES',
                 'GIT_PREFIX', 'GIT_SHALLOW_FILE', 'GIT_REPLACE_REF_BASE',
                 'GIT_GRAFT_FILE', 'GIT_IMPLICIT_WORK_TREE', 'GIT_NAMESPACE',
                 'GIT_CONFIG', 'GIT_CONFIG_PARAMETERS', 'GIT_CONFIG_COUNT',
                 'GIT_NO_REPLACE_OBJECTS')


def git_env(source=None):
    env = dict(os.environ if source is None else source)
    env['GIT_TERMINAL_PROMPT'] = '0'
    for name in GIT_OVERRIDES:
        env.pop(name, None)
    return env


DEFAULT_LIMIT = 300
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
RACE_TRIES = 8


@contextlib.contextmanager
def held_signals():
    """Handle signals only after the block, so that a half-done step is never abandoned.

    This replaces the handlers instead of blocking the signals: another thread would still receive
    a blocked signal, and a child would inherit the block.
    """
    arrived, old = [], {}
    try:
        for signum in SIGNALS:
            handler = signal.getsignal(signum)
            if handler not in (signal.SIG_IGN, None):  # children must inherit an ignored signal as ignored
                old[signum] = handler
                signal.signal(signum, lambda sig, frame: arrived.append(sig))
        yield
    finally:
        for signum in reversed(old):
            signal.signal(signum, old[signum])
        for signum in arrived:
            signal.raise_signal(signum)


def lost_race(message, attempt):
    """Whether git died reading a worktree that another process is adding or removing; waits before a retry."""
    if '/commondir' not in message or attempt + 1 >= RACE_TRIES:
        return False
    time.sleep(.05 * (attempt + 1))
    return True


def checkout_limit():
    value = os.environ.get('WK_AUTO_CHECKOUT_TIMEOUT_SEC', '')
    return int(value) if value.isdigit() and int(value) > 0 else DEFAULT_LIMIT


def actual_path(path):
    """Resolve links and, on macOS, use the case and normalization stored on disk."""
    path = Path(path).resolve(strict=True)
    if hasattr(fcntl, 'F_GETPATH'):
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            return path
        try:
            return Path(os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b'\0', 1)[0]))
        except OSError:
            return path
        finally:
            os.close(fd)
    return path


def run_git(directory, *args):
    """Run git in a session of its own, so that a closed terminal or Ctrl-C does not stop it halfway."""
    for attempt in range(RACE_TRIES):
        result = subprocess.run(['git', '-C', str(directory), *args], text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=git_env(), start_new_session=True)
        if not result.returncode or not lost_race(result.stderr, attempt):
            return result


def git_value(directory, *args):
    result = run_git(directory, *args)
    if result.returncode:
        raise ValueError('cannot verify --auto worktree')
    return result.stdout.rstrip('\n')


def worktree_parent(root):
    """Place worktrees beside the repository; for a submodule, beside its outermost superproject."""
    while True:
        outer = git_value(root, 'rev-parse', '--show-superproject-working-tree')
        if not outer:
            return root.parent
        root = actual_path(outer)


def stop_checkout(process, own_group):
    # The unreaped leader pins its process group until both signals are sent.
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            if own_group:
                os.killpg(process.pid, sig)
            else:
                process.send_signal(sig)
        except (ProcessLookupError, PermissionError):
            pass
        if sig == signal.SIGTERM:
            time.sleep(1)
    process.wait()


def add_worktree(directory, target, limit):
    # Without a limit the caller owns the process group and stops all of it (sc run).
    own_group = limit is not None
    # A file, not a pipe: a process left behind by a hook must not hold up the launch.
    # The reflog lets remove() see abandoned commits even where the repository keeps none.
    command = ['git', '-C', str(directory), '-c', 'core.logAllRefUpdates=true',
               'worktree', 'add', '--detach', str(target), 'HEAD']
    with tempfile.TemporaryFile() as output:
        process = None
        try:
            # An interruption inside Popen would leave a git that nobody stops.
            with held_signals():
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                           env=git_env(), start_new_session=own_group)
            process.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            stop_checkout(process, own_group)
            raise ValueError(f'cannot create --auto worktree: checkout did not finish within {limit}s'
                             ' (WK_AUTO_CHECKOUT_TIMEOUT_SEC changes the limit)')
        except BaseException:
            if process:
                stop_checkout(process, own_group)
            raise
        if process.returncode:
            output.seek(0)
            raise ValueError('cannot create --auto worktree: '
                             + output.read().decode(errors='replace').strip())


def add_worktree_retrying(directory, target, limit):
    started = time.monotonic()
    for attempt in range(RACE_TRIES):
        try:
            return add_worktree(directory, target, limit if not attempt or limit is None else
                                max(int(limit - (time.monotonic() - started)), 1))
        except ValueError as exc:
            # A target that exists was at least partly checked out; leave that failure to the caller.
            if target.exists() or not lost_race(str(exc), attempt):
                raise


@held_signals()
def discard(directory, target):
    """Drop a worktree whose creation failed. Its path was never handed to anyone."""
    def remove_registered():
        # Twice: an interrupted "worktree add" leaves the entry locked.
        return run_git(directory, 'worktree', 'remove', '--force', '--force', str(target))
    result = remove_registered()
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
        result = remove_registered()
    listed = run_git(directory, 'worktree', 'list', '--porcelain')
    if target.exists() or listed.returncode or target.name[-32:] in listed.stdout:
        return result.stderr.strip() or 'worktree is still registered'
    return ''


def create(directory, validate=None, limit=None):
    directory = actual_path(directory)
    root_result = run_git(directory, 'rev-parse', '--show-toplevel')
    if root_result.returncode:
        raise ValueError('--auto requires a Git repository with a committed HEAD')
    root = actual_path(root_result.stdout.rstrip('\n'))
    relative = directory.relative_to(root)
    target = worktree_parent(root) / (root.name + '-wk-auto-' + uuid.uuid4().hex)
    if validate:
        validate(str(target / relative))
    if relative != Path('.') and run_git(directory, 'cat-file', '-e', 'HEAD:' + relative.as_posix()).returncode:
        raise ValueError(f'requested directory is not tracked in HEAD: {relative}')
    try:
        add_worktree_retrying(directory, target, limit)
        result = target / relative
        if not result.is_dir():
            raise ValueError(f'worktree created at {target}, but requested directory is not tracked in HEAD: {relative}')
        result = actual_path(result)
        try:
            result.relative_to(actual_path(target))
        except ValueError as exc:
            raise ValueError(f'worktree created at {target}, but requested directory resolves outside it: {relative}') from exc
        return str(result)
    except BaseException as exc:
        problem = discard(directory, target)
        if problem:
            raise ValueError(f'{exc}; cleanup failed for {target}: {problem}') from exc
        raise


def common_dir(directory):
    return (directory / git_value(directory, 'rev-parse', '--git-common-dir')).resolve()


def verify(source, target):
    source, target = actual_path(source), actual_path(target)
    source_root = actual_path(git_value(source, 'rev-parse', '--show-toplevel'))
    target_root = actual_path(git_value(target, 'rev-parse', '--show-toplevel'))
    # Git stores the new name in NFC even when the repository name is NFD.
    def nfc(name):
        return unicodedata.normalize('NFC', name)
    pattern = re.escape(nfc(source_root.name) + '-wk-auto-') + r'[0-9a-f]{32}'
    # The committed path can be a link inside the worktree, as create() allows.
    expected = target_root / source.relative_to(source_root)
    if (target_root.parent != worktree_parent(source_root) or not re.fullmatch(pattern, nfc(target_root.name))
            or not expected.is_dir() or actual_path(expected) != target
            or common_dir(source) != common_dir(target)):
        raise ValueError('launched directory is not the expected --auto worktree')


def dedicated(directory):
    """Accept only a directory inside a linked worktree that --auto created."""
    directory = actual_path(directory)
    root = actual_path(git_value(directory, 'rev-parse', '--show-toplevel'))
    git_dir = Path(git_value(directory, 'rev-parse', '--absolute-git-dir')).resolve()
    if not re.fullmatch(r'.+-wk-auto-[0-9a-f]{32}', root.name) or git_dir == common_dir(directory):
        raise ValueError(f'not a dedicated --auto worktree: {directory}')
    # A copied worktree still points at the original entry, whose back link differs.
    registered = git_dir / (git_dir / 'gitdir').read_text().rstrip('\n')
    if not registered.exists() or not os.path.samefile(registered, root / '.git'):
        raise ValueError(f'not a registered --auto worktree: {directory}')


def launching_file(name):
    """The directory of a launch that has no session record yet (sc new writes the same file)."""
    return Path.home() / '.local/share/wk-spawn/sid' / (name + '.launching')


def record_launch(name, directory):
    path = launching_file(name)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(f'{path.name}.tmp.{os.getpid()}')
    temporary.write_text(f'{directory}\n')
    os.replace(temporary, path)


def records(folder, suffix=''):
    """List a record folder. Unlike Path.glob, only a folder that does not exist counts as empty."""
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        if os.path.islink(folder):
            raise
        return []
    return [folder / name for name in names if name.endswith(suffix)]


def recorded_dir(record, path):
    """A record that names no directory may belong to a session in any worktree."""
    if not isinstance(path, str) or not path.startswith('/'):
        raise ValueError(f'no directory in {record}')
    return path


def recorded_paths():
    """Yield (what, path) for every recorded job and session, including the ones that have ended."""
    shared = Path.home() / '.local/share/wk-spawn'
    state = Path(os.environ.get('WK_SPAWN_BASE') or shared)
    # In the order a launch moves through them: queued, claimed by the spawner, launching, session record.
    # Each record is written before the previous one is removed, so none is missed in between.
    for kind in ('.req', '.claimed'):
        for request in records(state / 'requests', kind):
            with contextlib.suppress(FileNotFoundError):  # just moved on
                _, _, arguments = request.read_text().rstrip('\n').partition('\t')
                if arguments.startswith('@argv-v1 '):
                    arguments = base64.b64decode(arguments.split(' ', 1)[1]).decode().split('\0')
                else:
                    arguments = arguments.split()
                for argument in arguments:
                    if argument.startswith('/'):
                        yield f'queued request {request.stem}', argument
    for run in records(state / 'runs'):
        # A folder without a request is a run being created, whose directory is not known yet.
        with contextlib.suppress(NotADirectoryError):  # a stray file
            job = json.loads((run / 'request.json').read_text())
            yield f'run {run.name}', recorded_dir(run, job.get('dir'))
            if job.get('baseline'):
                yield f'run {run.name}', recorded_dir(run, job['baseline'])
    # Kept when a launch ends without a session record although its agent may have run.
    for record in records(shared / 'sid', '.launching'):
        with contextlib.suppress(FileNotFoundError):
            yield f'starting session {record.stem}', recorded_dir(record, record.read_text().rstrip('\n'))
    # Directories given to a session besides its working directory; written before the launch.
    for record in records(shared / 'sid', '.dirs'):
        with contextlib.suppress(FileNotFoundError):
            for path in record.read_text().split('\0')[:-1]:
                yield f'session {record.stem}', recorded_dir(record, path)
    for record in records(shared / 'sid', '.sid'):
        with contextlib.suppress(FileNotFoundError):
            yield f'session {record.stem}', recorded_dir(record, (record.read_text().rstrip('\n').split('\t') + [''])[1])
    for agent in ('codex', 'gemini'):
        folder = Path(os.environ.get(f'WK_{agent.upper()}_STATE_DIR') or shared / agent)
        for record in records(folder, '.json'):
            with contextlib.suppress(FileNotFoundError):
                yield f'session {record.stem}', recorded_dir(record, json.loads(record.read_text()).get('cwd'))


def user_of(root):
    """Name a job or session that was given a directory in this worktree, or return ''."""
    root = actual_path(root)
    for what, path in recorded_paths():
        try:
            path = actual_path(path)
        except (FileNotFoundError, NotADirectoryError):
            path = Path(path).resolve()
        if path == root or root in path.parents:
            return what
    return ''


@held_signals()
def remove(source, target, base=None):
    """Remove an --auto worktree only when no work would be lost with it.

    Every caller, before or after an agent ran, goes through this one check. base is the commit
    the worktree was created at; without it, the oldest entry of the worktree's own reflog is used.
    """
    def git(directory, *args, timeout=60):
        for attempt in range(RACE_TRIES):
            try:
                result = subprocess.run(['git', '-C', str(directory), '-c', 'core.fsmonitor=false', *args],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        text=True, env=git_env(), start_new_session=True, timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                raise ValueError(f'worktree kept because git {args[0]} did not finish: {target}') from exc
            if not result.returncode or not lost_race(result.stderr, attempt):
                break
        if result.returncode:
            raise ValueError(f'worktree kept because git {args[0]} failed: {target}: {result.stderr.strip()}')
        return result.stdout.rstrip('\n')
    verify(source, target)
    root = git(target, 'rev-parse', '--show-toplevel')
    head = git(target, 'rev-parse', 'HEAD')
    # Ignored files are not in any commit either, so they count as work.
    if git(target, 'status', '--porcelain', '--untracked-files=all', '--ignored', '--ignore-submodules=none'):
        raise ValueError(f'worktree kept because it contains changes: {root}')
    # Status skips skip-worktree (S) and assume-unchanged (lowercase) files, so their edits are unknown.
    # ls-files lists only the current directory, unlike status.
    if any(not line.startswith('H ') for line in git(root, 'ls-files', '-v').splitlines()):
        raise ValueError('worktree kept because changes to skip-worktree or assume-unchanged files'
                         f' cannot be checked: {root}')
    # Status does not look inside a submodule that is not initialized, and removal deletes its folder.
    for entry in git(root, 'ls-files', '--stage', '-z').split('\0'):
        details, _, path = entry.partition('\t')
        if details.startswith('160000 ') and os.path.lexists(module := os.path.join(root, path)):
            if not os.path.isdir(module) or os.listdir(module):
                raise ValueError(f'worktree kept because submodule folder {path} is not empty: {root}')
    # The reflog also finds commits left behind by checking out the base again.
    visited = git(target, 'log', '-g', '--format=%H', 'HEAD').split()
    # The first entry of a complete reflog starts from the null ID. Reftable has no such file to check.
    reflog = Path(git(root, 'rev-parse', '--path-format=absolute', '--git-path', 'logs/HEAD'))
    if not visited or (reflog.is_file() and reflog.read_bytes().split(b' ', 1)[0].strip(b'0')):
        raise ValueError(f'worktree kept because its reflog cannot show whether commits were left behind: {root}')
    base = base or visited[-1]
    if (head != base or set(visited) - {base}
            or run_git(target, 'symbolic-ref', '-q', 'HEAD').returncode == 0):
        raise ValueError(f'worktree kept because it contains commits or a branch: {root}')
    # An agent can hand its directory to another job or session, whose work may appear at any time.
    # Last, because the record stays after that job ends: this also finds one that ran during the checks above.
    try:
        user = user_of(root)
    except (OSError, ValueError, AttributeError) as exc:
        raise ValueError(f'worktree kept because the records of other jobs cannot be read: {root}: {exc}') from exc
    if user:
        raise ValueError(f'worktree kept because {user} uses it or used it: {root}')
    # Without --force, git checks again and refuses if files appeared meanwhile.
    git(source, 'worktree', 'remove', root, timeout=None)


def interrupt(sig, frame):
    for name in SIGNALS:
        signal.signal(name, signal.SIG_IGN)
    raise ValueError('--auto worktree creation was interrupted')


if __name__ == '__main__':
    try:
        if sys.argv[1] == '--verify':
            verify(sys.argv[2], sys.argv[3])
        elif sys.argv[1] == '--dedicated':
            dedicated(sys.argv[2])
        elif sys.argv[1] == '--remove':
            remove(sys.argv[2], sys.argv[3])
        else:
            for signum in SIGNALS:
                signal.signal(signum, interrupt)
            limited = sys.argv[1] == '--limited'
            created = create(sys.argv[2 if limited else 1], limit=checkout_limit() if limited else None)
            # From here on the caller owns the worktree and must learn its path.
            for signum in SIGNALS:
                signal.signal(signum, signal.SIG_IGN)
            print(created)
    except (OSError, ValueError) as exc:
        print('sc: ' + str(exc), file=sys.stderr)
        sys.exit(1)

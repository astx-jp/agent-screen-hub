#!/usr/bin/env python3
"""Scratch areas that wk creates under /private/tmp/claude-<uid>/.

Layout (root = WK_CLAUDE_TMP_ROOT, default /private/tmp/claude-<uid>):
  <root>/<project>/<session-uuid>/scratchpad   Claude Code's own area (never touched here)
  <root>/<project>/<wk name>/scratchpad        Codex child session (created by wk-codex.py)
  <root>/<project>/<wk name>.retired-<time>    previous area of a reused Codex name
  <root>/wk/                                   wk's own temp files when no caller scratchpad
<project> follows Claude Code: the absolute launch directory with every
non-alphanumeric character replaced by '-'.

CLI: wk_scratch.py cleanup   (run by wk new / wk archive)
"""
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time

UUID = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z')
WK_NAME = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_-]*\Z')
RETIRED = re.compile(r'([A-Za-z0-9_][A-Za-z0-9_-]*)\.retired-\d{14}(?:\.\d+)?\Z')
PROTECTED = {'cc-socks', 'wk'}


def root():
    return Path(os.environ.get('WK_CLAUDE_TMP_ROOT') or f'/private/tmp/claude-{os.getuid()}')


def retention_days():
    value = os.environ.get('WK_SCRATCH_RETENTION_DAYS', '7')
    return int(value) if value.isdigit() else 7


def project_slug(path):
    """Same rule as Claude Code: every non-alphanumeric character becomes '-'."""
    return re.sub(r'[^A-Za-z0-9]', '-', str(path))


def private_dir(path):
    """Create path (and missing parents) with 0700; refuse symlinks and foreign owners."""
    if path.is_symlink():
        raise ValueError(f'scratch path is a symlink: {path}')
    old = os.umask(0o077)
    try:
        path.mkdir(parents=True, exist_ok=True)
    finally:
        os.umask(old)
    if path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.getuid():
        raise ValueError(f'scratch path is not a private directory: {path}')
    return path


def codex_area(cwd, name):
    if not WK_NAME.fullmatch(name) or UUID.fullmatch(name):
        raise ValueError(f'invalid wk name for a scratch area: {name}')
    return root() / project_slug(cwd) / name


def codex_prepare(cwd, name):
    """<root>/<project>/<name>/scratchpad, every created level 0700."""
    private_dir(root())
    area = private_dir(codex_area(cwd, name))
    return private_dir(area / 'scratchpad')


def codex_retire(cwd, name):
    """Rename an existing area to <name>.retired-<time> so a new conversation starts empty."""
    area = codex_area(cwd, name)
    if area.is_symlink() or not area.is_dir():
        return None
    dest = area.with_name(f"{name}.retired-{time.strftime('%Y%m%d%H%M%S')}")
    if dest.exists():
        dest = dest.with_name(f'{dest.name}.{os.getpid()}')
    os.rename(area, dest)
    os.utime(dest)  # retention counts from retirement
    return dest


def codex_instructions(path):
    return ('一時ファイル・作業用ファイルは /tmp 直下などに置かず、このセッション専用のスクラッチ $WK_SCRATCH'
            f'（={path}、$TMPDIR と同じ）を使うこと。mktemp 等も既定で $TMPDIR を使うので -p/-t で /tmp を'
            '明示しない。成果物として残すものはリポジトリ等の本来の場所へ書く'
            f'（scratch は最終更新から{retention_days()}日を過ぎると自動削除されうる）。')


class Deadline(Exception):
    """cleanup ran out of its time budget; the rest is left for the next run."""


def _check_deadline(deadline):
    if deadline is not None and time.monotonic() > deadline:
        raise Deadline


def newest_mtime(path, limit=None, deadline=None):
    """Latest mtime in the tree, without following symlinks.

    With limit, returns as soon as an entry at or after limit is seen (callers only need to
    know whether the tree is older than limit). With deadline (time.monotonic), raises Deadline.
    """
    newest = os.lstat(path).st_mtime
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        _check_deadline(deadline)
        for entry in dirnames + filenames:
            try:
                newest = max(newest, os.lstat(os.path.join(dirpath, entry)).st_mtime)
            except OSError:
                pass
        if limit is not None and newest >= limit:
            return newest
    return newest


def codex_records(state_dir):
    """{name: running?} from wk-codex binding records."""
    result = {}
    if state_dir.is_dir():
        for path in state_dir.glob('*.json'):
            try:
                value = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(value, dict) and value.get('name') == path.stem:
                result[path.stem] = not value.get('stopped', False)
    return result


def _is_real_dir(path):
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def _remove(path, base):
    """Delete path only if it is a real directory strictly inside base."""
    if os.path.dirname(os.path.abspath(path)) != os.path.abspath(base) or not _is_real_dir(path):
        return False
    shutil.rmtree(path)
    return True


def cleanup(state_dir=None, now=None, budget=None):
    """Remove expired wk-made areas. UUID-named (Claude) areas and cc-socks are never touched.

    budget (seconds) caps the run; what is left is picked up by the next cleanup.
    """
    return _cleanup_run(state_dir, now, budget)[0]


def _cleanup_run(state_dir=None, now=None, budget=None):
    """(removed, completed): completed is False when the budget cut the run short."""
    deadline = time.monotonic() + budget if budget else None
    removed = []
    try:
        _cleanup(removed, state_dir, now, deadline)
    except Deadline:
        return removed, False
    return removed, True


def cleanup_enabled():
    """WK_SCRATCH_CLEANUP=0 stops `wk_scratch.py cleanup` (tests set it so the real temp root
    is never swept). cleanup() itself is not affected."""
    return os.environ.get('WK_SCRATCH_CLEANUP', '1') != '0'


def cleanup_interval():
    """Seconds after a complete run during which `cleanup` skips the scan (default 3600).

    Listing the temp root costs seconds (another system keeps ~10^6 entries in one directory),
    and wk new / wk archive call cleanup every time. Retention is days, so running at most once
    an interval changes only when an expired area goes, never which areas go.
    """
    value = os.environ.get('WK_SCRATCH_CLEANUP_INTERVAL', '')
    try:
        return max(0.0, float(value)) if value else 3600.0
    except ValueError:
        return 3600.0


def _cleanup(removed, state_dir, now, deadline):
    base = root()
    if not _is_real_dir(base):
        return
    state_dir = state_dir or Path(os.environ.get('WK_CODEX_STATE_DIR')
                                  or str(Path.home() / '.local/share/wk-spawn/codex'))
    records = codex_records(Path(state_dir))
    limit = (now or time.time()) - retention_days() * 86400
    for project in sorted(os.listdir(base)):
        _check_deadline(deadline)
        project_path = os.path.join(base, project)
        if project in PROTECTED or not _is_real_dir(project_path):
            continue
        try:
            entries = sorted(os.listdir(project_path))
        except OSError:
            continue
        for entry in entries:
            _check_deadline(deadline)
            if UUID.fullmatch(entry):
                continue
            # 名前で対象を絞ってから lstat する(他システムの巨大ディレクトリ、例: 92万件の
            # *-writer-locks で全件 lstat しないため)。
            if RETIRED.fullmatch(entry):
                pass
            elif entry in records and WK_NAME.fullmatch(entry):
                if records[entry]:
                    continue  # running Codex session
            else:
                continue
            path = os.path.join(project_path, entry)
            if not _is_real_dir(path):
                continue
            if newest_mtime(path, limit, deadline) < limit and _remove(path, project_path):
                removed.append(path)
    own = os.path.join(base, 'wk')
    if _is_real_dir(own):
        for entry in sorted(os.listdir(own)):
            _check_deadline(deadline)
            path = os.path.join(own, entry)
            try:
                info = os.lstat(path)
            except OSError:
                continue
            old = (newest_mtime(path, limit, deadline) if stat.S_ISDIR(info.st_mode) else info.st_mtime) < limit
            if not old:
                continue
            if stat.S_ISDIR(info.st_mode):
                if _remove(path, own):
                    removed.append(path)
            else:
                os.unlink(path)
                removed.append(path)


UUID = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z')
CHILD_KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*\Z')


def lineage_file():
    return Path(os.environ.get('WK_LINEAGE_FILE') or Path.home() / '.claude/state/session-lineage.json')


def lineage_record(child, parent=None):
    """Record {child: parent} in session-lineage.json, which rm_f_session_scope_guard.py reads.

    child is a Claude session id or a Codex wk name; parent defaults to the calling Claude
    session (CLAUDE_CODE_SESSION_ID). Without a parent (launchd, a terminal) nothing is written.
    Returns True when the ledger holds the record afterwards.
    """
    import fcntl
    import tempfile
    parent = parent if parent is not None else os.environ.get('CLAUDE_CODE_SESSION_ID', '')
    if not UUID.match(parent or '') or not CHILD_KEY.match(child or '') or child == parent:
        return False
    path = lineage_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            data = {}
        if not isinstance(data, dict):
            raise ValueError(f'{path} is not a JSON object')
        if data.get(child) == parent:
            return True
        data[child] = parent
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.name}.')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise
    return True


def main(args):
    if args == ['cleanup']:
        if not cleanup_enabled():
            return 0
        import fcntl
        lock_path = Path(os.environ.get('WK_SCRATCH_CLEANUP_LOCK')
                         or str(Path.home() / '.local/share/wk-spawn/scratch-cleanup.lock'))
        stamp = lock_path.with_name(lock_path.name + '.done')
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, 'a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return 0  # another cleanup is running; skip instead of piling up
            try:
                if time.time() - stamp.stat().st_mtime < cleanup_interval():
                    return 0  # a complete run happened recently; skip the costly scan
            except OSError:
                pass
            # 非同期実行なので長めでよい。短すぎると巨大ディレクトリ(listdir だけで数十秒)の
            # 手前で毎回打ち切られ、並びが後ろの project に永久に届かない。
            budget = float(os.environ.get('WK_SCRATCH_CLEANUP_BUDGET') or 300)
            removed, completed = _cleanup_run(budget=budget)
            for path in removed:
                print(f'removed {path}')
            if completed:  # a run cut short leaves the rest to the very next cleanup
                stamp.touch()
                os.utime(stamp)
        return 0
    if len(args) == 2 and args[0] == 'lineage':
        try:
            lineage_record(args[1])
        except Exception as exc:  # the ledger only widens rm -f permissions; never block a launch
            print(f'WARN lineage record failed for {args[1]}: {exc}', file=sys.stderr)
        return 0
    print('usage: wk_scratch.py cleanup | lineage <child>', file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

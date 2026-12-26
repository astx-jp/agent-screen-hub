"""Read-only weekly aggregates of published sc run records."""
import argparse
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
from typing import Optional

JST = timezone(timedelta(hours=9))
WEEK = timedelta(days=7)
LIMIT = 16 * 1024 * 1024
STATES = ('ok', 'error', 'timeout', 'limit', 'interrupted', 'verify_failed')
COLUMNS = ('input', 'output', 'cache_read', 'cache_write')
IO = ('input_tokens', 'output_tokens')
KEYS = {
    'claude': IO + ('cache_read_input_tokens', 'cache_creation_input_tokens'),
    'codex': IO + ('cached_input_tokens', 'cache_write_input_tokens'),
    'gemini': IO,
    'agy': IO + ('cache_read_tokens',),
}
AGENTS = (*KEYS, 'unknown')


def monday(day):
    return day - timedelta(days=day.weekday())


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's default errors can echo arbitrary input.
        self.print_usage(sys.stderr)
        self.exit(2, 'sc stats: invalid arguments (see --help)\n')


def options(now):
    parser = Parser(prog='sc stats', allow_abbrev=False,
                    description='Summarize sc run requests by estimated week (JST, Monday start).')
    parser.add_argument('--week', metavar='YYYY-MM-DD', help='date in the last week to show')
    parser.add_argument('--weeks', metavar='N', help='1–52 weeks (default 5, or 1 with --week)')
    parser.add_argument('--json', action='store_true', help='print JSON')
    args = parser.parse_args()
    current = monday(now.date())
    end = current
    try:
        if args.week is not None:
            if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', args.week):
                raise ValueError
            end = monday(date.fromisoformat(args.week))
        n = 1 if args.week else 5
        if args.weeks is not None:
            if not re.fullmatch('[0-9]+', args.weeks):
                raise ValueError
            n = int(args.weeks)
        if not 1 <= n <= 52 or end > current:
            raise ValueError
        return end - (n - 1) * WEEK, n, args.json
    except (ValueError, OverflowError):
        parser.error('invalid date or range')


@contextmanager
def directory(name, parent=None):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def metadata(folder, name):
    try:
        return os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return None


def read_object(folder, name, info):
    if not stat.S_ISREG(info.st_mode):
        return None, 'not_regular'
    if info.st_size > LIMIT:
        return None, 'too_large'
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        with os.fdopen(fd, 'rb') as stream:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
                return None, 'changed'
            raw = stream.read(info.st_size + 1)
        if len(raw) > LIMIT:
            return None, 'too_large'
        if len(raw) != info.st_size:
            return None, 'changed'
        obj = json.loads(raw.decode('utf-8'))
    except OSError:
        return None, 'unreadable'
    except (ValueError, RecursionError):
        return None, 'invalid_json'
    if not isinstance(obj, dict):
        return None, 'not_object'
    return obj, None


def read_result(folder, name):
    try:
        info = metadata(folder, 'result.json')
    except OSError:
        return None, 'unreadable'
    if info is None:
        return None, 'missing'
    result, error = read_object(folder, 'result.json', info)
    if error:
        return None, error
    if type(result.get('v')) is not int or result['v'] != 1:
        return None, 'version'
    if result.get('id') != name:
        return None, 'id_mismatch'
    if result.get('status') not in STATES:
        return None, 'status'
    return result, None


def agent_name(request, result, problems):
    a, b = request.get('agent'), result.get('agent')
    if any(x is not None and (not isinstance(x, str) or x not in KEYS) for x in (a, b)):
        problems['unknown_agent'] += 1
        return 'unknown'
    if a and b and a != b:
        problems['agent_mismatch'] += 1
        return 'unknown'
    return b or a or 'unknown'


def verification(status, request, result, problems):
    history = result.get('verify')
    if isinstance(history, list):
        requested = True
    else:
        if 'verify' in result:
            problems['invalid_verify'] += 1
        history = []
        command = (request or {}).get('verify')
        if command is not None and not (isinstance(command, str) and command.strip()):
            problems['invalid_verify_command'] += 1
            requested = None
        else:
            requested = None if request is None else command is not None
    if not requested:
        return requested, None, False
    decisions = [step.get('decision') if isinstance(step, dict) else None for step in history]
    if any(d not in ('pass', 'repair', 'hold') for d in decisions):
        problems['invalid_decision'] += 1
    if status == 'verify_failed':
        return True, 'failed', decisions[-1:] == ['hold']
    if status == 'ok' and decisions[-1:] == ['pass']:
        if len(decisions) == 1:
            return True, 'first_pass', False
        if all(d == 'repair' for d in decisions[:-1]):
            return True, 'pass_after_repair', False
    return True, 'other', False


def token_values(agent, requested, result, problems):
    if agent == 'unknown':
        return {}
    if 'usage_total' in result:
        usage = result['usage_total']
    elif requested is False and 'turn_usage' not in result and 'verify' not in result:
        usage = result.get('usage')
    else:
        return {}
    if usage is None:
        return {}
    if not isinstance(usage, dict) or not any(k in usage for k in KEYS[agent]):
        problems['unknown_usage_shape'] += 1
        return {}
    values = {}
    for column, key in zip(COLUMNS, KEYS[agent]):
        value = usage.get(key)
        if type(value) is int and value >= 0:
            values[column] = value
        elif value is not None:
            problems['invalid_' + column] += 1
    return values


@dataclass
class Run:
    agent: str
    auto: Optional[bool]
    verify: Optional[bool]
    status: str
    outcome: Optional[str]
    hold: bool
    seconds: Optional[float]
    tokens: dict


def classify(folder, name, info, problems):
    request, error = read_object(folder, 'request.json', info)
    if error:
        problems['request_' + error] += 1
    result, error = read_result(folder, name)
    if error == 'missing':
        status = 'missing_result'
    elif error:
        problems['result_' + error] += 1
        status = 'invalid_result'
    else:
        status = result['status']
    result = result or {}
    agent = agent_name(request or {}, result, problems)
    auto = (request or {}).get('auto')
    if auto is not None and type(auto) is not bool:
        problems['invalid_auto'] += 1
        auto = None
    requested, outcome, hold = verification(status, request, result, problems)
    seconds = result.get('duration_s') if status == 'ok' else None
    if seconds is not None:
        try:
            if type(seconds) not in (int, float) or seconds < 0 or not math.isfinite(seconds):
                seconds = None
        except OverflowError:
            seconds = None
        if seconds is None:
            problems['invalid_duration'] += 1
    tokens = token_values(agent, requested, result, problems)
    return Run(agent, auto, requested, status, outcome, hold, seconds, tokens)


def scan_folder(folder, name, start_ns, now_ns, weeks, store, problems):
    info = metadata(folder, 'request.json')
    if info is None:
        result = metadata(folder, 'result.json')
        if result is None:
            store['empty_run'] += 1
        elif stat.S_ISREG(result.st_mode):
            store['orphan_result'] += 1
        else:
            store['result_not_regular'] += 1
        return
    if not stat.S_ISREG(info.st_mode):
        store['request_not_regular'] += 1
        return
    index = (info.st_mtime_ns - start_ns) // (WEEK.days * 86400 * 10**9)
    if 0 <= index < len(weeks) and info.st_mtime_ns <= now_ns:
        weeks[index].add(classify(folder, name, info, problems))


def scan(base, start, now, weeks, store, problems):
    start_ns = int(datetime.combine(start, datetime.min.time(), JST).timestamp()) * 10**9
    now_ns = int(now.replace(microsecond=0).timestamp()) * 10**9 + now.microsecond * 1000
    try:
        with directory(base) as root, directory('runs', root) as runs:
            with os.scandir(runs) as entries:
                for entry in entries:
                    if not re.fullmatch('run-[0-9a-f]{32}', entry.name):
                        continue
                    try:
                        if entry.is_symlink():
                            store['run_symlink'] += 1
                        elif entry.is_dir(follow_symlinks=False):
                            with directory(entry.name, runs) as folder:
                                scan_folder(folder, entry.name, start_ns, now_ns, weeks, store, problems)
                    except OSError:
                        store['unreadable_run'] += 1
    except FileNotFoundError:
        store['no_store'] += 1


def median(values):
    if not values:
        return None
    values.sort()
    mid = len(values) // 2
    if len(values) % 2:
        return values[mid]
    a, b = values[mid - 1:mid + 1]
    # Keep a midpoint like 1.0005 on the correct side of the display tie.
    return float((Decimal(str(a)) + Decimal(str(b))) / 2)


class Row:
    def __init__(self):
        self.counts = Counter()
        self.seconds = []
        self.sums = Counter()
        self.samples = Counter()

    def add(self, run, *, tokens=True):
        self.counts['requests'] += 1
        self.counts[run.status] += 1
        if run.seconds is not None:
            self.seconds.append(run.seconds)
        if run.verify:
            self.counts['requested'] += 1
            self.counts[run.outcome] += 1
            self.counts['hold'] += int(run.hold)
        if tokens:
            self.sums.update(run.tokens)
            self.samples.update(run.tokens.keys())
            if 'input' in run.tokens and 'output' in run.tokens:
                self.counts['paired'] += 1

    def summary(self, tokens=True):
        c = self.counts
        n = c['requests']
        states = {s: c[s] for s in STATES}
        verification = ('requested', 'first_pass', 'pass_after_repair', 'failed', 'hold', 'other')
        data = dict(requests=n, terminal=sum(states.values()), status=states,
                    missing_result=c['missing_result'], invalid_result=c['invalid_result'],
                    ok_rate=c['ok'] / n if n else None,
                    ok_duration_s=dict(median=median(self.seconds), n=len(self.seconds)),
                    verification={key: c[key] for key in verification})
        if tokens:
            data['tokens'] = {key: dict(sum=self.sums.get(key), n=self.samples[key])
                              for key in COLUMNS}
            data['tokens']['paired_n'] = c['paired']
        return data


class Week:
    def __init__(self):
        self.total = Row()
        self.agents = {}
        self.groups = {}

    def add(self, run):
        self.total.add(run, tokens=False)
        if run.agent not in self.agents:
            self.agents[run.agent] = Row()
        self.agents[run.agent].add(run)
        key = (run.agent, run.auto, run.verify)
        if key not in self.groups:
            self.groups[key] = Row()
        self.groups[key].add(run)

    def summary(self, start, current):
        agents = {a: self.agents[a].summary() for a in AGENTS if a in self.agents}
        groups = []
        for agent in agents:
            for auto in (False, True, None):
                for verify in (False, True, None):
                    row = self.groups.get((agent, auto, verify))
                    if row:
                        groups.append(dict(agent=agent, auto=auto, verify=verify, **row.summary()))
        return dict(start=start.isoformat(), end_exclusive=(start + WEEK).isoformat(),
                    current=start == current, total=self.total.summary(tokens=False),
                    agents=agents, groups=groups)


def aggregate(base, start, n, now):
    weeks = [Week() for _ in range(n)]
    store, problems = Counter(), Counter()
    scan(base, start, now, weeks, store, problems)
    partial = bool(store.keys() - {'no_store', 'empty_run'} or
                   problems.keys() - {'unknown_usage_shape'})
    return dict(v=1, observed_at=now.isoformat(), timezone='Asia/Tokyo',
                week_basis='request_mtime',
                weeks=[w.summary(start + i * WEEK, monday(now.date())) for i, w in enumerate(weeks)],
                diagnostics=dict(store=dict(sorted(store.items())),
                                 period=dict(sorted(problems.items()))), partial=partial)


def rounded(value, places):
    with localcontext() as ctx:
        ctx.rounding = ROUND_HALF_UP
        return format(Decimal(str(value)), f'.{places}f')


def row_text(label, row):
    n, states = row['requests'], row['status']
    rate = '—' if not n else f"{states['ok']}/{n} ({rounded(Decimal(states['ok'] * 100) / n, 1)}%)"
    d = row['ok_duration_s']
    duration = rounded(d['median'], 3) + '秒' if d['n'] else '—'
    detail = ' '.join(f'{k} {v}' for k, v in states.items() if k != 'ok' and v)
    provisional = '（暫定）' if row['missing_result'] else ''
    yield (f"{label} 依頼 {n}  結果あり {row['terminal']}  正常終了 {rate}{provisional}"
           f"  結果なし {row['missing_result']}  判定不能 {row['invalid_result']}"
           f"  中央値 {duration} ({d['n']}件)")
    if detail:
        yield '    ' + detail
    v = row['verification']
    if v['requested']:
        yield (f"    検証指定 {v['requested']}件  初回合格 {v['first_pass']}"
               f"  修正後合格 {v['pass_after_repair']}  不合格 {v['failed']}"
               f" (うちhold {v['hold']})  その他・未確定 {v['other']}")
    if 'tokens' in row and label.strip() != 'unknown':
        t = row['tokens']
        parts = [f"入出力両方 {t['paired_n']}/{n}"]
        for key, title in zip(COLUMNS, ('入力', '出力', 'キャッシュ読取', 'キャッシュ書込')):
            value = format(t[key]['sum'], ',') if t[key]['n'] else '—'
            parts.append(f"{title} {value} ({t[key]['n']}/{n})")
        yield '    ' + '  '.join(parts)


def render(report):
    yield f"依頼週推定（request.json mtime、月曜始まり JST） 集計時点 {report['observed_at']}"
    yield '中央値は正常終了のみ。トークン欄の件数は値が残った実行数／依頼数。'
    for week in report['weeks']:
        yield ''
        yield from row_text(week['start'] + ('（途中）' if week['current'] else ''), week['total'])
        for agent, row in week['agents'].items():
            yield from row_text('  ' + agent, row)
    for key, title in [('store', '保存先全体'), ('period', '期間内')]:
        counts = report['diagnostics'][key]
        if counts:
            yield title + '  ' + '  '.join(f'{k}={v}' for k, v in counts.items())


def main():
    now = datetime.now(JST)
    start, n, as_json = options(now)
    base = Path(os.environ.get('WK_SPAWN_BASE') or Path.home() / '.local/share/wk-spawn')
    try:
        report = aggregate(base, start, n, now)
        output = json.dumps(report, allow_nan=False) if as_json else '\n'.join(render(report))
    except (OSError, ValueError, OverflowError):
        print('sc stats: cannot aggregate run records', file=sys.stderr)
        return 1
    if report['partial']:
        print('sc stats: 集計に欠損または不整合があります (partial=true)', file=sys.stderr)
    print(output)
    return 0


if __name__ == '__main__':
    sys.exit(main())

"""Exercise sc stats through the shell entry point, with synthetic runs only."""
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

SC = Path(__file__).resolve().parents[1] / 'bin/sc'
JST = timezone(timedelta(hours=9))
# Same weekdays as November/December 2026, always in the past.
WEEK = '2020-12-21'
SECRET = 'private-test-value'
STATES = ('ok', 'error', 'limit', 'timeout', 'interrupted', 'verify_failed')


def snapshot(base):
    files = {}
    for path in [base, *base.rglob('*')]:
        info = path.lstat()
        digest = None
        if stat.S_ISREG(info.st_mode):
            digest = hashlib.sha256(path.read_bytes()).digest()
        elif stat.S_ISLNK(info.st_mode):
            digest = os.readlink(path)
        files[path] = info.st_mode, info.st_mtime_ns, digest
    return files


class StatsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.base = self.home / SECRET
        self.runs = self.base / 'runs'
        self.count = 0
        self.env = dict(HOME=tmp.name, WK_SPAWN_BASE=str(self.base),
                        WK_PYTHON3=sys.executable, PATH='/usr/bin:/bin',
                        CLAUDE_STABLE_SRC_LINK=str(self.home / 'missing'),
                        WK_SCREEN='/usr/bin/false', TZ='America/Los_Angeles')

    def cli(self, *args, code=0):
        p = subprocess.run([SC, 'stats', *args], env=self.env, text=True,
                           capture_output=True, timeout=10)
        self.assertNotIn(SECRET, p.stdout + p.stderr)
        self.assertNotRegex(p.stdout + p.stderr, r'run-[0-9a-f]{32}')
        self.assertEqual(p.returncode, code, p.stderr)
        self.stderr = p.stderr
        if code:
            self.assertEqual(p.stdout, '')
            self.assertTrue(p.stderr)
        return p.stdout

    def report(self, *args):
        data = json.loads(self.cli('--json', *args))
        if data['partial']:
            self.assertIn('partial=true', self.stderr)
        else:
            self.assertEqual(self.stderr, '')
        self.assertEqual(data['v'], 1)
        self.assertEqual(data['week_basis'], 'request_mtime')
        for week in data['weeks']:
            total = week['total']
            self.assertNotIn('tokens', total)
            for rows in (list(week['agents'].values()), week['groups']):
                for row in [total, *rows]:
                    self.assertEqual(set(row['status']), set(STATES))
                    self.assertEqual(row['terminal'], sum(row['status'].values()))
                    self.assertEqual(row['requests'], row['terminal'] +
                                     row['missing_result'] + row['invalid_result'])
                    v = row['verification']
                    self.assertEqual(v['requested'], sum(v[k] for k in
                                     ('first_pass', 'pass_after_repair', 'failed', 'other')))
                for key in ('terminal', 'requests', 'missing_result', 'invalid_result'):
                    self.assertEqual(total[key], sum(row[key] for row in rows))
                for field in ('status', 'verification'):
                    for key, value in total[field].items():
                        self.assertEqual(value, sum(row[field][key] for row in rows))
        return data

    def add(self, status='ok', agent='codex', when=WEEK, auto=False, verify=None, **fields):
        self.count += 1
        folder = self.runs / f'run-{self.count:032x}'
        folder.mkdir(parents=True)
        path = folder / 'request.json'
        request = dict(agent=agent, auto=auto, model=SECRET, dir=SECRET)
        if verify is not None:
            request['verify'] = verify
        path.write_text(json.dumps(request))
        ts = datetime.fromisoformat(when).replace(tzinfo=JST).timestamp()
        os.utime(path, (ts, ts))
        if status is not None:
            self.publish(folder, status, **fields)
        return folder

    def publish(self, folder, status='ok', **fields):
        result = dict(v=1, id=folder.name, status=status, result=SECRET, raw=SECRET,
                      structured={'data': SECRET})
        result.update(fields)
        (folder / 'result.json').write_text(json.dumps(result))

    def test_calendar_and_late_result(self):
        folder = self.add(None, when='2021-01-03T23:59:59')
        self.add(when='2021-01-04T00:00:00')
        args = ('--week', '2021-01-09', '--weeks', '3')
        first = self.report(*args)
        self.assertFalse(first['partial'])
        self.assertEqual([w['start'] for w in first['weeks']],
                         [WEEK, '2020-12-28', '2021-01-04'])
        empty, prev, last = first['weeks']
        self.assertIsNone(empty['total']['ok_rate'])
        self.assertEqual(prev['end_exclusive'], last['start'])
        self.assertEqual(prev['total']['missing_result'], 1)
        self.assertEqual(last['total']['requests'], 1)
        self.assertIn('暫定', self.cli(*args))
        self.env['TZ'] = 'Asia/Tokyo'
        self.publish(folder)
        after = self.report(*args)['weeks']
        self.assertEqual([w['total']['requests'] for w in after], [0, 1, 1])
        self.assertEqual(after[1]['total']['ok_rate'], 1)
        self.assertEqual(len(self.report('--week', WEEK)['weeks']), 1)

    def test_current_cutoff_and_empty_base_setting(self):
        self.env['WK_SPAWN_BASE'] = ''
        self.runs = self.home / '.local/share/wk-spawn/runs'
        now = datetime.now(JST)
        self.add(when=now.isoformat())
        self.add(when=(now + timedelta(minutes=5)).isoformat())
        data = self.report('--weeks', '2')
        self.assertEqual(sum(w['total']['requests'] for w in data['weeks']), 1)
        self.assertIn('途中', self.cli('--weeks', '1'))

    def test_options_and_empty_store(self):
        data = self.report()
        self.assertEqual([w['current'] for w in data['weeks']], [False] * 4 + [True])
        self.assertEqual(datetime.fromisoformat(data['observed_at']).utcoffset(), timedelta(hours=9))
        self.assertTrue(data['diagnostics']['store']['no_store'])
        self.assertFalse(data['partial'])
        self.assertFalse(self.base.exists())
        self.assertEqual(len(self.report('--weeks', '52')['weeks']), 52)
        for day in ('9999-12-31', '2021-02-29', '2021-1-01', '20210101', SECRET):
            self.cli('--week', day, code=2)
        for n in ('0', '-1', '53', '1.5'):
            self.cli('--weeks', n, code=2)
        self.cli('--unknown', SECRET, code=2)
        self.base.touch()
        self.cli(code=1)

    def test_sample_distribution(self):
        for agent, ok in [('claude', 6), ('codex', 3), ('agy', 4)]:
            common = dict(when='2020-11-23', agent=agent)
            for _ in range(ok):
                self.add(**common, duration_s=7.422)
            self.add('error', **common)
            if agent != 'codex':
                self.add('limit', **common)
            if agent != 'claude':
                self.add(None, **common)
        for status, decisions, total, last, duration in [
                ('ok', ['pass'], 50000, 50000, 21.751),
                ('ok', ['repair', 'pass'], 100000, 30000, 25),
                ('verify_failed', ['repair'] * 3, 118842, 32681, 1),
                ('ok', [], 44291, 44291, 19)]:
            usage = dict(input_tokens=last, output_tokens=259, cache_write_input_tokens=0)
            folder = self.add(status, auto=True, verify=SECRET if decisions else None)
            fields = {}
            if decisions:
                fields = dict(verify=[dict(decision=d, output=SECRET) for d in decisions],
                              turn_usage=[usage], usage_total=dict(usage, input_tokens=total))
            self.publish(folder, status, duration_s=duration, usage=usage, **fields)
        args = ('--week', WEEK, '--weeks', '5')
        data = self.report(*args)
        self.assertFalse(data['partial'])
        old, *empty, new = data['weeks']
        self.assertEqual(sum(w['total']['requests'] for w in empty), 0)
        self.assertEqual(old['total']['requests'], 20)
        self.assertEqual(old['total']['status'], dict(ok=13, error=3, limit=2, timeout=0,
                                                     interrupted=0, verify_failed=0))
        self.assertEqual(old['total']['missing_result'], 2)
        self.assertEqual(old['total']['ok_rate'], .65)
        self.assertEqual(old['total']['ok_duration_s'], dict(n=13, median=7.422))
        self.assertEqual([a['status']['error'] for a in old['agents'].values()], [1, 1, 1])
        self.assertEqual(new['total']['requests'], 4)
        self.assertEqual(new['total']['status']['ok'], 3)
        self.assertEqual(new['total']['status']['verify_failed'], 1)
        self.assertEqual(new['total']['ok_duration_s'], dict(n=3, median=21.751))
        self.assertEqual(new['total']['verification'], dict(requested=3, first_pass=1,
                         pass_after_repair=1, failed=1, hold=0, other=0))
        tokens = new['agents']['codex']['tokens']
        self.assertEqual(tokens['input'], dict(sum=313133, n=4))
        self.assertEqual(tokens['output'], dict(sum=1036, n=4))
        self.assertEqual(tokens['cache_write'], dict(sum=0, n=4))
        self.assertEqual(tokens['paired_n'], 4)
        self.assertEqual({g['verify']: g['tokens']['input']['sum'] for g in new['groups']},
                         {True: 268842, False: 44291})
        text = self.cli(*args)
        for value in ('依頼週推定', '65.0%', '75.0%', '21.751', '313,133', '—'):
            self.assertIn(value, text)

    def test_status_validation_and_unknown_attributes(self):
        self.add('timeout')
        self.add('interrupted', verify=SECRET)
        for status in ('queued', 'running', SECRET, []):
            self.add(status)
        broken = self.add()
        (broken / 'result.json').write_text('{' + SECRET)
        self.add(id=SECRET)
        for v in (True, 1.0, 2):
            self.add(v=v)
        folder = self.add()
        (folder / 'result.json').write_text('[]')
        orphan = self.add()
        (orphan / 'request.json').unlink()
        empty = self.add(None)
        (empty / 'request.json').unlink()
        mismatch = self.add()
        self.publish(mismatch, agent='agy', usage=dict(input_tokens=42))
        self.add(agent=SECRET)
        broken = self.add()
        path = broken / 'request.json'
        info = path.stat()
        path.write_text(SECRET)
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        data = self.report('--week', WEEK)
        self.assertTrue(data['partial'])
        self.assertEqual(data['diagnostics']['store'], dict(orphan_result=1, empty_run=1))
        self.assertEqual(data['diagnostics']['period'], dict(
            request_invalid_json=1, result_status=4, result_not_object=1,
            result_invalid_json=1, result_id_mismatch=1, result_version=3,
            agent_mismatch=1, unknown_agent=1))
        week = data['weeks'][0]
        self.assertEqual(week['total']['invalid_result'], 10)
        self.assertEqual(week['total']['requests'], 15)
        self.assertEqual(week['agents']['codex']['status']['timeout'], 1)
        self.assertEqual(week['agents']['codex']['status']['interrupted'], 1)
        self.assertEqual(week['agents']['unknown']['requests'], 3)
        self.assertIsNone(week['agents']['unknown']['tokens']['input']['sum'])
        self.assertIsNone(week['groups'][-1]['auto'])
        self.assertIsNone(week['groups'][-1]['verify'])
        self.assertIn('result_status=4', self.cli('--week', WEEK))

    def test_duration_and_verification(self):
        self.add(duration_s=1.0)
        self.add(duration_s=1.001, agent='agy')
        for value in (-1, True, '3', float('inf'), float('nan')):
            self.add(duration_s=value)
        self.add('timeout', duration_s=0)
        self.add(None, verify=SECRET)
        self.add('limit', verify=SECRET)
        for status, decisions in [('ok', ['pass', 'pass']), ('ok', ['repair', 'repair', 'pass']),
                                  ('ok', [None]), ('verify_failed', ['hold'])]:
            folder = self.add(status)
            self.publish(folder, status, verify=[dict(decision=d) for d in decisions])
        total = self.report('--week', WEEK)['weeks'][0]['total']
        self.assertEqual(total['ok_duration_s'], dict(median=1.0005, n=2))
        self.assertEqual(total['verification'], dict(requested=6, failed=1, hold=1,
                         first_pass=0, pass_after_repair=1, other=4))
        self.assertIn('1.001秒', self.cli('--week', WEEK))

    def test_token_sources_and_coverage(self):
        last = dict(input_tokens=100, output_tokens=10)
        self.add(usage=last, usage_total=None)
        self.add(usage=last, turn_usage=[last])
        self.add(usage=last, verify=SECRET)
        self.add(usage=last, usage_total=dict(input_tokens=0, cached_input_tokens=3))
        self.add('error', usage=dict(output_tokens=8, cache_write_input_tokens=0))
        self.add(agent='claude', usage=dict(**last, cache_read_input_tokens=5,
                 cache_creation_input_tokens=6, cached_input_tokens=777, total_tokens=888))
        self.add(agent='agy', usage=dict(**last, cache_read_tokens=7, cache_write_input_tokens=8))
        self.add(agent='gemini', usage=dict(**last, cache_read_tokens=9))
        self.add(agent='gemini', usage=dict(stats=last))
        data = self.report('--week', WEEK)
        self.assertFalse(data['partial'])
        self.assertEqual(data['diagnostics']['period'], dict(unknown_usage_shape=1))
        a = data['weeks'][0]['agents']
        self.assertEqual(a['codex']['tokens'], dict(
            input=dict(sum=0, n=1), output=dict(sum=8, n=1), cache_read=dict(sum=3, n=1),
            cache_write=dict(sum=0, n=1), paired_n=0))
        for agent, read, write in [('claude', 5, 6), ('agy', 7, None), ('gemini', None, None)]:
            t = a[agent]['tokens']
            self.assertEqual(t['paired_n'], 1)
            self.assertEqual(t['input'], dict(sum=100, n=1))
            self.assertEqual(t['output'], dict(sum=10, n=1))
            self.assertEqual(t['cache_read']['sum'], read)
            self.assertEqual(t['cache_write']['sum'], write)
        self.add(usage=dict(input_tokens=True, output_tokens='1', cached_input_tokens=-2,
                            cache_write_input_tokens=1.5))
        self.assertEqual(self.report('--week', WEEK)['weeks'][0]['agents']['codex']['tokens'],
                         a['codex']['tokens'])

    def test_read_only_and_no_launch(self):
        folder = self.add(None)
        (folder / 'result.json.tmp').write_text(SECRET)
        (folder / 'prompt').write_text(SECRET)
        (self.base / 'results').mkdir()
        (self.base / 'results' / (folder.name + '.result')).write_text('FAIL ' + SECRET + '\n')
        marker = self.home / 'called'
        for binary in ('screen', 'claude', 'codex', 'gemini', 'agy', 'sc-spawner.sh'):
            path = self.home / binary
            path.write_text('#!/bin/sh\ntouch "$HOME/called"\nexit 1\n')
            path.chmod(0o755)
        self.env.update(PATH=str(self.home) + ':/usr/bin:/bin', WK_SCREEN=str(self.home / 'screen'),
                        CLAUDE_STABLE_SRC_LINK=str(self.home / 'claude'))
        # Detect even a screen lookup; load the base from the trusted config alone.
        del self.env['WK_SPAWN_BASE']
        conf = self.home / 'sc.conf'
        conf.write_text(f'WK_SPAWN_BASE="$HOME/{SECRET}"\n'
                        'wk_find_screen() {\n  touch "$HOME/called"\n  return 1\n}\n')
        self.env['SC_CONF_FILE'] = str(conf)
        for path in [*self.base.rglob('*'), self.base]:
            path.chmod(0o555 if path.is_dir() else 0o444)
            self.addCleanup(path.chmod, 0o755 if path.is_dir() else 0o644)
        before = snapshot(self.base)
        data = self.report('--week', WEEK)
        self.assertFalse(data['partial'])
        self.assertEqual(data['weeks'][0]['total']['missing_result'], 1)
        self.assertIn('結果なし 1', self.cli('--week', WEEK))
        self.assertEqual(snapshot(self.base), before)
        self.assertFalse(marker.exists())
        self.assertFalse((self.home / '.local').exists())

    def test_links_fifos_size_limit_and_filtering(self):
        good = self.add()
        (self.runs / ('run-' + 'a' * 32)).symlink_to(good)
        (self.runs / ('run-' + 'b' * 33)).mkdir()
        (self.runs / ('run-' + 'C' * 32)).mkdir()
        (self.runs / ('run-' + 'd' * 32)).touch()
        (self.add(None) / 'result.json').symlink_to(good / 'result.json')
        req = self.add() / 'request.json'
        req.unlink()
        req.symlink_to(good / 'request.json')
        os.mkfifo(self.add(None) / 'result.json')
        for filename in ('request.json', 'result.json'):
            path = self.add() / filename
            ts = path.stat().st_mtime_ns
            with path.open('ab') as stream:
                stream.truncate(16 * 1024 * 1024 + 1)
            os.utime(path, ns=(ts, ts))
        (self.add(when='2019-01-01') / 'result.json').write_text(SECRET)
        before = snapshot(self.base)
        data = self.report('--week', WEEK)
        self.assertTrue(data['partial'])
        self.assertEqual(data['diagnostics']['store'], dict(request_not_regular=1, run_symlink=1))
        self.assertEqual(data['diagnostics']['period'], dict(result_not_regular=2,
                         request_too_large=1, result_too_large=1))
        total = data['weeks'][0]['total']
        self.assertEqual((total['requests'], total['invalid_result']), (5, 3))
        self.assertEqual(snapshot(self.base), before)
        self.runs.rename(self.base / 'elsewhere')
        self.runs.symlink_to(self.base / 'elsewhere')
        self.cli('--json', code=1)


if __name__ == '__main__':
    unittest.main()

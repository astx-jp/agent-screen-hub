import fcntl
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'bin'))
import wk_scratch  # noqa: E402

OLD = 1_600_000_000  # well past the 7-day retention


def make_tree(path, mtime):
    path.mkdir(parents=True)
    (path / 'f').write_text('x')
    for p in (path / 'f', path):
        os.utime(p, (mtime, mtime))


class ScratchCleanupTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name) / 'claude'
        self.project = self.root / 'proj'
        self.old = self.project / 'a.retired-20200101000000'
        self.fresh = self.project / 'b.retired-20200101000001'
        make_tree(self.old, OLD)
        make_tree(self.fresh, time.time())
        self.env = {
            'WK_CLAUDE_TMP_ROOT': str(self.root),
            'WK_CODEX_STATE_DIR': str(Path(self.dir.name) / 'codex'),
            'WK_SCRATCH_CLEANUP_LOCK': str(Path(self.dir.name) / 'lock'),
            # テストハーネスは WK_SCRATCH_CLEANUP=0 で本物の一時フォルダの掃除を止める。
            # cleanup 自体のテストはそれに関係なく動かす。
            'WK_SCRATCH_CLEANUP': '1',
            'WK_SCRATCH_CLEANUP_INTERVAL': '',
        }
        self.saved = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.dir.cleanup()

    def test_removes_only_expired_retired_areas(self):
        removed = wk_scratch.cleanup()
        self.assertEqual(removed, [str(self.old)])
        self.assertFalse(self.old.exists())
        self.assertTrue(self.fresh.exists())

    def test_unrelated_entries_are_not_lstat_ed(self):
        junk = self.root / 'other-system-locks'
        junk.mkdir()
        for i in range(50):
            (junk / f'lock-{i}').write_text('x')
        calls = []
        real = wk_scratch._is_real_dir
        wk_scratch._is_real_dir = lambda p: calls.append(str(p)) or real(p)
        try:
            wk_scratch.cleanup()
        finally:
            wk_scratch._is_real_dir = real
        self.assertEqual([c for c in calls if str(junk) in c and c != str(junk)], [])

    def test_newest_mtime_returns_early_once_a_fresh_entry_is_seen(self):
        limit = time.time() - 86400
        self.assertGreaterEqual(wk_scratch.newest_mtime(self.fresh, limit), limit)
        self.assertLess(wk_scratch.newest_mtime(self.old, limit), limit)

    def test_budget_exhaustion_stops_quietly_and_leaves_the_rest(self):
        removed = wk_scratch.cleanup(budget=1e-9)
        self.assertEqual(removed, [])
        self.assertTrue(self.old.exists())

    def test_main_skips_when_another_cleanup_holds_the_lock(self):
        with open(self.env['WK_SCRATCH_CLEANUP_LOCK'], 'a') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual(wk_scratch.main(['cleanup']), 0)
        self.assertTrue(self.old.exists())

    def test_main_cleans_when_unlocked(self):
        self.assertEqual(wk_scratch.main(['cleanup']), 0)
        self.assertFalse(self.old.exists())

    def count_listdir(self, fn):
        calls = []
        real = wk_scratch.os.listdir

        def counting(path='.'):
            calls.append(str(path))
            return real(path)
        wk_scratch.os.listdir = counting
        try:
            fn()
        finally:
            wk_scratch.os.listdir = real
        return calls

    def test_main_skips_the_scan_within_the_interval_after_a_complete_run(self):
        # 巨大ディレクトリ(例: 93万件の *-writer-locks)の listdir が毎回の wk new / archive で
        # 走らないよう、完走した直後の一定時間は走査そのものを省く。
        junk = self.root / 'other-system-locks'
        junk.mkdir()
        for i in range(2000):
            (junk / f'lock-{i}').write_text('x')
        first = self.count_listdir(lambda: wk_scratch.main(['cleanup']))
        self.assertIn(str(junk), first)
        later = self.project / 'c.retired-20200101000002'
        make_tree(later, OLD)
        started = time.monotonic()
        second = self.count_listdir(lambda: wk_scratch.main(['cleanup']))
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual(second, [])
        self.assertTrue(later.exists())  # picked up by a later run, judged by the same rule
        os.environ['WK_SCRATCH_CLEANUP_INTERVAL'] = '0'
        self.assertEqual(wk_scratch.main(['cleanup']), 0)
        self.assertFalse(later.exists())

    def test_main_rescans_after_a_run_cut_short_by_the_budget(self):
        os.environ['WK_SCRATCH_CLEANUP_BUDGET'] = '1e-9'
        try:
            self.assertEqual(wk_scratch.main(['cleanup']), 0)
        finally:
            os.environ.pop('WK_SCRATCH_CLEANUP_BUDGET', None)
        self.assertTrue(self.old.exists())
        self.assertEqual(wk_scratch.main(['cleanup']), 0)
        self.assertFalse(self.old.exists())

    def test_main_does_nothing_when_disabled(self):
        os.environ['WK_SCRATCH_CLEANUP'] = '0'
        calls = self.count_listdir(lambda: self.assertEqual(wk_scratch.main(['cleanup']), 0))
        self.assertEqual(calls, [])
        self.assertTrue(self.old.exists())

    def test_removed_set_is_exactly_the_expired_wk_made_areas(self):
        # 削除対象・削除条件の固定: 期限切れの退避区画・停止済み Codex 区画・<root>/wk の古いものだけ。
        state = Path(self.dir.name) / 'codex'
        state.mkdir()
        for name, stopped in (('stopped1', True), ('running1', False)):
            (state / f'{name}.json').write_text(
                '{"name": "%s", "stopped": %s}' % (name, 'true' if stopped else 'false'))
        uuid = '12345678-1234-1234-1234-123456789abc'
        trees = {
            'stopped': (self.project / 'stopped1', OLD, True),
            'running': (self.project / 'running1', OLD, False),
            'unknown': (self.project / 'unknown1', OLD, False),
            'uuid': (self.project / uuid, OLD, False),
            'mixed': (self.project / 'd.retired-20200101000003', OLD, False),
            'protected': (self.root / 'cc-socks' / 'x.retired-20200101000004', OLD, False),
            'wkdir': (self.root / 'wk' / 'olddir', OLD, True),
            'other': (self.root / 'other' / 'e.retired-20200101000005', OLD, True),
        }
        for path, mtime, _ in trees.values():
            make_tree(path, mtime)
        fresh_leaf = trees['mixed'][0] / 'sub'
        fresh_leaf.mkdir()  # one fresh entry deep inside keeps the whole area
        (self.root / 'wk' / 'oldfile').write_text('x')
        os.utime(self.root / 'wk' / 'oldfile', (OLD, OLD))
        (self.root / 'wk' / 'newfile').write_text('x')
        link = self.project / 'f.retired-20200101000006'
        link.symlink_to(trees['unknown'][0])
        expected = sorted([str(self.old), str(self.root / 'wk' / 'oldfile')]
                          + [str(p) for p, _, gone in trees.values() if gone])
        self.assertEqual(sorted(wk_scratch.cleanup(state_dir=state)), expected)
        for path, _, gone in trees.values():
            self.assertEqual(path.exists(), not gone, path)
        self.assertTrue(self.fresh.exists())
        self.assertTrue(link.is_symlink())
        self.assertTrue((self.root / 'wk' / 'newfile').exists())


if __name__ == '__main__':
    unittest.main()

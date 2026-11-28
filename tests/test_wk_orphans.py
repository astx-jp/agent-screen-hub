"""wk-orphans.py: 候補一覧(読み取り専用)と state.json 退避のテスト。"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "wk-orphans.py"


class OrphansTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.sid_dir = root / "sid"
        self.state_dir = root / "status"
        self.proj = root / "projects" / "k"
        for d in (self.sid_dir, self.state_dir, self.proj):
            d.mkdir(parents=True)
        self.work = root / "work"
        self.work.mkdir()
        self.env = dict(
            os.environ,
            WK_SID_DIR=str(self.sid_dir),
            WK_STATE_DIR=str(self.state_dir),
            WK_TRANSCRIPT_GLOB=str(root / "projects" / "*" / "{sid}.jsonl"),
        )

    def add(self, name, phase, hours_ago, dir_exists=True, prev=None):
        sid = f"{abs(hash(name)) % 10**8:08d}-0000-0000-0000-000000000000"
        d = self.work / name if dir_exists else self.work / "gone" / name
        if dir_exists:
            d.mkdir()
        (self.sid_dir / f"{name}.sid").write_text(f"{sid}\t{d}\t-\tl\tg\n")
        t = time.time() - hours_ago * 3600
        j = self.proj / f"{sid}.jsonl"
        j.write_text("{}\n")
        os.utime(j, (t, t))
        sd = self.state_dir / name
        sd.mkdir()
        (sd / "state.json").write_text(json.dumps({"phase": phase, "event": "X"}))
        if prev:
            (sd / "state.prev.json").write_text(json.dumps({"phase": prev, "event": "Y"}))
        return sid

    def run_list(self, *a):
        r = subprocess.run([sys.executable, str(SCRIPT), "list", "--json", *a],
                           env=self.env, capture_output=True, text=True, check=True)
        return {x["name"]: x for x in json.loads(r.stdout)}

    def test_filters_by_time_and_ended(self):
        self.add("crashed", "idle", 1)
        self.add("closed", "ended", 1)
        self.add("old", "idle", 30)
        self.add("nodir", "busy", 1, dir_exists=False)
        got = self.run_list("--since", "5h")
        self.assertEqual(set(got), {"crashed", "nodir"})
        self.assertFalse(got["nodir"]["dir_exists"])
        self.assertEqual(got["crashed"]["phase"], "idle")

    def test_relaunched_uses_prev_state(self):
        self.add("relaunched", "starting", 1, prev="ended")
        self.add("relaunched2", "starting", 1, prev="idle")
        got = self.run_list("--since", "5h")
        self.assertEqual(set(got), {"relaunched2"})

    def test_live_excluded_and_readonly(self):
        self.add("a", "idle", 1)
        before = sorted(p.name for p in self.sid_dir.iterdir())
        self.assertEqual(self.run_list("--since", "5h", "--live", "a"), {})
        self.assertEqual(before, sorted(p.name for p in self.sid_dir.iterdir()))

    def test_since_clock_spec(self):
        self.add("x", "idle", 0.01)
        future = (datetime.now() + timedelta(hours=1)).strftime("%H:%M")
        # 未来時刻(同日内)なら該当なし。日跨ぎ直前は判定不能なのでスキップ。
        if datetime.now().hour < 23:
            self.assertEqual(self.run_list("--since", future), {})

    def test_backup_state(self):
        d = self.state_dir / "n"
        d.mkdir()
        st = d / "state.json"
        prev = d / "state.prev.json"
        run = lambda: subprocess.run([sys.executable, str(SCRIPT), "backup-state", str(st)],
                                     env=self.env, check=True)
        st.write_text(json.dumps({"phase": "idle"}))
        run()
        self.assertEqual(json.loads(prev.read_text())["phase"], "idle")
        st.write_text(json.dumps({"phase": "starting"}))
        run()  # starting は証拠を上書きしない
        self.assertEqual(json.loads(prev.read_text())["phase"], "idle")


if __name__ == "__main__":
    unittest.main()

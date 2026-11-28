#!/usr/bin/env python3
"""wk_scratch.lineage_record: rm_f_session_scope_guard.py が読む系統台帳への記録。"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BIN = Path(__file__).resolve().parent.parent / 'bin'
spec = importlib.util.spec_from_file_location('wk_scratch', BIN / 'wk_scratch.py')
wk_scratch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wk_scratch)

PARENT = '33333333-3333-4333-8333-333333333333'
CHILD = '22222222-2222-4222-8222-222222222222'


class LineageRecordTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR') or None)
        self.ledger = Path(self.dir.name) / 'state' / 'session-lineage.json'
        self.env = mock.patch.dict(os.environ, {'WK_LINEAGE_FILE': str(self.ledger),
                                                'CLAUDE_CODE_SESSION_ID': PARENT})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.dir.cleanup()

    def read(self):
        return json.loads(self.ledger.read_text())

    def test_records_child_uuid_and_wk_name_under_caller(self):
        self.assertTrue(wk_scratch.lineage_record(CHILD))
        self.assertTrue(wk_scratch.lineage_record('codex-task-1'))
        self.assertEqual(self.read(), {CHILD: PARENT, 'codex-task-1': PARENT})

    def test_keeps_existing_entries_and_overwrites_reused_name(self):
        self.ledger.parent.mkdir(parents=True)
        self.ledger.write_text(json.dumps({'x': CHILD, 'codex-task-1': CHILD}))
        wk_scratch.lineage_record('codex-task-1')
        self.assertEqual(self.read(), {'x': CHILD, 'codex-task-1': PARENT})

    def test_no_parent_or_bad_input_writes_nothing(self):
        with mock.patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': ''}):
            self.assertFalse(wk_scratch.lineage_record(CHILD))
        self.assertFalse(wk_scratch.lineage_record('../evil'))
        self.assertFalse(wk_scratch.lineage_record(PARENT))  # self-parent
        self.assertFalse(self.ledger.exists())

    def test_cli_never_fails_launch(self):
        self.ledger.parent.mkdir(parents=True)
        self.ledger.write_text('[1, 2]')  # corrupt: not an object
        r = subprocess.run([sys.executable, str(BIN / 'wk_scratch.py'), 'lineage', CHILD],
                           capture_output=True, text=True, env=dict(os.environ))
        self.assertEqual(r.returncode, 0)
        self.assertIn('WARN', r.stderr)
        self.assertEqual(self.ledger.read_text(), '[1, 2]')


if __name__ == '__main__':
    unittest.main()

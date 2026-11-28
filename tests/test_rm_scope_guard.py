#!/usr/bin/env python3
"""~/.claude/hooks/rm_f_session_scope_guard.py の判定テスト。

wk が書く session-lineage.json の記録(子sid/wk名 -> 親sid)と、hook の allow/ask/沈黙
の判定が噛み合っているかを確かめる。hook 本体はリポジトリ外にあるので、
RM_SCOPE_GUARD_HOOK で場所を変えられ、見つからなければ skip する。
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(os.environ.get('RM_SCOPE_GUARD_HOOK',
                           str(Path.home() / '.claude/hooks/rm_f_session_scope_guard.py')))
ME = '11111111-1111-4111-8111-111111111111'
CHILD = '22222222-2222-4222-8222-222222222222'
PARENT = '33333333-3333-4333-8333-333333333333'
OTHER = '44444444-4444-4444-8444-444444444444'
PROJ = '/private/tmp/claude-502/-Users-x-proj'


@unittest.skipUnless(HOOK.is_file(), f'hook not found: {HOOK}')
class RmScopeGuardTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR') or None)
        self.ledger = Path(self.dir.name) / 'lineage.json'
        self.ledger.write_text(json.dumps({CHILD: ME, 'codex-task-1': ME, ME: PARENT}))

    def tearDown(self):
        self.dir.cleanup()

    def decide(self, command, session_id=ME):
        payload = {'session_id': session_id, 'tool_input': {'command': command}}
        out = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), text=True,
                             capture_output=True, env=dict(os.environ, WK_LINEAGE_FILE=str(self.ledger)),
                             check=True).stdout.strip()
        return json.loads(out)['hookSpecificOutput']['permissionDecision'] if out else None

    def test_own_and_child_uuid_allowed(self):
        self.assertEqual(self.decide(f'rm -f {PROJ}/{ME}/scratchpad/a'), 'allow')
        self.assertEqual(self.decide(f'rm -f {PROJ}/{CHILD}/scratchpad/a'), 'allow')

    def test_parent_and_unrelated_uuid_ask(self):
        self.assertEqual(self.decide(f'rm -f {PROJ}/{PARENT}/scratchpad/a'), 'ask')
        self.assertEqual(self.decide(f'rm -f {PROJ}/{OTHER}/scratchpad/a'), 'ask')

    def test_wk_name_area_uses_lineage(self):
        self.assertEqual(self.decide(f'rm -f {PROJ}/codex-task-1/scratchpad/a'), 'allow')
        self.assertEqual(self.decide(f'rm -f {PROJ}/codex-task-1/scratchpad/a', session_id=OTHER), 'ask')
        self.assertEqual(self.decide(f'rm -f {PROJ}/unknown-wk-2/scratchpad/a'), 'ask')

    def test_dotdot_cannot_escape_into_other_area(self):
        self.assertEqual(self.decide(f'rm -f {PROJ}/{ME}/../{OTHER}/scratchpad/a'), 'ask')

    def test_tmp_alias_is_recognized(self):
        self.assertEqual(self.decide(f'rm -f /tmp/claude-502/-Users-x-proj/{OTHER}/x'), 'ask')

    def test_non_area_paths_are_silent(self):
        self.assertIsNone(self.decide('rm -f /private/tmp/claude-502/wk/wk-cap.abc'))
        self.assertIsNone(self.decide('rm -f /private/tmp/claude-502/bash-edit-diff/x/y'))
        self.assertIsNone(self.decide('rm -f /private/tmp/other.txt'))
        self.assertIsNone(self.decide(f'rm -rf {PROJ}/{OTHER}'))


if __name__ == '__main__':
    unittest.main()

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

class GuardDialogSandboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='g-')
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def shell(self, script, **env):
        e = os.environ.copy()
        for key in ('SC_CONF_FILE', 'WK_CONF_DIR'): e.pop(key, None)
        e.update(HOME=str(self.dir), WK_TMP_DIR=str(self.dir), WK_SCRATCH_CLEANUP='0', **env)
        return subprocess.run(['bash', '-c', script], env=e, text=True, capture_output=True)

    def test_agy_trust_cursor_and_unknown_dialog(self):
        screen = self.dir / 'screen'
        screen.write_text('''#!/bin/bash\ncase "$*" in\n *hardcopy*) cp "$VIEW" "${@: -1}" ;;\n *stuff*) printf '%s' "${@: -1}" >> "$KEYS"; if [ "${@: -1}" = "$(printf "\\033[A")" ] && [ "${MOVE:-1}" = 1 ]; then sed 's/^  Yes/> Yes/;s/^> No/  No/' "$VIEW" > "$VIEW.new"; mv "$VIEW.new" "$VIEW"; fi ;;\nesac\n''')
        screen.chmod(0o700)
        view, keys = self.dir / 'view', self.dir / 'keys'
        script = f'''source "{ROOT}/bin/wk-common.sh"; SCREEN="{screen}"; eval "$(sed -n '/^wk_check_agy_dialog() {{/,/^}}/p' '{ROOT}/bin/sc')"; wk_check_agy_dialog test'''
        for cursor, move, expected, rc in [('yes','1',b'\r',0),('no','1',b'\x1b[A\r',0),('no','0',b'\x1b[A',2),('unknown','1',b'',1)]:
            with self.subTest(cursor=cursor, move=move):
                keys.write_bytes(b'')
                view.write_text(('Do you trust the contents of this project?\n' if cursor != 'unknown' else 'Allow permission?\n') + ('> Yes, I trust this folder\n  No, exit\n' if cursor == 'yes' else '  Yes, I trust this folder\n> No, exit\n'))
                p = self.shell(script, VIEW=str(view), KEYS=str(keys), MOVE=move)
                self.assertEqual(p.returncode, rc, p.stderr)
                self.assertEqual(keys.read_bytes(), expected)

    def test_entrypoints_reject_before_launch_on_unwritable_state(self):
        blocked = self.dir / 'file'
        blocked.write_text('x')
        env = os.environ.copy()
        for key in ('SC_CONF_FILE', 'WK_CONF_DIR'): env.pop(key, None)
        env.update(HOME=str(self.dir), WK_SPAWN_BASE=str(blocked / 'state'),
                   CODEX_SANDBOX='seatbelt', WK_SCRATCH_CLEANUP='0')
        for argv in (('sc', 'new', 'example'), ('sc', 'run', 'codex'), ('sc-req', 'example')):
            with self.subTest(argv=argv):
                p = subprocess.run([str(ROOT / 'bin' / argv[0]), *argv[1:]],
                                   env=env, capture_output=True, text=True)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn('writable_roots', p.stderr)

    def test_sandbox_preflight_denial_and_absence(self):
        common = ROOT / 'bin/wk-common.sh'
        # A regular file cannot contain the state directory; this is deterministic even as root.
        blocked = self.dir / 'file'
        blocked.write_text('x')
        script = f'source "{common}"; wk_sandbox_preflight'
        p = self.shell(script, CODEX_SANDBOX='seatbelt', WK_SPAWN_BASE=str(blocked / 'state'))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('writable_roots', p.stderr)
        before = set(self.dir.iterdir())
        p = self.shell(script, CODEX_SANDBOX='seatbelt', WK_SPAWN_BASE=str(self.dir / 'missing' / 'state'))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(set(self.dir.iterdir()) == before)
        p = self.shell(script, CODEX_SANDBOX='', WK_SPAWN_BASE=str(blocked / 'state'))
        self.assertEqual(p.returncode, 0)

if __name__ == '__main__': unittest.main()

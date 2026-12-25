import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import importlib.util
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
# The public repository does not include _lib.sh.
LIB = (ROOT / 'bin/_lib.sh').exists()
VARIANTS = (('wk-notify-event.sh',), *([('wk-notify-event.sh', '_lib.sh')] if LIB else []))


class NotificationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / 'home'
        self.bin = Path(tmp.name) / 'bin'
        self.home.mkdir()
        self.bin.mkdir()
        self.sent = Path(tmp.name) / 'sent'
        self.osascript = Path(tmp.name) / 'osascript'
        self.osascript.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{self.sent}"\nexit "${{FAKE_RC:-0}}"\n')
        self.osascript.chmod(0o700)
        self.log = self.home / '.local/share/wk-spawn/notify.log'
        self.env = {'HOME': str(self.home), 'PATH': '/usr/bin:/bin', 'USER': 'test'}
        self.message = 'demo: waiting_choice — sc attach demo'

    def install(self, *names):
        """Copy scripts, replacing osascript so that no real notification is sent."""
        for name in names:
            text = (ROOT / 'bin' / name).read_text()
            (self.bin / name).write_text(text.replace('/usr/bin/osascript', str(self.osascript)))

    def config(self, path, text):
        target = self.home / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def notify(self, **env):
        return subprocess.run(['/bin/bash', str(self.bin / 'wk-notify-event.sh'), self.message],
                              env=dict(self.env, **env), capture_output=True, text=True)

    def count(self):
        return self.sent.read_text().count(self.message) if self.sent.exists() else 0

    def test_result_message(self):
        spec = importlib.util.spec_from_file_location('sc_run_notify_test', ROOT / 'bin/sc-run.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with mock.patch.object(module.subprocess, 'Popen') as send:
            module.notify_result('run-example', 'ok')
            self.assertIn('run-example: ok — sc result run-example', send.call_args.args[0])

    def test_opt_in_and_message(self):
        shutil.copy(ROOT / 'bin/wk-notify-event.sh', self.bin)
        (self.bin / '_lib.sh').write_text('notify() { printf "%s\\n" "$2"; }\n')
        self.assertEqual('', self.notify().stdout)
        self.assertEqual(self.message + '\n', self.notify(WK_NOTIFY_EVENTS='1').stdout)

    def test_public_copy_without_lib(self):
        self.install('wk-notify-event.sh')
        self.assertEqual(0, self.notify().returncode)
        self.assertEqual(0, self.count())
        self.config('.config/sc/sc.conf', 'WK_NOTIFY_EVENTS=1\n')
        result = self.notify()
        self.assertEqual((0, ''), (result.returncode, result.stderr))
        self.assertEqual(1, self.count())

    def test_legacy_conf_with_exported_conf_dir(self):
        self.config('.config/wk/wk.conf', 'WK_NOTIFY_EVENTS=1\nNOTIFY=macos\n')
        conf_dir = self.home / '.config/sc'
        for names in VARIANTS:
            with self.subTest(names=names):
                self.sent.unlink(missing_ok=True)
                self.install(*names)
                self.notify()
                self.assertEqual(1, self.count())
                # The environment sc and sc-spawner pass to their children.
                self.notify(WK_CONF_DIR=str(conf_dir), SC_CONF_FILE=str(conf_dir / 'sc.conf'))
                self.assertEqual(2, self.count())
                # Another configuration directory does not use the default legacy file.
                self.notify(WK_CONF_DIR=str(self.home / 'other'))
                self.assertEqual(2, self.count())

    def test_sc_conf_wins_and_zero_disables_an_inherited_value(self):
        self.config('.config/wk/wk.conf', 'WK_NOTIFY_EVENTS=1\nNOTIFY=macos\n')
        self.config('.config/sc/sc.conf', 'WK_NOTIFY_EVENTS=0\n')
        for names in VARIANTS:
            with self.subTest(names=names):
                self.install(*names)
                self.assertEqual(0, self.notify(WK_NOTIFY_EVENTS='1').returncode)
                self.assertEqual(0, self.count())

    def test_failures_are_logged(self):
        self.install('wk-notify-event.sh')
        self.assertNotEqual(0, self.notify(WK_NOTIFY_EVENTS='1', FAKE_RC='1').returncode)
        self.assertIn('ERROR: notification failed: ' + self.message, self.log.read_text())
        self.assertEqual(0o600, self.log.stat().st_mode & 0o777)

    @unittest.skipUnless(LIB, 'bin/_lib.sh is not in this repository')
    def test_library_failures_are_logged(self):
        self.install('wk-notify-event.sh', '_lib.sh')
        # No recipient is configured, so this stops before any network access.
        self.assertNotEqual(0, self.notify(WK_NOTIFY_EVENTS='1', NOTIFY='slack').returncode)
        self.assertIn('SLACK_SELF_USER_ID not configured', self.log.read_text())
        self.assertIn('ERROR: notification failed: ' + self.message, self.log.read_text())
        self.assertEqual(0o600, self.log.stat().st_mode & 0o777)


if __name__ == '__main__':
    unittest.main()

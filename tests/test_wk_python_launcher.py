"""Exercise the real shell launchers with isolated, deterministic Python shims."""
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]

# Run the real adapter with only its external RPC transport replaced. The old
# interpreter shim hides tomllib to reproduce macOS Python 3.9's missing module;
# it does not claim to emulate that interpreter's other behavior.
ADAPTER_RUNNER = '''\
import importlib.util
import json
import os
from pathlib import Path
import runpy
import sys

sys.argv = sys.argv[1:]
if os.environ['TEST_HAS_TOMLLIB'] == '0':
    sys.modules['tomllib'] = None
with open(os.environ['TEST_CAPTURE'] + '.scripts', 'a') as log:
    print(Path(sys.argv[0]).name, os.environ['TEST_PYTHON'], file=log)
if Path(sys.argv[0]).name != 'wk-codex.py':
    runpy.run_path(sys.argv[0], run_name='__main__')
    sys.exit(0)
spec = importlib.util.spec_from_file_location('wk_codex', sys.argv[0])
wk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wk)
calls = []

class FakeRPC:
    def __init__(self, **kwargs): pass
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def call(self, method, params):
        calls.append([method, params])
        return {'thread': {'id': 'launcher-thread', 'cwd': os.environ['TEST_PROJECT'],
                           'status': {'type': 'idle'}, 'turns': []}}

wk.RPC = FakeRPC
status = wk.main(sys.argv[1:])
Path(os.environ['TEST_CAPTURE']).write_text(json.dumps({
    'python': os.environ['TEST_PYTHON'], 'argv': sys.argv[1:], 'calls': calls,
}))
sys.exit(status)
'''


class PythonLauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='wk launchers ')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.path = self.base / 'path with spaces'
        self.path.mkdir()
        # No host Python executables may leak into the selector's PATH scan.
        for command in ('dirname', 'awk', 'sort', 'cut', 'ps', 'cat'):
            executable = shutil.which(command)
            self.assertIsNotNone(executable, command)
            (self.path / command).symlink_to(executable)
        self.runner = self.base / 'adapter runner.py'
        self.runner.write_text(ADAPTER_RUNNER)
        self.home = self.base / 'home'
        self.conf = self.home / '.config/sc'
        self.conf.mkdir(parents=True)
        self.project = self.base / 'project with spaces'
        (self.project / '.codex').mkdir(parents=True)
        self.codex_home = self.home / '.codex'
        self.codex_home.mkdir()
        self.codex_home.joinpath('config.toml').write_text(
            'developer_instructions = "User instructions"\n'
            '[sandbox_workspace_write]\nwritable_roots = ["/user-root"]\n')
        self.project.joinpath('.codex/config.toml').write_text(
            'developer_instructions = "Project instructions"\n'
            '[sandbox_workspace_write]\nwritable_roots = ["/project-root"]\n')
        self.conf.joinpath('projects.conf').write_text(f'example|{self.project}|codex\n')
        self.screen = self.base / 'fake screen'
        self.screen.write_text('#!/bin/sh\nexit 0\n')
        self.screen.chmod(0o755)
        self.capture = self.base / 'capture.json'
        self.env = {
            'PATH': str(self.path), 'HOME': str(self.home),
            'CODEX_HOME': str(self.codex_home), 'WK_CONF_DIR': str(self.conf),
            'WK_SCREEN': str(self.screen),
            'WK_CODEX_STATE_DIR': str(self.base / 'bindings'),
            'WK_CLAUDE_TMP_ROOT': str(self.base / 'scratch root'),
            'WK_LINEAGE_FILE': str(self.base / 'lineage.json'),
            'TEST_CAPTURE': str(self.capture), 'TEST_PROJECT': str(self.project),
        }
        self.python('python3', tomllib=False)

    def python(self, name, tomllib=True):
        executable = self.path / name
        executable.write_text(textwrap.dedent(f'''\
            #!/bin/sh
            if [ "${{1:-}}" = "-c" ] && [ "${{2:-}}" = "import tomllib" ]; then
                exit {0 if tomllib else 1}
            fi
            export TEST_PYTHON={shlex.quote(name)} TEST_HAS_TOMLLIB={int(tomllib)}
            exec {shlex.quote(sys.executable)} {shlex.quote(str(self.runner))} "$@"
        '''))
        executable.chmod(0o755)
        return executable

    def launch(self, entry, *args):
        return subprocess.run([str(ROOT / 'bin' / entry), *args], env=self.env,
                              cwd=self.base, text=True, capture_output=True, timeout=15)

    def assert_configured_launch(self, entry, args, interpreter):
        result = self.launch(entry, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'OK example-1 {self.project} agent=codex', result.stdout)
        captured = json.loads(self.capture.read_text())
        self.assertEqual(captured['python'], interpreter)
        self.assertEqual(captured['argv'], ['req' if entry == 'sc-req' else 'new',
                                            'example', str(self.project)])
        params = next(p for method, p in captured['calls'] if method == 'thread/start')
        self.assertEqual(params['cwd'], str(self.project))
        self.assertTrue(params['developerInstructions'].startswith('Project instructions\n\n'))
        pad = params['config']['shell_environment_policy.set.WK_SCRATCH']
        self.assertIn(pad, params['developerInstructions'])
        self.assertEqual(params['config']['sandbox_workspace_write.writable_roots'],
                         ['/project-root', pad])
        self.assertTrue(Path(pad).is_dir())

    def test_req_selects_tomllib_python_and_preserves_config(self):
        self.python('python3.11')
        self.assert_configured_launch('sc-req', ['example', str(self.project)], 'python3.11')

    def test_sc_selects_same_python_and_preserves_config(self):
        self.python('python3.11')
        self.assert_configured_launch('sc', ['new', 'example', str(self.project)], 'python3.11')

    def test_req_honors_explicit_python_with_spaces(self):
        self.python('python3.11')
        self.env['WK_PYTHON3'] = str(self.python('custom python'))
        self.assert_configured_launch('sc-req', ['example', str(self.project)], 'custom python')

    def test_req_honors_python_from_sc_conf(self):
        self.python('python3.11')
        custom = self.python('configured python')
        self.conf.joinpath('sc.conf').write_text(f'WK_PYTHON3={shlex.quote(str(custom))}\n')
        self.assert_configured_launch('sc-req', ['example', str(self.project)], 'configured python')

    def test_req_falls_back_when_no_tomllib_python_exists(self):
        result = self.launch('sc-req', 'example', str(self.project))
        self.assertEqual(result.returncode, 0, result.stderr)
        captured = json.loads(self.capture.read_text())
        self.assertEqual(captured['python'], 'python3')
        params = next(p for method, p in captured['calls'] if method == 'thread/start')
        self.assertNotIn('sandbox_workspace_write.writable_roots', params['config'])
        self.assertIn('shell_environment_policy.set.WK_SCRATCH', params['config'])

    def test_req_preserves_claude_passthrough_status(self):
        self.python('python3.11')
        result = self.launch('sc-req', '--help')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('usage: sc-req', result.stdout)
        captured = json.loads(self.capture.read_text())
        self.assertEqual(captured['python'], 'python3.11')
        self.assertEqual(captured['calls'], [])
        # The Gemini adapter is consulted after Codex passes, with the same interpreter.
        scripts = Path(f'{self.capture}.scripts').read_text().splitlines()
        self.assertIn('wk-gemini.py python3.11', scripts)

    def test_req_preserves_adapter_failure_status(self):
        failing = self.path / 'failing python'
        failing.write_text('#!/bin/sh\nexit 42\n')
        failing.chmod(0o755)
        self.env['WK_PYTHON3'] = str(failing)
        result = self.launch('sc-req', 'example', str(self.project))
        self.assertEqual(result.returncode, 42, result.stderr)
        self.assertFalse((self.base / 'bindings').exists())


if __name__ == '__main__':
    unittest.main()

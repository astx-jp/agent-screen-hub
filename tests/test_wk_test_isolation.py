"""Shell suites must not source the caller's sc.conf, which can swap their fake screen for the real one."""
from pathlib import Path
import re
import unittest

TESTS = Path(__file__).resolve().parent


class TestIsolation(unittest.TestCase):
    def test_suites_that_use_the_cli_drop_the_callers_configuration(self):
        for suite in [*TESTS.glob('test_wk_*.sh'), TESTS/'run.sh', TESTS/'run-all.sh']:
            text = suite.read_text()
            if suite.name.startswith('run') or re.search(r'bin/(wk|sc)(-req)?\b(?!-)', text):
                with self.subTest(suite=suite.name):
                    self.assertRegex(text, r'(?m)^\s*unset .*SC_CONF_FILE|WK_\|SC_CONF_FILE|env -i ')


if __name__ == '__main__':
    unittest.main()

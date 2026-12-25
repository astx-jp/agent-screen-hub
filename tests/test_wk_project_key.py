#!/usr/bin/env python3
"""Fixed Claude Code project-directory examples, independent of wk's encoders."""

import importlib.util
import os
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("wk_usage_keys", ROOT / "bin/wk-usage.py")
wk_usage = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wk_usage)

# External contract confirmed with Claude Code in PR #6: replace each
# non-ASCII-alphanumeric character separately; preserve case and repeated '-'.
# Do not derive these expected values with either production implementation.
CASES = (
    ("/Users/example.user/project_name", "-Users-example-user-project-name"),
    ("/Users/test/a..b__c", "-Users-test-a--b--c"),
    ("/var/folders/ab/1_hz32.foo/T", "-var-folders-ab-1-hz32-foo-T"),
    ("/private/var/folders/ab/1_hz32.foo/T", "-private-var-folders-ab-1-hz32-foo-T"),
    ("/Work/AbC123-z_9.v2", "-Work-AbC123-z-9-v2"),
    ("/Work/a [b](c)@d+e", "-Work-a--b--c--d-e"),
)


class ProjectKeyTests(unittest.TestCase):
    def test_shell_project_keys_match_fixed_claude_examples(self):
        env = {key: value for key, value in os.environ.items()
               if not key.startswith("WK_") and key not in ("BASH_ENV", "SC_CONF_FILE")}
        for path, expected in CASES:
            with self.subTest(path=path):
                result = subprocess.run(
                    ["bash", "-c", '. "$1"; wk_encode_project_key "$2"',
                     "project-key-test", str(ROOT / "bin/wk-common.sh"), path],
                    env=env, text=True, capture_output=True, timeout=10,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, expected + "\n")

    def test_usage_prefixes_match_fixed_claude_examples(self):
        for path, expected in CASES:
            with self.subTest(path=path):
                # Usage prefixes include one trailing directory separator.
                self.assertEqual(wk_usage._encode_prefix(path), expected + "-")
                self.assertEqual(wk_usage._encode_prefix(path + "/"), expected + "-")


if __name__ == "__main__":
    unittest.main()

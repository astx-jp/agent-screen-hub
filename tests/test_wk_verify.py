"""Exercise the real sandbox, the protected comparison, and both sc execution paths."""
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
BASE = "1" * 40
KEY = "test_wk_sample.Sample.test_value"


class MeasuredVerification(unittest.TestCase):
    """Exercise the measured sc-run and its pinned driver inside the collector."""

    def test_pinned_driver_preserves_filenames(self):
        with tempfile.TemporaryDirectory() as work:
            temp = Path(work).resolve()
            verification = runpy.run_path(str(ROOT / "bin/sc-run.py"))["Verification"]
            verifier = verification(dict(verify="tests/verify.sh", dir=str(ROOT)), temp)
            self.addCleanup(verifier.scratch.cleanup)
            self.assertEqual(verifier.driver.read_bytes(), (ROOT / "bin/sc_verify.py").read_bytes())

            def signature(name):
                row = dict(source="tests/test_wk_verify.py", events=[["case", "error", str(temp / name)]])
                return verifier.api["signature"](row, ROOT, temp)

            self.assertNotEqual(signature("tmpmanifest"), signature("tmpmetadata"))
            self.assertNotEqual(signature("tmp.abcdefghij"), signature("tmp.klmnopqrst"))

    def test_signature_ignores_generated_names(self):
        api = runpy.run_path(str(ROOT / "bin/sc_verify.py"))
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            (root / "tests").mkdir()
            script = root / "tests/test_wk_sample.sh"

            def signature(detail):
                row = dict(source="tests/test_wk_sample.sh", events=[["case", "exit", detail]])
                return api["signature"](row, root, root / "temp")

            cache = "couldn't create cache file '/var/folders/a/T/xcrun_db-%s' (errno=%s)"
            self.assertEqual(signature(cache % ("A4AEnJyz", 1)), signature(cache % ("b5BFoKza", 1)))
            self.assertNotEqual(signature(cache % ("A4AEnJyz", 1)), signature(cache % ("A4AEnJyz", 2)))
            for source, same in (('T="$TMPDIR/marker.XXXXXX"\nmktemp "$T"\n', True),
                                 ('T="$TMPDIR/marker.XXXXXX"\nmktemp "$OTHER"\n', False)):
                script.write_text(source)
                values = {signature(f"{root}/temp/marker.{name}") for name in ("abcdef", "ghijkl")}
                self.assertEqual(len(values) == 1, same, source)

    def test_class_fixture_names_are_normalized(self):
        api = runpy.run_path(str(ROOT / "bin/sc_verify.py"))
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            (root / "tests").mkdir()
            (root / "tests/test_wk_sample.py").write_text('''import tempfile, unittest
class Sample(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.d.cleanup)
    def test_one(self): self.fail(self.d.name)
    def test_two(self): self.fail(self.d.name)
''')
            signatures = []
            for name in ("a", "b"):
                temp = root / name
                temp.mkdir()
                rows = api["collect"](root, temp, trusted=True)
                self.assertEqual(len(rows), 2)
                signatures.append([api["signature"](dict(row, source="tests/test_wk_sample.py"), root, temp)
                                   for row in rows.values()])
            self.assertEqual(*signatures)

    def test_missing_command_line_tools(self):
        environment = runpy.run_path(str(ROOT / "bin/sc_verify.py"))["environment"]
        environment.__globals__["DEVELOPER_DIR"] = "/nonexistent"
        with self.assertRaisesRegex(ValueError, "Command Line Tools"):
            environment()


class Registration(unittest.TestCase):
    def test_sandboxed_cases_run_in_the_trusted_phase(self):
        # A sandbox cannot start another one, so a case left out of the list never tests anything.
        listed = runpy.run_path(str(ROOT / "bin/sc_verify.py"))["VERIFY_INTEGRATIONS"]
        names = unittest.TestLoader().getTestCaseNames(Verify)
        self.assertCountEqual(listed, ["test_wk_verify.Verify." + name for name in names])


class Verify(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p = Path(tmp.name).resolve()
        self.tree = self.p / "tree"
        tests = self.tree / "tests"
        tests.mkdir(parents=True)
        self.shell = tests / "test_wk_sample.sh"
        self.shell.write_text('test -z "$SC_CONF_FILE$WK_DEPTH$STY"\n')
        self.case = tests / "test_wk_sample.py"
        self.case.write_text('''import os, unittest
from pathlib import Path
class Sample(unittest.TestCase):
    def test_value(self):
        value = (Path(__file__).parents[1]/"value").read_text()
        self.assertEqual(value, "good")
    def test_skip(self):
        self.skipTest("fixed")
''')
        self.value = self.tree / "value"
        self.value.write_text("good")
        self.baseline = self.p / "baseline"
        self.cli = self.p / "cli"
        self.cli.write_text('#!/bin/sh\necho \'{"response":"ok","session_id":"s","usage":{"tokens":3}}\'\n')
        self.cli.chmod(0o700)
        screen = self.p / "screen"
        screen.write_text('#!/bin/sh\necho "No Sockets found"\nexit 1\n')
        screen.chmod(0o700)
        self.env = dict(os.environ, HOME=str(self.p), WK_SPAWN_BASE=str(self.p / "base"),
                        WK_SCREEN=str(screen), WK_GEMINI_BIN=str(self.cli), SC_MAX_ACTIVE="0",
                        SC_MAX_ACTIVE_GLOBAL="0", WK_SPAWN_CANCEL_GRACE_SEC="0")
        for k in ("SC_CONF_FILE", "WK_CONF_DIR", "WK_NOTIFY_EVENTS", "WK_DEPTH", "WK_ROOT", "WK_SESSION_NAME"):
            self.env.pop(k, None)

    def driver(self, *args, code=0):
        result = subprocess.run([str(ROOT / "tests/verify.sh"), "--base", BASE, *args],
                                cwd=self.tree, capture_output=True, text=True, timeout=30,
                                env=dict(self.env, SC_CONF_FILE="/forbidden", WK_DEPTH="6"))
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)

    def record(self):
        self.driver("--record", self.baseline)

    def check(self, code):
        report = self.p / "report"
        report.unlink(missing_ok=True)
        self.driver("--baseline", self.baseline, "--report", report, "--fix", KEY, code=code)
        return json.loads(report.read_text())

    def test_known_changed_reason_missing_and_improved(self):
        self.value.write_text("old")
        self.record()
        self.assertEqual(self.check(0)["changes"]["known"], [KEY])
        self.value.write_text("new")
        report = self.check(2)
        self.assertEqual(report["changes"]["review"], [KEY])
        self.assertEqual(len(report["retries"][KEY]), 2)
        self.value.write_text("good")
        self.assertEqual(self.check(0)["changes"]["improved"], [KEY])
        self.case.write_text(self.case.read_text().replace("test_value", "test_other"))
        self.assertIn(KEY, self.check(2)["changes"]["missing"])

    def test_admission_ps_in_sandbox(self):
        self.shell.write_text('''set -eu
ps_path=$(command -v ps)
test "$ps_path" = "$WK_VERIFY_PS"
test ! -u "$ps_path"
test ! -g "$ps_path"
test "$(ps -p $$ -o pid= | tr -d ' ')" = "$$"
test -n "$(ps -o lstart= -p $$)"
test -n "$(ps -o stat= -p $$)"
if touch "${0%/*}/forbidden"; then exit 1; fi
''')
        self.record()
        self.assertEqual(json.loads(self.baseline.read_text())["counts"], {"pass": 2, "skip": 1})
        self.assertEqual(self.check(0)["changes"]["known"], [])
        # Adding a tool that uses ps must not change how ps is prepared.
        (self.tree / "bin").mkdir()
        (self.tree / "bin/sc-admission.py").touch()
        self.assertEqual(self.check(0)["changes"]["improved"], [])

    def test_termination_removes_scratch(self):
        self.shell.write_text('touch "$TMPDIR/leftover"\nsleep 60\n')
        scratch = self.p / "scratch"
        scratch.mkdir()
        proc = subprocess.Popen([str(ROOT / "tests/verify.sh")], cwd=self.tree, start_new_session=True,
                                env=dict(self.env, WK_TMP_DIR=str(scratch)),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(200):
                if list(scratch.glob("*/leftover")):
                    break
                time.sleep(.05)
            self.assertTrue(list(scratch.glob("*/leftover")))
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=5)
            self.assertEqual(list(scratch.iterdir()), [])
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()

    def test_pty_only_for_common(self):
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        outside = os.ttyname(slave)
        common = self.shell.with_name("test_wk_common.sh")
        common.write_text(f"""exec python3 -I -c '
import os, tty
master, slave = os.openpty()
tty.setraw(slave)
os.write(master, b"x")
assert os.read(slave, 1) == b"x"
os.write(slave, b"y")
assert os.read(master, 1) == b"y"
for mode in (os.O_RDONLY, os.O_WRONLY):
    try:
        os.open("{outside}", mode | os.O_NOCTTY)
    except PermissionError:
        continue
    raise AssertionError("external pty accessible")
'
""")
        self.shell.write_text("""exec python3 -I -c '
import os
try:
    os.openpty()
except PermissionError:
    pass
else:
    raise AssertionError("unexpected pty permission")
'
""")
        self.record()
        rows = json.loads(self.baseline.read_text())["rows"]
        for script in (common, self.shell):
            row = rows["tests/" + script.name]
            self.assertEqual(row["status"], "pass", row["events"])

    def test_flaky_and_empty_hold(self):
        self.case.write_text(self.case.read_text().replace('self.assertEqual(value, "good")',
                             'if not __import__("sys").argv[1]: self.assertEqual(value, "good")'))
        self.record()
        self.value.write_text("bad")
        report = self.check(2)
        self.assertEqual(report["changes"]["flaky"], [KEY])
        self.assertEqual([r["status"] for r in report["retries"][KEY]], ["pass", "pass"])
        self.case.write_text("")
        self.assertFalse(self.check(2)["complete"])

    def test_mktemp_signature_preserves_reason_and_raw_path(self):
        self.shell.write_text('mktemp "$TMPDIR/marker.XXXXXX"\nprintf "%s/file." "$TMPDIR"\n'
                              'cat "${0%/*}/../reason"\nexit 1\n')
        reason = self.tree / "reason"
        reason.write_text("actual")
        key = "tests/test_wk_sample.sh"
        self.record()
        before = json.loads(self.baseline.read_text())["rows"][key]
        report = self.check(0)
        self.assertNotEqual(before["events"], report["rows"][key]["events"])
        self.assertIn("/marker.", before["events"][0][2])
        self.assertEqual(report["changes"]["known"], [key])
        self.assertEqual(report["retries"], {})
        reason.write_text("broken")
        report = self.check(2)
        self.assertEqual(report["changes"]["review"], [key])
        self.assertEqual(len(report["retries"][key]), 2)

    def test_tmp_filenames_are_diagnostics(self):
        self.shell.write_text('printf "%s/" "$TMPDIR"\ncat "${0%/*}/../name"\nexit 1\n')
        name = self.tree / "name"
        name.write_text("tmpmanifest")
        self.record()
        name.write_text("tmpmetadata")
        report = self.check(2)
        self.assertEqual(report["changes"]["known"], [])
        self.assertEqual(report["changes"]["review"], ["tests/test_wk_sample.sh"])

    def test_tempfile_and_fixed_sibling(self):
        self.case.write_text(self.case.read_text().replace(
            'self.assertEqual(value, "good")',
            '''import tempfile
        with tempfile.TemporaryDirectory() as folder:
            self.fail(str(Path(folder) / value))'''))
        self.value.write_text("tmpmanifest")
        self.record()
        self.assertEqual(self.check(0)["changes"]["known"], [KEY])
        self.value.write_text("tmpmetadata")
        self.assertEqual(self.check(2)["changes"]["review"], [KEY])

    def test_adjacent_baseline_uses_measured_implementation(self):
        runner = self.p / "runner"
        (runner / "tests").mkdir(parents=True)
        (runner / "bin").mkdir()
        (self.tree / "bin").mkdir()
        script = "bin/sc-run.py"
        (runner / script).write_text("raise AssertionError('runner implementation')\n")
        (self.tree / script).write_text("value = 'good'\n")
        check = '''import runpy, unittest
from pathlib import Path
class Implementation(unittest.TestCase):
    def test_script(self):
        root = Path(__file__).parents[1]
        with self.assertRaises(PermissionError):
            (root / 'value').write_text('changed')
        self.assertEqual(runpy.run_path(str(root / 'bin/sc-run.py'))['value'], 'good')
'''
        name = "tests/test_wk_verify.py"
        (self.tree / name).write_text(check)
        (runner / name).write_text(check + "    def test_added(self): pass\n")
        self.driver("--runner-root", runner, "--record", self.baseline)
        key = "test_wk_verify.Implementation.test_script"
        before = json.loads(self.baseline.read_text())
        self.assertEqual(before["rows"][key]["phase"], "sandbox")
        self.assertEqual(before["rows"][key]["status"], "pass")
        self.assertNotIn("test_wk_verify.Implementation.test_added", before["python_plan"])
        shutil.copyfile(runner / name, self.tree / name)
        (self.tree / script).write_text("value = 'broken'\n")
        report = self.p / "report"
        self.driver("--runner-root", runner, "--baseline", self.baseline, "--report", report, code=2)
        after = json.loads(report.read_text())
        self.assertEqual(after["changes"]["review"], [key])
        self.assertEqual(after["changes"]["added"], ["test_wk_verify.Implementation.test_added"])
        self.assertEqual([r["phase"] for r in after["retries"][key]], ["sandbox"] * 2)
        self.assertEqual(self.value.read_text(), "good")

    def test_trusted_phase_and_changed_test(self):
        runner = self.p / "runner"
        (runner / "bin").mkdir(parents=True)
        (runner / "tests").mkdir()
        driver = runner / "bin/sc_verify.py"
        shutil.copyfile(ROOT / "bin/sc_verify.py", driver)
        (self.tree / "bin").mkdir()
        shutil.copyfile(driver, self.tree / "bin/sc_verify.py")
        name = "tests/test_wk_verify.py"
        (runner / name).write_text('''import subprocess, unittest
class Verify(unittest.TestCase):
    def test_generic_isolation(self):
        subprocess.run(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)",
                        "/usr/bin/true"], check=True)
''')
        shutil.copyfile(runner / name, self.tree / name)

        def measure():
            p = subprocess.run([sys.executable, "-I", "-B", str(driver)], cwd=self.tree,
                               env=self.env, capture_output=True, text=True, timeout=30)
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)  # measurement only
            return json.loads(p.stdout.splitlines()[-2])

        report = measure()
        key = "test_wk_verify.Verify.test_generic_isolation"
        self.assertNotIn(key, report["rows"])
        self.assertEqual(report["runner_checks"][key]["status"], "pass", report)
        self.assertEqual(report["runner_checks"][key]["phase"], "trusted")
        self.assertEqual(report["counts"], {"pass": 2, "skip": 1})
        self.assertEqual(report["runner_counts"], {"pass": 1})
        self.assertEqual(report["rows"][KEY]["phase"], "sandbox")
        self.assertCountEqual(report["python_plan"], [KEY, "test_wk_sample.Sample.test_skip", key])
        self.assertTrue(report["complete"])
        self.case.unlink()
        report = measure()
        self.assertFalse(report["complete"])
        self.assertIn("no executed Python cases", report["problems"])
        (self.tree / name).write_text("raise AssertionError('changed')\n")
        report = measure()
        self.assertFalse(report["complete"])
        self.assertNotIn(key, report["rows"])
        self.assertIn("trusted integration input differs", report["problems"][0])

    def test_detached_runner_pass_is_not_candidate_evidence(self):
        runner = self.p / "runner"
        key = "test_wk_run.StructuredRun.test_detached_verification_runs"
        for root in (runner, self.tree):
            (root / "tests").mkdir(parents=True, exist_ok=True)
            (root / "bin").mkdir()
            (root / "bin/sc_verify.py").touch()
            (root / "tests/test_wk_run.py").write_text('''import subprocess, unittest
from pathlib import Path
class StructuredRun(unittest.TestCase):
    def test_detached_verification_runs(self):
        subprocess.run(["bash", Path(__file__).parents[1] / "bin/sc-spawner.sh"], check=True)
''')
        spawner = "bin/sc-spawner.sh"
        (runner / spawner).write_text("exit 0\n")
        (self.tree / spawner).write_text("exit 1\n")
        self.driver("--runner-root", runner, "--record", self.baseline)
        base = json.loads(self.baseline.read_text())
        self.assertNotIn(key, base["rows"])
        self.assertEqual(base["runner_checks"][key]["status"], "pass")

        def compare(code):
            path = self.p / "report"
            path.unlink(missing_ok=True)
            self.driver("--runner-root", runner, "--baseline", self.baseline,
                        "--report", path, "--fix", key, code=code)
            report = json.loads(path.read_text())
            self.assertNotIn(key, report["rows"])
            self.assertNotIn(key, report["retries"])
            return report

        (self.tree / spawner).write_text("exit 2\n")
        result = compare(2)
        self.assertEqual(result["decision"], "hold")
        self.assertIn(spawner, str(result["problems"]))
        self.assertEqual(result["counts"], {"pass": 2, "skip": 1})
        self.assertEqual(result["runner_counts"], {"pass": 1})
        shutil.copyfile(runner / spawner, self.tree / spawner)
        self.assertEqual(compare(0)["decision"], "pass")
        (runner / spawner).write_text("exit 3\n")
        shutil.copyfile(runner / spawner, self.tree / spawner)
        self.assertEqual(compare(2)["runner_counts"], {"error": 1})

    def sc(self, *args):
        # --auto runs in a new worktree of the committed HEAD.
        for command in (("init", "-q"), ("add", "-A"),
                        ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                         "commit", "-q", "--allow-empty", "-m", "fixture")):
            subprocess.run(["git", *command], cwd=self.tree, env=self.env, check=True, capture_output=True)
        p =subprocess.run([str(ROOT / "bin/sc"), "run", "gemini", "--auto", *args, "-"],
                           cwd=self.tree, env=self.env, input="test", capture_output=True, text=True, timeout=40)
        self.assertTrue(p.stdout, p.stderr)
        return json.loads(p.stdout)

    def test_generic_isolation(self):
        self.env["PRIVATE_TEST_VALUE"] = "secret"
        (self.p / "outside").write_text("private")
        (self.tree / "check.py").write_text('''import os, pathlib, socket
assert "PRIVATE_TEST_VALUE" not in os.environ
for path, mode in (("../outside","r"), ("value","w"), ("../outside","w")):
    try: open(path, mode)
    except PermissionError: continue
    raise AssertionError(path)
try: socket.socket().bind(("127.0.0.1", 0))
except PermissionError: pass
else: raise AssertionError("unexpected network access")
pathlib.Path.home().joinpath("ok").touch()
''')
        row = self.sc("--verify", "python3 check.py", "--fix-rounds", "0")
        self.assertEqual(row["status"], "ok", row)
        self.assertEqual((self.p / "outside").read_text(), "private")
        self.assertEqual(self.value.read_text(), "good")

    def test_generic_git_is_read_only(self):
        (self.tree / "check.sh").write_text('''set -e
test -z "$(git status --short)"
git log -1 --format=%s | grep fixture
common=$(git rev-parse --path-format=absolute --git-common-dir)
test -r "$common/HEAD"
if touch "$common/forbidden"; then exit 1; fi
if git update-ref refs/heads/forbidden HEAD; then exit 1; fi
if cat "$common/../../outside"; then exit 1; fi
if cat "$common/../value"; then exit 1; fi
''')
        (self.p / "outside").write_text("private")
        row = self.sc("--verify", "sh check.sh", "--fix-rounds", "0")
        self.assertEqual(row["status"], "ok", row)
        self.assertFalse((self.tree / ".git/forbidden").exists())
        # An agent must not be able to point the grant at another folder.
        self.cli.write_text(self.cli.read_text().replace("#!/bin/sh\n", f"""#!/bin/sh
git init -q {self.p}/other
echo "gitdir: {self.p}/other/.git" > .git
"""))
        row = self.sc("--verify", f"cat {self.p}/other/.git/HEAD", "--fix-rounds", "0")
        self.assertEqual(row["status"], "verify_failed", row)
        self.assertIn("not permitted", row["verify"][0]["output"])

    def verify_in(self, directory, command):
        """Verify an existing checkout; --auto would make a new worktree beside it."""
        p = subprocess.run([str(ROOT / "bin/sc"), "run", "gemini", "--dir", str(directory), "--verify", command,
                            "--fix-rounds", "0", "-"],
                           cwd=self.p, env=self.env, input="test", capture_output=True, text=True, timeout=40)
        self.assertTrue(p.stdout, p.stderr)
        return json.loads(p.stdout)

    def bare(self, *worktrees):
        self.sc()
        def git(*args):
            subprocess.run(["git", *args], cwd=self.p, env=self.env, check=True, capture_output=True)
        git("clone", "-q", "--bare", str(self.tree), "bare")
        for name in worktrees:
            git("-C", "bare", "worktree", "add", "-q", "--detach", name)
        return self.p / "bare"

    def test_bare_repository_hides_sibling_worktrees(self):
        bare = self.bare("one", "two")
        for name in (".env", "two/.env", "two/sharedindex.abc"):
            (bare / name).write_text("SECRET-MARK")
        row = self.verify_in(bare / "one", """set -e
test -z "$(git status --short)"
git log -1 --format=%s | grep fixture
git worktree list | grep two
git fsck
(cd .. && git log -1 --format=%s)
for path in ../.env ../two/.env ../two/value ../two/sharedindex.abc; do
  if cat "$path"; then exit 1; fi
done
if ls ../two; then exit 1; fi""")
        self.assertEqual(row["status"], "ok", row)
        self.assertNotIn("SECRET-MARK", row["verify"][0]["output"])
        self.assertNotIn("git_unavailable", row["verify"][0])
        # A worktree that another process is still adding has an empty entry.
        (bare / "worktrees/half").mkdir()
        (bare / "worktrees/half/gitdir").touch()
        nested = runpy.run_path(str(ROOT / "bin/sc_verify.py"))["nested_worktree"]
        self.assertIsNone(nested(bare))

    def test_worktree_among_git_entries_disables_git(self):
        bare = self.bare("one", "worktrees/two")
        (bare / "worktrees/two/.env").write_text("SECRET-MARK")
        row = self.verify_in(bare / "one", "cat ../worktrees/two/.env")
        self.assertEqual(row["status"], "verify_failed", row)
        self.assertNotIn("SECRET-MARK", row["verify"][0]["output"])
        self.assertIn("worktrees/two", row["verify"][0]["git_unavailable"])
        away = 'cd "$TMPDIR" && test -z "$(%s)"'
        for command in ('test -z "$(git status --short)"', away % f"git --git-dir={bare} log",
                        away % f"git --git-dir {bare} log", away % f"GIT_DIR={bare} git log",
                        away % f"git clone {bare} copy"):
            with self.subTest(command=command):
                row = self.verify_in(bare / "one", command)
                self.assertEqual([(v["exit_code"], v["decision"]) for v in row["verify"]], [(0, "hold")], row)

    def test_failed_git_does_not_pass(self):
        self.sc()
        changed = self.tree / "tests"
        (changed / "new").write_text("change")
        # A repository of the command's own is not affected.
        own = """git init -q "$TMPDIR/own" && cd "$TMPDIR/own" && git status --short
if git rev-parse --verify missing; then exit 1; fi"""
        init = 'git init -q "$TMPDIR/own"\n'
        for command, decision in (('test -z "$(git status --porcelain)"', "hold"), ("test -f new", "pass"),
                                  ("git --version", "pass"), (own, "pass"),
                                  # The repository that git works on counts, not the current directory.
                                  (f'cd "$TMPDIR" && test -z "$(git -C {changed} status --porcelain)"', "hold"),
                                  (init + '! git -C "$TMPDIR/own" rev-parse --verify missing', "pass"),
                                  (init + '! git -c a.b=c -C "$TMPDIR" -C own rev-parse --verify missing', "pass"),
                                  (init + '! git --git-dir=own/.git -C "$TMPDIR" rev-parse --verify missing', "pass"),
                                  (init + '! GIT_DIR="$TMPDIR/own/.git" git rev-parse --verify missing', "pass"),
                                  ('cd "$TMPDIR" && ! git status', "pass")):
            with self.subTest(command=command):
                row = self.verify_in(changed, command)
                entry = row["verify"][0]
                self.assertEqual((entry["exit_code"], entry["decision"]), (0, decision), row)
                self.assertEqual(row["status"], "ok" if decision == "pass" else "verify_failed")
                self.assertTrue(entry["git_unavailable"])
                self.assertEqual("problem" in entry, decision == "hold")
        # Where git works, or there is no repository, nothing is reported.
        outside = self.p / "plain"
        outside.mkdir()
        for directory, command in ((self.tree, "! git rev-parse --verify missing"), (outside, "! git status")):
            with self.subTest(directory=directory):
                row = self.verify_in(directory, command)
                self.assertEqual(row["status"], "ok", row)
                self.assertNotIn("git_unavailable", row["verify"][0])

    def test_generic_attempts_use_fresh_scratch(self):
        self.value.write_text("bad")
        self.cli.write_text(self.cli.read_text().replace("#!/bin/sh\n", '''#!/bin/sh
case "$*" in *--resume*) printf good > value;; esac
'''))
        row = self.sc("--verify", 'mkdir "$TMPDIR/build" "$HOME/build" && grep good value')
        self.assertEqual([v["decision"] for v in row["verify"]], ["repair", "pass"], row)

    def test_every_python_test_is_selected(self):
        # run.sh discovers test_*.py, not only test_wk_*.py.
        other = self.case.with_name("test_other.py")
        other.write_text("import unittest\nclass Other(unittest.TestCase):\n    def test_it(self): pass\n")
        self.record()
        baseline = json.loads(self.baseline.read_text())
        self.assertEqual(baseline["rows"]["test_other.Other.test_it"]["status"], "pass")
        other.write_text(other.read_text().replace("pass", "self.fail()"))
        report = self.check(2)
        self.assertEqual(report["changed_tests"], ["tests/test_other.py"])
        self.assertIn("test_other.Other.test_it", report["retries"])

    def test_changed_tests_are_reported(self):
        self.record()
        self.assertEqual(self.check(0)["changed_tests"], [])
        self.value.write_text("bad")
        self.cli.write_text(self.cli.read_text().replace("#!/bin/sh\n", '''#!/bin/sh
case "$*" in *--resume*) sed -i "" "s/good/bad/" tests/test_wk_sample.py;; esac
'''))
        row = self.suite("--verify-fix", KEY)
        self.assertEqual([(v["decision"], v["changed_tests"]) for v in row["verify"]],
                         [("repair", []), ("pass", ["tests/test_wk_sample.py"])], row)
        self.assertIn('"changed_tests": ["tests/test_wk_sample.py"]', row["verify"][-1]["output"])

    def suite(self, *args):
        return self.sc("--verify", "tests/verify.sh", "--verify-baseline", str(self.baseline),
                       "--verify-base", BASE, *args)

    def test_repair_and_no_progress(self):
        self.record()
        self.value.write_text("bad")
        row = self.suite("--verify-fix", KEY)
        self.assertEqual(row["status"], "verify_failed", row)
        self.assertEqual(len(row["verify"]), 1)
        self.assertEqual(row["usage_total"]["tokens"], 6, row)
        self.cli.write_text(self.cli.read_text().replace("#!/bin/sh\n", '''#!/bin/sh
case "$*" in *--resume*) printf good > value;; esac
'''))
        row = self.suite("--verify-fix", KEY)
        self.assertEqual([v["decision"] for v in row["verify"]], ["repair", "pass"], row)
        self.assertEqual(row["verify"][-1]["runner_counts"], {})
        self.assertEqual(row["usage_total"]["tokens"], 6)

    def test_detached_hold(self):
        self.record()
        self.value.write_text("bad")
        proc = subprocess.Popen(["bash", str(ROOT / "bin/sc-spawner.sh")], env=self.env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            queued = self.suite("--detach")
            result = subprocess.run([str(ROOT / "bin/sc"), "result", queued["id"], "--wait", "30"],
                                    env=self.env, capture_output=True, text=True, timeout=40)
            row = json.loads(result.stdout)[0]
            self.assertEqual(row["status"], "verify_failed", row)
            self.assertEqual([v["decision"] for v in row["verify"]], ["hold"])
        finally:
            proc.terminate()
            proc.wait(timeout=5)

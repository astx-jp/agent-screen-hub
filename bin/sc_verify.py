"""Trusted sc verification driver. Only the collector and test commands enter the sandbox."""
import argparse
import collections
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
SANDBOX = "/usr/bin/sandbox-exec"
PS = Path("/bin/ps")
CODESIGN = "/usr/bin/codesign"
DEVELOPER_DIR = "/Library/Developer/CommandLineTools"
PROFILE = """
(version 1)
(deny default)
(import "system.sb")
(allow process-exec process-fork sysctl-read file-read-metadata file-map-executable)
(allow signal (target same-sandbox))
(allow system-info)
(allow file-read* (subpath (param "ROOT")) (subpath (param "TEMP"))
  (subpath "/bin") (subpath "/sbin") (subpath "/usr") (subpath "/opt/homebrew")
  (subpath "/Library/Developer") (subpath "/Applications/Xcode.app")
  (subpath "/private/etc") (subpath "/System")
  (literal "/dev/random") (literal "/dev/urandom") (literal "/dev/zero"))
(allow file-read* file-write* (subpath (param "TEMP")) (literal "/dev/null"))
(allow network* (local unix-socket (subpath (param "TEMP")))
                (remote unix-socket (subpath (param "TEMP"))))
(deny file-read* file-write* (subpath (param "STATE")))
"""
# Only the real screen suite needs a PTY. Darwin issues the extension for
# the slave created in this sandbox, not for other sessions' terminals.
COMMON_PTY = """
(allow pseudo-tty)
(allow file-read* file-write* file-ioctl (literal "/dev/ptmx"))
(allow file-read* file-write* file-ioctl
  (require-all (regex "^/dev/ttys[0-9]+$") (extension "com.apple.sandbox.pty")))
"""
# Generic --verify may read the repository behind a linked worktree. Only Git's own
# entries are named: a bare repository can hold worktrees and other files beside them.
# The directory itself can be listed, which git fsck needs; that shows names, not contents.
# Writes stay denied, and the private run state is denied again because the last rule wins.
GIT_ENTRIES = """HEAD FETCH_HEAD ORIG_HEAD MERGE_HEAD MERGE_MSG MERGE_MODE MERGE_RR MERGE_AUTOSTASH
AUTO_MERGE CHERRY_PICK_HEAD REVERT_HEAD REBASE_HEAD SQUASH_MSG COMMIT_EDITMSG BISECT_START BISECT_LOG
BISECT_NAMES BISECT_TERMS BISECT_HEAD BISECT_EXPECTED_REV BISECT_ANCESTORS_OK commondir config
config.worktree description gitdir hooks index info lfs logs modules objects packed-refs rebase-apply
rebase-merge refs reftable rr-cache sequencer shallow worktrees""".split()
GIT_READ = """
(allow file-read* (literal (param "GIT")) %s
  (require-all (prefix (string-append (param "GIT") "/sharedindex.")) (regex #"/sharedindex[.][0-9a-f]+$")))
(deny file-read* file-write* (subpath (param "STATE")))
""" % " ".join(f'(subpath (string-append (param "GIT") "/{name}"))' for name in GIT_ENTRIES)
# Fails only when Git cannot open the repository or read its commits, not on an unborn branch.
GIT_PROBE = "git rev-parse --git-dir && { ! git rev-parse -q --verify HEAD || git cat-file -e 'HEAD^{tree}'; }"
# Stands in for git where the sandbox keeps it from working. Repositories that the command
# makes in its own TMPDIR still work, so failures there do not count. What matters is the
# repository that git was told to use, not the current directory. In doubt, a failure counts.
GIT_SHIM = """#!/bin/sh
in_temp() {{
  case "$1" in {temp}|{temp}/*) return 0 ;; esac
  return 1
}}
own_repository() (
  while [ $# -gt 0 ]; do
    case "$1" in
      -C)
        case "$2" in
          "") ;;
          /*) cd "$2" || exit 1 ;;
          *) cd "./$2" || exit 1 ;;
        esac
        shift ;;
      --git-dir) GIT_DIR=$2; export GIT_DIR; shift ;;
      --git-dir=*) GIT_DIR=${{1#*=}}; export GIT_DIR ;;
      -c|--work-tree|--namespace|--super-prefix|--config-env|--attr-source) shift ;;
      -*) ;;
      *) break ;;
    esac
    shift
  done
  # These also read a repository named in their arguments or in the configuration.
  case "${{1-}}" in clone|fetch|pull|push|ls-remote|remote|submodule) exit 1 ;; esac
  if found=$(LC_ALL=C {git} rev-parse --path-format=absolute --git-common-dir 2>&1); then
    in_temp "$found"
  else
    # No repository at all, as opposed to one that cannot be opened.
    case "$found" in *"not a git repository (or any "*) in_temp "$(pwd -P)" ;; *) exit 1 ;; esac
  fi
)
{git} "$@"
rc=$?
if [ "$rc" -ge 128 ] && ! own_repository "$@" 2>/dev/null; then
  : > {marker}
fi
exit "$rc"
"""
START = "sc: sandbox started\n"


def scratch():
    parent = Path(os.environ.get("WK_TMP_DIR") or os.environ.get("TMPDIR") or Path.home()/".cache"/"wk")
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(prefix="v", dir=parent.resolve())


def test_environment(temp):
    home = temp / "home"
    home.mkdir(exist_ok=True)
    return dict(PATH=PATH, HOME=str(home), TMPDIR=str(temp), LANG="en_US.UTF-8",
                WK_SCRATCH_CLEANUP="0", PYTHONDONTWRITEBYTECODE="1",
                GIT_TERMINAL_PROMPT="0", PAGER="cat")


def git_directory(root):
    """Return the common .git directory of the checkout, if any."""
    env = dict(PATH=PATH, HOME=os.environ.get("HOME", ""), GIT_TERMINAL_PROMPT="0")
    try:
        p = subprocess.run(["git", "-C", str(root), "rev-parse", "--path-format=absolute",
                            "--git-common-dir"], env=env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    lines = os.fsdecode(p.stdout).splitlines()
    if p.returncode or len(lines) != 1:
        return None
    return Path(lines[0]).resolve()


def nested_worktree(git):
    """Return a worktree inside the entries that GIT_READ opens, if any."""
    for link in sorted(git.glob("worktrees/*/gitdir")):
        try:
            path = os.fsdecode(link.read_bytes()).rstrip("\n")
        except FileNotFoundError:
            continue  # another process is removing this worktree
        if not path:
            continue  # or adding it
        tree = (link.parent / path).parent.resolve()
        if tree.is_relative_to(git) and tree != git and tree.relative_to(git).parts[0] in GIT_ENTRIES:
            return tree
    return None


def git_failure(root, temp, state, git):
    """Return why git does not work in the sandbox, or an empty string."""
    cmd, env = sandbox(root, temp, state, ["/bin/sh", "-c", GIT_PROBE], git=git)
    try:
        p = subprocess.run(cmd, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, start_new_session=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)
    if not p.returncode:
        return ""
    lines = p.stdout.decode(errors="replace").strip().splitlines()
    return lines[-1] if lines else f"git exited {p.returncode}"


def watch_git(temp, env):
    """Put a git that records its failures first on PATH. Return the record's path."""
    folder = temp / ".sc-git"
    folder.mkdir()
    marker = folder / "failed"
    shim = folder / "git"
    shim.write_text(GIT_SHIM.format(git=shlex.quote(shutil.which("git", path=PATH) or "git"),
                                    temp=shlex.quote(str(temp)), marker=shlex.quote(str(marker))))
    shim.chmod(0o700)
    env["PATH"] = f"{folder}:{env['PATH']}"
    return marker


def sandbox(root, temp, state, command, *, common_pty=False, git=None):
    profile = PROFILE + COMMON_PTY if common_pty else PROFILE
    params = ["-D", f"ROOT={root}", "-D", f"TEMP={temp}", "-D", f"STATE={state}"]
    if git:
        profile += GIT_READ
        params += ["-D", f"GIT={git}"]
    cmd = [SANDBOX, *params, "-p", profile, "/bin/sh", "-c",
           'printf "sc: sandbox started\\n"; exec "$@"', "sc-verify", *command]
    return cmd, test_environment(temp)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def revision(root):
    def raise_error(exc):
        raise exc

    hashes = {}
    for folder, dirs, files in os.walk(root, onerror=raise_error):
        for name in dirs[:]:
            if name in (".git", "__pycache__"):
                dirs.remove(name)
            elif (Path(folder) / name).is_symlink():
                files.append(name)
        for name in files:
            if name == ".git" or name.endswith(".pyc"):
                continue
            path = Path(folder) / name
            if path.is_symlink():
                data = os.fsencode(os.readlink(path))
            elif path.is_file():
                data = path.read_bytes()
            else:
                raise ValueError(f"unsupported input {path}")
            hashes[str(path.relative_to(root))] = [path.lstat().st_mode, digest(data)]
    return digest(json.dumps(hashes, sort_keys=True).encode())


def environment():
    import tomllib
    # Without the tools, /usr/bin/python3 fails the same way before and after a change.
    if not (Path(DEVELOPER_DIR) / "usr/bin/python3").is_file():
        raise ValueError("missing Command Line Tools: " + DEVELOPER_DIR)
    tools = {}
    for name in ("bash", "screen", "python3", "git", "lsof", str(PS), CODESIGN):
        path = Path(shutil.which(name, path=PATH) or "").resolve()
        if not path.is_file():
            raise ValueError("missing tool: " + name)
        tools[name] = [str(path), digest(path.read_bytes())]
    return dict(os=platform.platform(), python=sys.version, executable=sys.executable,
                developer_dir=DEVELOPER_DIR, driver=digest(Path(__file__).read_bytes()), tools=tools)


# Sent as source so the runner installation and the baseline need no sandbox read grant.
COLLECT = r'''
import json, os, sys, time, traceback, unittest
sys.path.insert(0, sys.argv[2])
tests = os.path.join(sys.argv[2], "tests")
sys.path.insert(0, tests)
def cases(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from cases(t)
        else:
            yield t

class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.rows = {}
        self.generated = set()
        self.shared = set()
        self.running = False
        sys.addaudithook(self.audit)
    def audit(self, event, args):
        if event in ("tempfile.mkdtemp", "tempfile.mkstemp"):
            # Names made by class or module fixtures stay in use across tests.
            (self.generated if self.running else self.shared).add(os.fsdecode(args[0]))
    def startTest(self, t):
        super().startTest(t)
        self.start = time.monotonic()
        self.generated.clear()
        self.running = True
        self.rows[t.id()] = dict(status="incomplete", events=[])
    def stopTest(self, t):
        self.running = False
        if self.rows[t.id()]["events"]:
            self.rows[t.id()]["generated"] = sorted(self.generated | self.shared)
        self.rows[t.id()]["seconds"] = time.monotonic() - self.start
        super().stopTest(t)
    def addSuccess(self, t):
        self.rows[t.id()]["status"] = "pass"
    def addSkip(self, t, reason):
        self.event(t, "skip", reason)
    def addExpectedFailure(self, t, err):
        self.event(t, "expected", self.trace(err))
    def addUnexpectedSuccess(self, t):
        self.event(t, "unexpected", "")
    def trace(self, err):
        return "".join(traceback.format_exception(*err))
    def event(self, t, kind, detail):
        parent = getattr(t, "test_case", t)
        row = self.rows[parent.id()]
        if kind != "pass" and row["status"] not in ("failure", "error"):
            row["status"] = kind
        row["events"].append([t.id(), kind, detail])
    def addFailure(self, t, err):
        self.event(t, "failure", self.trace(err))
    def addError(self, t, err):
        self.event(t, "error", self.trace(err))
    def addSubTest(self, t, sub, err):
        kind = ("failure" if issubclass(err[0], t.failureException) else "error") if err else "pass"
        self.event(sub, kind, self.trace(err) if err else "")

loader = unittest.TestLoader()
suite = loader.loadTestsFromName(sys.argv[1]) if sys.argv[1] else loader.discover(tests, "test_*.py")
discovered = [t.id() for t in cases(suite)]
if not sys.argv[1] and sys.argv[3:]:
    excluded = set(sys.argv[3:])
    suite = unittest.TestSuite(t for t in cases(suite) if t.id() not in excluded)
plan = [t.id() for t in cases(suite)]
result = Result()
suite.run(result)
print("\nSC-RESULT " + json.dumps(dict(plan=plan, discovered=discovered, rows=result.rows, errors=loader.errors)), flush=True)
'''


def prepare_ps(temp, env):
    # Darwin refuses exec of setuid /bin/ps in a sandbox. Copy only its
    # bytes and sign locally without Apple's restricted entitlements.
    # This runs once per fresh scratch, before any candidate code starts.
    bindir = temp / "tools"
    bindir.mkdir(mode=0o700)
    ps = bindir / "ps"
    shutil.copyfile(PS, ps)
    try:
        signed = subprocess.run([CODESIGN, "--force", "--sign", "-", "--timestamp=none", str(ps)],
                                cwd=temp, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=15)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("sandbox ps signing timed out") from exc
    if signed.returncode:
        raise ValueError("cannot prepare sandbox ps: " + signed.stdout.decode(errors="replace")[-1000:])
    ps.chmod(0o500)
    env.update(PATH=str(bindir) + os.pathsep + PATH, WK_VERIFY_PS=str(ps))


def invoke(root, temp, command):
    common_pty = command == ["bash", str(root / "tests/test_wk_common.sh")]
    cmd, env = sandbox(root, temp, temp / "reserved", command, common_pty=common_pty)
    # Keep /usr/bin/python3 on the Command Line Tools in both suite snapshots.
    # Generic --verify commands use sandbox() directly and keep their usual environment.
    env["DEVELOPER_DIR"] = DEVELOPER_DIR
    # Do not depend on the measured tree: both snapshots need the same tools.
    prepare_ps(temp, env)
    p = subprocess.run(cmd, cwd=temp, env=env, stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = p.stdout.decode(errors="replace")
    if not out.startswith(START):
        raise ValueError("sandbox did not start: " + out[-1000:])
    return p.returncode, out[len(START):]


def collect(root, temp, target="", *, trusted=False, exclude=(), python_plan=None):
    start = time.monotonic()
    if target.endswith(".sh"):
        rc, out = invoke(root, temp, ["bash", str(root / target)])
        if rc < 0 or rc in (126, 127):
            raise ValueError(f"shell interrupted or unavailable ({rc}): " + out[-1000:])
        return {target: dict(status="pass" if rc == 0 else "failure", code=rc,
                             events=[] if not rc else [[target, "exit", out]],
                             seconds=time.monotonic() - start)}
    command = [sys.executable, "-I", "-B", "-c", COLLECT, target, str(root), *exclude]
    if trusted:
        p = subprocess.run(command, cwd=temp, env=test_environment(temp), stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        rc, out = p.returncode, p.stdout.decode(errors="replace")
    else:
        rc, out = invoke(root, temp, command)
    _, marker, raw = out.rpartition("\nSC-RESULT ")
    if rc or not marker:
        raise ValueError(f"collector exited {rc}: " + out[-1500:])
    data = json.loads(raw)
    rows = data["rows"]
    if data["errors"] or not data["discovered"] or sorted(rows) != sorted(data["plan"]):
        raise ValueError("incomplete discovery: " + str(data["errors"])[:1500])
    if python_plan is not None:
        python_plan.extend(data["discovered"])
    if target and list(rows) != [target]:
        raise ValueError("retry did not run " + target)
    for key, row in rows.items():
        if row["status"] == "incomplete" or "seconds" not in row:
            raise ValueError("incomplete: " + key)
    return rows


# Only these runner-owned tests start a sandbox themselves. Older baselines
# without sc_verify.py run the original StructuredRun cases in the sandbox.
RUN_INTEGRATIONS = tuple("test_wk_run.StructuredRun." + name for name in (
    "test_verify_repairs_in_same_session_for_each_agent", "test_verify_limit_and_missing_session",
    "test_verify_timeout_records_failure", "test_detached_verification_runs",
    "test_verify_cleanup_failure_keeps_result", "test_verify_holds_without_a_possible_fix",
    "test_verify_codex_usage_is_cumulative",
    "test_interruption_between_phases"))
VERIFY_INTEGRATIONS = tuple("test_wk_verify.Verify." + name for name in (
    "test_admission_ps_in_sandbox", "test_pty_only_for_common",
    "test_known_changed_reason_missing_and_improved", "test_flaky_and_empty_hold",
    "test_mktemp_signature_preserves_reason_and_raw_path", "test_trusted_phase_and_changed_test",
    "test_tmp_filenames_are_diagnostics", "test_tempfile_and_fixed_sibling",
    "test_adjacent_baseline_uses_measured_implementation", "test_generic_isolation",
    "test_repair_and_no_progress", "test_detached_hold", "test_changed_tests_are_reported", "test_every_python_test_is_selected",
    "test_generic_git_is_read_only", "test_generic_attempts_use_fresh_scratch",
    "test_termination_removes_scratch", "test_bare_repository_hides_sibling_worktrees",
    "test_worktree_among_git_entries_disables_git", "test_failed_git_does_not_pass",
    "test_detached_runner_pass_is_not_candidate_evidence"))
RUNNER_IMPLEMENTATION = ("bin/sc", "bin/sc-run.py", "bin/sc-spawner.sh", "bin/sc_verify.py",
                         "bin/sc-admission.py", "bin/wk-common.sh", "tests/verify.sh")


def integration_targets(root, files):
    targets = []
    if "tests/test_wk_verify.py" in files:
        targets.extend(VERIFY_INTEGRATIONS)
    if "tests/test_wk_run.py" in files and (root / "bin/sc_verify.py").exists():
        targets.extend(RUN_INTEGRATIONS)
    return targets


def differs(actual, expected):
    if actual.resolve() != actual:
        return True
    if not expected.exists() or not actual.exists():
        return expected.exists() != actual.exists()
    return (expected.read_bytes() != actual.read_bytes()
            or os.access(expected, os.X_OK) != os.access(actual, os.X_OK))


def check_runner(root, runner, targets, *, recording=False):
    if root == runner or root in runner.parents or runner in root.parents:
        raise ValueError("keep trusted integration runner separate from candidate")
    # Only the harness runs outside the sandbox. A baseline may predate
    # additions to it. Never import the measured tree into the runner.
    sources = {"tests/" + name.split(".")[0] + ".py" for name in targets}
    if set(targets).intersection(RUN_INTEGRATIONS):
        sources.update(("tests/fixtures/run/claude-success.json", "tests/fixtures/run/agy-success.json"))
    for name in sorted(sources.union(RUNNER_IMPLEMENTATION)):
        expected, actual = runner / name, root / name
        if expected.resolve() != expected:
            raise ValueError("unexpected trusted runner symlink: " + name)
        if name in sources and not recording and differs(actual, expected):
            raise ValueError("trusted integration input differs: " + name)


def measure(root, report, runner, baseline=None):
    files = {}
    # The same selection as tests/run.sh and tests/run-all.sh.
    for pattern in ("test_*.py", "test_wk_*.sh"):
        for path in sorted((root / "tests").glob(pattern)):
            if path.resolve() != path or not path.is_file():
                raise ValueError(f"expected a regular test file: {path}")
            files[str(path.relative_to(root))] = digest(path.read_bytes())
    report.update(files=files, rows={}, runner_checks={}, retries={}, problems=[], python_plan=[])
    if baseline:
        # Report edits even when the comparison passes: a weakened test passes too.
        old = baseline["files"]
        report["changed_tests"] = sorted(k for k in old.keys() | files.keys() if old.get(k) != files.get(k))
    shells = [name for name in files if name.endswith(".sh")]
    if not shells or len(files) == len(shells):
        raise ValueError("missing shell or Python suite")
    targets = integration_targets(root, files)
    recording = report.get("kind") == "baseline"
    if targets:
        check_runner(root, runner, targets, recording=recording)
    for name in [*shells, "", *targets]:
        trusted = name in targets
        if trusted and name not in report["python_plan"]:
            continue
        print("running", name or "test_*.py", flush=True)
        try:
            rows = attempt(runner if trusted else root, name, trusted=trusted,
                           exclude=targets if not name else (),
                           python_plan=report["python_plan"] if not name else None)
            if rows.keys() & (report["rows"].keys() | report["runner_checks"].keys()):
                raise ValueError("duplicate test ID across phases")
            report["runner_checks" if trusted else "rows"].update(rows)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            report["problems"].append(f"{name or 'Python'}: {exc}")
    # A self-check never exercises the candidate. Do not certify a different
    # implementation on its strength, even when unrelated sandbox cases pass.
    if report["runner_checks"] and not recording:
        for name in RUNNER_IMPLEMENTATION:
            if differs(root / name, runner / name):
                report["problems"].append("runner self-check cannot verify changed input: " + name)
    return report


def signature(row, root, temp):
    # Only rewrite path components inside this attempt's scratch directory.
    # Retain the fixture prefix, child paths, and the original diagnostics.
    detail = json.dumps([row.get("code"), row["events"]], ensure_ascii=False)
    # A matching basename alone is not evidence of tempfile use. Match
    # the exact path reported by the interpreter, deepest first.
    for generated in sorted(row.get("generated", ()), key=len, reverse=True):
        if (generated.startswith(str(temp) + "/")
                and re.fullmatch(r"tmp[a-z0-9_]{8}", Path(generated).name)):
            detail = re.sub(re.escape(generated) + r"(?![\w.-])",
                            lambda m: m[0][:-8] + "<id>", detail)
    detail = detail.replace(str(temp), "<temp>").replace(str(root), "<root>")
    # xcrun names a new cache file on each call that it cannot write.
    detail = re.sub(r"(couldn't create cache file '[^'\n]*/xcrun_db-)[A-Za-z0-9]{8}(?=')", r"\1<id>", detail)
    if "<temp>/" not in detail:
        return digest(detail.encode())
    path = root / row["source"]
    if path.parent != root / "tests" or path.resolve() != path or not path.is_file():
        raise ValueError("unexpected diagnostic source: " + str(path))
    source = path.read_text(errors="replace")

    def fixture(match):
        prefix, suffix = match.groups()
        template = prefix + "." + "X" * len(suffix)
        # The template may be written in the call or assigned to a variable first.
        names = re.findall(r"\b(\w+)=[^\s;]*" + re.escape(template), source)
        uses = [re.escape(template), *(r"\$\{?" + name + r"\b" for name in names)]
        if any(re.search(r"\bmktemp\b[^\n]*" + use, source) for use in uses):
            return "/" + prefix + ".<id>"
        return match[0]

    def normalize_path(match):
        return re.sub(r"/([\w.-]+)\.([A-Za-z0-9]{6,})(?=/|$)", fixture, match[0])

    detail = re.sub(r"<temp>/[\w./-]+", normalize_path, detail)
    return digest(detail.encode())


def attempt(root, name, *, trusted=False, exclude=(), python_plan=None):
    with scratch() as work:
        temp = Path(work).resolve()
        rows = collect(root, temp, name, trusted=trusted, exclude=exclude, python_plan=python_plan)
        for key, row in rows.items():
            source = key if key.endswith(".sh") else "tests/" + key.split(".")[0] + ".py"
            row["source"] = source
            row["phase"] = "trusted" if trusted else "sandbox"
            row["signature"] = signature(row, root, temp)
            row.pop("generated", None)
        return rows


FAILED = {"failure", "error", "unexpected"}
CODES = {"pass": 0, "repair": 1, "hold": 2}


def validate(report):
    rows = report["rows"]
    checks = report["runner_checks"]
    if rows.keys() & checks.keys():
        raise ValueError("duplicate test ID across phases")
    executed = {**rows, **checks}
    if sorted(report["python_plan"]) != sorted(k for k in executed if not k.endswith(".sh")):
        raise ValueError("Python discovery and executed cases differ across phases")
    if (report["problems"] or not rows or not any(k.endswith(".sh") for k in rows)
            or {r["source"] for r in executed.values()} != set(report["files"])):
        raise ValueError("incomplete suites or missing test file")
    for key, row in executed.items():
        if row["phase"] != ("trusted" if key in checks else "sandbox"):
            raise ValueError("incorrect execution phase: " + key)
        if key in checks and row["status"] != "pass":
            raise ValueError("runner self-check did not pass: " + key)
        if row["status"] not in FAILED.union({"pass", "skip", "expected"}):
            raise ValueError("invalid outcome: " + key)
        if not row["signature"] or row["seconds"] < 0 or not isinstance(row["events"], list):
            raise ValueError("missing evidence: " + key)
        if row["status"] in FAILED and not row["events"]:
            raise ValueError("missing diagnostic: " + key)
    if not any(r["status"] != "skip" and r["source"].endswith(".py") for r in rows.values()):
        raise ValueError("no executed Python cases")


def check_baseline(report, baseline):
    validate(baseline)
    if (baseline.get("kind") != "baseline" or not baseline.get("complete")
            or not baseline.get("revision") or not baseline.get("base")
            or any(baseline[k] != report[k] for k in ("environment", "base"))):
        raise ValueError("baseline or environment mismatch")


def compare(root, report, baseline, allowed):
    missing_checks = baseline["runner_checks"].keys() - set(report["python_plan"])
    if missing_checks:
        raise ValueError("missing runner self-checks: " + ", ".join(sorted(missing_checks)))
    old, new = baseline["rows"], report["rows"]
    changes = report["changes"] = {k: [] for k in ("known", "improved", "added", "flaky", "repair", "review")}
    changes["missing"] = sorted(old.keys() - new.keys())
    for key, row in new.items():
        prev = old.get(key)
        if prev is None:
            changes["added"].append(key)
        same_test = prev and baseline["files"][prev["source"]] == report["files"][row["source"]]
        same = prev and (row["status"], row["signature"]) == (prev["status"], prev["signature"])
        if prev and not same:
            before = {e[0] for e in prev["events"] if e[0] != key}
            if before - {e[0] for e in row["events"]}:
                changes["review"].append(key)
                continue
        if row["status"] == "pass":
            if prev and prev["status"] != "pass":
                changes["improved"].append(key)
        elif row["status"] not in FAILED:
            if not same:
                changes["review"].append(key)
        elif same and same_test:
            changes["known"].append(key)
        else:
            retries = report["retries"][key] = []
            for _ in range(2):
                retries.append(attempt(root, key)[key])
            if any((r["status"], r["signature"]) != (row["status"], row["signature"]) for r in retries):
                changes["flaky"].append(key)
            elif same_test and prev["status"] == "pass" and key in allowed:
                changes["repair"].append(key)
            else:
                changes["review"].append(key)
    if changes["missing"] or changes["flaky"] or changes["review"]:
        return "hold"
    return "repair" if changes["repair"] else "pass"


def run(args, report):
    root = args.root.resolve(strict=True)
    report.update(environment=environment(), revision=revision(root))
    baseline = None
    if args.baseline:
        baseline = json.loads(args.baseline.read_text())
        check_baseline(report, baseline)
        report["baseline_revision"] = baseline["revision"]
    with scratch() as d:
        rc, out = invoke(root, Path(d), ["ps", "-p", str(os.getpid()), "-o", "lstart="])
        if rc or not out.strip():
            raise ValueError("sandbox ps preflight failed: " + out)
    runner = args.runner_root.resolve(strict=True)
    measure(root, report, runner, baseline)
    validate(report)
    if args.record:
        decision = "pass"
    elif baseline:
        decision = compare(root, report, baseline, set(args.fix))
    else:
        report["problems"].append("measurement only: no baseline")
        decision = "hold"
    if revision(root) != report["revision"]:
        raise ValueError("input changed during verification")
    report["complete"] = True
    return decision


def main():
    os.umask(0o077)
    # sc run stops a timed-out driver with SIGTERM. Unwind so scratch folders are removed.
    signal.signal(signal.SIGTERM, lambda sig, frame: sys.exit(128 + sig))
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--runner-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--base")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--record", type=Path)
    mode.add_argument("--baseline", type=Path)
    parser.add_argument("--fix", action="append", default=[])
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if (args.record or args.baseline) and not re.fullmatch("[0-9a-f]{40}", args.base or ""):
        parser.error("specify --base with the full base commit ID")
    if args.record and args.report:
        parser.error("use --record or --report")
    start = time.monotonic()
    report = dict(kind="baseline" if args.record else "candidate", base=args.base,
                  complete=False, decision="hold", problems=[], rows={}, runner_checks={})
    try:
        report["decision"] = run(args, report)
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, ImportError) as exc:
        report["problems"].append(str(exc))
    report["duration_s"] = round(time.monotonic() - start, 3)
    report["counts"] = dict(collections.Counter(r["status"] for r in report["rows"].values()))
    report["runner_counts"] = dict(collections.Counter(r["status"] for r in report["runner_checks"].values()))
    destination = args.record or args.report
    if destination and (not args.record or report["complete"]):
        with destination.open("x") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    if not destination:
        print(json.dumps(report, ensure_ascii=False))
    if report["decision"] == "repair":
        for key in report["changes"]["repair"]:
            print(key, "passed at base, failed 3 times:", str(report["rows"][key]["events"])[-1500:])
    print(json.dumps({k: report[k] for k in ("decision", "counts", "runner_counts", "problems", "changes", "changed_tests") if k in report},
                     ensure_ascii=False))
    return CODES[report["decision"]]


if __name__ == "__main__":
    sys.exit(main())

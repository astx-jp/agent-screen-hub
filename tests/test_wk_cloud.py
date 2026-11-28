"""wk-cloud.py: 台帳・起動(screen経由)・追送・引き取りのテスト。claude/screen/wk は偽物に差し替える。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "wk-cloud.py"
SID = "session_01ABCdefGHIjklMNOpqrSTUv"

FAKE_CLAUDE = """#!/bin/bash
if [ "$1" = "--cloud" ]; then
  echo "Created cloud session: $2"
  echo "View: https://claude.ai/code/%(sid)s?from=cli&m=0"
  echo "Resume with: claude --teleport %(sid)s"
  echo "Branch feat/x is not on GitHub, so the cloud session starts from"
  echo "its own commit, which origin/main has (abcdef123456)."
  exit 0
fi
if [ "$1" = "-p" ]; then
  [ -n "$FAKE_SEND_FAIL" ] && { echo "boom" >&2; exit 1; }
  echo "{\\"ok\\":true,\\"session_id\\":\\"$4\\",\\"url\\":\\"https://claude.ai/code/$4?from=cli&m=0\\"}"
  exit 0
fi
exit 2
""" % {"sid": SID}

# -dmS は同期的に実行して出力をファイルへ、-X hardcopy はそのファイルを複写、-X quit は何もしない。
FAKE_SCREEN = """#!/bin/bash
OUT="$FAKE_SCREEN_OUT"
case " $* " in
  *" -dmS "*)
    shift 2   # -dmS <id>
    "$@" > "$OUT" 2>&1 ;;
  *" hardcopy "*)
    for last; do :; done
    cp "$OUT" "$last" 2>/dev/null ;;
esac
exit 0
"""

FAKE_WK = """#!/bin/bash
case "$1" in
  new) echo "OK $2 $5 pid=1234"; echo "$@" > "$FAKE_WK_LOG";;
  capture) [ -n "$FAKE_WK_NOBRANCH" ] && echo "⏺ Session resumed without branch: Failed to checkout branch 'claude/x'";;
esac
exit 0
"""


def write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


class CloudTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = self.root / "cloud"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        write_exec(self.bin / "claude", FAKE_CLAUDE)
        write_exec(self.bin / "screen", FAKE_SCREEN)
        write_exec(self.bin / "wk", FAKE_WK)
        self.env = {
            **os.environ,
            "WK_CLOUD_DIR": str(self.store),
            "WK_CLAUDE_BIN": str(self.bin / "claude"),
            "WK_SCREEN": str(self.bin / "screen"),
            "WK_BIN": str(self.bin / "wk"),
            "FAKE_SCREEN_OUT": str(self.root / "screen.out"),
            "FAKE_WK_LOG": str(self.root / "wk.log"),
            "WK_CLOUD_LAUNCH_TIMEOUT": "10",
            "WK_CLOUD_HOLD_SECONDS": "0",
            "WK_CLOUD_BRANCH_CHECK_SECONDS": "1",
            "TMPDIR": str(self.root),
        }
        self.repo = self.root / "repo"
        self.make_repo(self.repo)

    def make_repo(self, repo: Path):
        origin = self.root / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        g = ["git", "-C", str(repo)]
        subprocess.run([*g, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "init"], check=True)
        subprocess.run([*g, "remote", "add", "origin", "https://github.com/example/repo.git"], check=True)
        # fetch/worktree はローカルのbare originで動かす(URLは台帳の記録比較用に github.com のまま)
        subprocess.run([*g, "config", "url." + str(origin) + ".insteadOf", "https://github.com/example/repo.git"], check=True)
        subprocess.run([*g, "push", "-q", "origin", "main"], check=True)
        subprocess.run([*g, "fetch", "-q", "origin"], check=True)
        subprocess.run([*g, "remote", "set-head", "origin", "main"], check=True)

    def run_cloud(self, *args, env=None):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
            env={**self.env, **(env or {})}, cwd=str(self.repo),
        )

    def new(self, name="cctest-a"):
        return self.run_cloud("new", name, "--dir", str(self.repo), "合成タスク", "です")

    def test_ls_empty(self):
        r = self.run_cloud("ls")
        self.assertEqual(r.returncode, 0)
        self.assertIn("(no sc cloud sessions)", r.stdout)

    def test_new_records_session_and_prints_notes(self):
        r = self.new()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"OK cctest-a {SID} https://claude.ai/code/{SID}", r.stdout)
        self.assertIn("not on GitHub", r.stdout)
        rec = json.loads((self.store / "cctest-a.json").read_text())
        self.assertEqual(rec["session_id"], SID)
        self.assertEqual(rec["task"], "合成タスク です")
        self.assertEqual(rec["branch"], "main")
        self.assertEqual(rec["repo_dir"], str(self.repo.resolve()))

    def test_new_refuses_duplicate_name_and_bad_name(self):
        self.assertEqual(self.new().returncode, 0)
        r = self.new()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("同名の台帳", r.stderr)
        r = self.new("bad/name")
        self.assertNotEqual(r.returncode, 0)

    def test_new_fails_without_session_id(self):
        write_exec(self.bin / "claude", "#!/bin/bash\necho 'something else'\nexit 0\n")
        r = self.new()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("起動を確認できません", r.stderr)
        self.assertFalse((self.store / "cctest-a.json").exists())

    def test_ls_lists_and_json(self):
        self.new()
        out = self.run_cloud("ls").stdout
        self.assertIn("cctest-a", out)
        self.assertIn(SID, out)
        data = json.loads(self.run_cloud("ls", "--json").stdout)
        self.assertEqual(data[0]["session_id"], SID)

    def test_send_updates_record(self):
        self.new()
        r = self.run_cloud("send", "cctest-a", "追送です")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("OK cctest-a sent", r.stdout)
        rec = json.loads((self.store / "cctest-a.json").read_text())
        self.assertEqual(rec["sent"], 1)

    def test_send_failure_is_reported(self):
        self.new()
        r = self.run_cloud("send", "cctest-a", "x", env={"FAKE_SEND_FAIL": "1"})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("追送に失敗", r.stderr)
        self.assertEqual(json.loads((self.store / "cctest-a.json").read_text())["sent"], 0)

    def test_unknown_name(self):
        for cmd in (["send", "nope", "x"], ["pull", "nope"]):
            r = self.run_cloud(*cmd)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("台帳に無い名前", r.stderr)

    def test_pull_creates_worktree_and_calls_wk_new(self):
        self.new()
        r = self.run_cloud("pull", "cctest-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        wt = Path(f"{self.repo.resolve()}-cctest-a")
        self.assertTrue(wt.is_dir())
        log = (self.root / "wk.log").read_text()
        self.assertIn(f"new cctest-a --teleport {SID} {wt}", log)
        rec = json.loads((self.store / "cctest-a.json").read_text())
        self.assertEqual(rec["pulled_as"], ["cctest-a"])
        self.assertIn("反映されません", r.stdout)
        self.assertNotIn("WARN", r.stdout)

    def test_pull_warns_when_branch_missing(self):
        self.new()
        r = self.run_cloud("pull", "cctest-a", env={"FAKE_WK_NOBRANCH": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("WARN", r.stdout)
        self.assertIn("without branch", r.stdout)

    def test_pull_twice_requires_again(self):
        self.new()
        self.assertEqual(self.run_cloud("pull", "cctest-a").returncode, 0)
        r = self.run_cloud("pull", "cctest-a")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("引き取り済み", r.stderr)
        r = self.run_cloud("pull", "cctest-a", "--again", "--local-name", "cctest-a2")
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = json.loads((self.store / "cctest-a.json").read_text())
        self.assertEqual(rec["pulled_as"], ["cctest-a", "cctest-a2"])

    def test_pull_refuses_existing_target_and_origin_mismatch(self):
        self.new()
        target = self.root / "occupied"
        target.mkdir()
        r = self.run_cloud("pull", "cctest-a", "--dir", str(target))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("既に存在", r.stderr)
        subprocess.run(["git", "-C", str(self.repo), "config", "--unset", "url." + str(self.root / "origin.git") + ".insteadOf"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "remote", "set-url", "origin", "https://github.com/example/other.git"], check=True)
        r = self.run_cloud("pull", "cctest-a")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("origin が記録と違います", r.stderr)


if __name__ == "__main__":
    unittest.main()

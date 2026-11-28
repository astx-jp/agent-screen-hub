#!/usr/bin/env python3
"""sc cloud: クラウドセッション(claude --cloud)を名前で追い、必要ならローカルへ引き取る。

  wk-cloud.py ls [--json]
      読み取り専用。台帳(名前 → セッションID/URL/元リポジトリ)を一覧する。
  wk-cloud.py new <name> [--dir D] <task...>
      D(既定: cwd)の GitHub remote の現在ブランチからクラウドセッションを起動し、台帳に記録する。
  wk-cloud.py send <name> <message...>
      既存クラウドセッションへ追送する(claude -p ... --cloud <id>)。
  wk-cloud.py pull <name> [--local-name N] [--dir W] [--again]
      クラウドの会話とブランチを専用worktreeへ引き取り、wk セッション(--remote-control 付き)として起動する。

台帳: $WK_DATA_DIR/cloud/<name>.json (既定 ~/.local/share/wk-spawn/cloud/)。
claude --cloud の新規起動は対話専用(TTY必須、--print併用不可)なので、screen の PTY 上で起動して
画面から ID を読む。teleport は片方向で、引き取り後のローカル作業はクラウドに反映されない。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

DATA = Path(os.environ.get("WK_DATA_DIR", Path.home() / ".local/share/wk-spawn"))
STORE = Path(os.environ.get("WK_CLOUD_DIR", DATA / "cloud"))
CLAUDE = os.environ.get("WK_CLAUDE_BIN", "claude")
SCREEN = os.environ.get("WK_SCREEN", "screen")
WK_BIN = os.environ.get("WK_BIN", str(Path(__file__).resolve().parent / "wk"))
LAUNCH_TIMEOUT = int(os.environ.get("WK_CLOUD_LAUNCH_TIMEOUT", "90"))
SEND_TIMEOUT = int(os.environ.get("WK_CLOUD_SEND_TIMEOUT", "120"))
HOLD_SECONDS = int(os.environ.get("WK_CLOUD_HOLD_SECONDS", "120"))  # 終了後も画面を読めるよう残す秒数
BRANCH_CHECK_SECONDS = int(os.environ.get("WK_CLOUD_BRANCH_CHECK_SECONDS", "20"))

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SESSION_RE = re.compile(r"session_[0-9A-Za-z]+")
EXIT_MARK = "[wk-cloud-exit rc="
# 画面に出る注意書き(原文のまま利用者へ見せる)。
LAUNCH_NOTE_RE = re.compile(r"^(Branch .*|.*not on GitHub.*|.*uncommitted.*|.*starts from.*|.*origin/.*)$", re.I)


def die(msg: str, code: int = 1) -> "None":
    print(f"sc cloud: {msg}", file=sys.stderr)
    sys.exit(code)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def record_path(name: str) -> Path:
    if not NAME_RE.match(name):
        die(f"名前は英数字・ . _ - のみ(先頭は英数字): {name}")
    return STORE / f"{name}.json"


def load_record(name: str) -> dict:
    path = record_path(name)
    if not path.exists():
        die(f"台帳に無い名前: {name} (sc cloud ls で確認。起動は sc cloud new)")
    return json.loads(path.read_text(encoding="utf-8"))


def save_record(rec: dict) -> None:
    STORE.mkdir(parents=True, exist_ok=True)
    path = record_path(rec["name"])
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def session_url(session_id: str) -> str:
    return f"https://claude.ai/code/{session_id}"


def parse_launch_output(text: str) -> tuple[str | None, list[str]]:
    """claude --cloud の画面から (session_id, 注意書き行) を取り出す。"""
    session_id = None
    for line in text.splitlines():
        if "Created cloud session" in line or "Resume with:" in line or "View:" in line:
            m = SESSION_RE.search(line)
            if m:
                session_id = m.group(0)
                break
    notes = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith(EXIT_MARK):
            continue
        if "Created cloud session" in s or s.startswith(("View:", "Resume with:")):
            continue
        if LAUNCH_NOTE_RE.match(s):
            notes.append(s)
    return session_id, notes


def git(repo: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)


def repo_info(directory: str) -> dict:
    top = git(directory, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        die(f"git リポジトリではありません: {directory}")
    repo = top.stdout.strip()
    remote = git(repo, "config", "--get", "remote.origin.url")
    if remote.returncode != 0 or "github.com" not in remote.stdout:
        die("origin が GitHub ではありません。クラウドセッションは GitHub のリポジトリが前提です")
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    dirty = bool(git(repo, "status", "--porcelain").stdout.strip())
    return {"repo_dir": repo, "remote": remote.stdout.strip(), "branch": branch, "dirty": dirty}


def screen_capture(screen_id: str, out: Path) -> str:
    subprocess.run([SCREEN, "-S", screen_id, "-X", "hardcopy", "-h", str(out)], capture_output=True)
    return out.read_text(encoding="utf-8", errors="replace") if out.exists() else ""


def launch_cloud(directory: str, task: str, tag: str) -> str:
    """screen の PTY 上で claude --cloud を起動し、終了までの画面全文を返す。"""
    screen_id = f"wk-cloudnew-{tag}-{os.getpid()}"
    cap = Path(tempfile.gettempdir()) / f"{screen_id}.txt"
    script = f'cd "$1" && {shlex.quote(CLAUDE)} --cloud "$2"; echo "{EXIT_MARK}$?]"; sleep {HOLD_SECONDS}'
    started = subprocess.run(
        [SCREEN, "-dmS", screen_id, "bash", "-c", script, "_", directory, task],
        capture_output=True, text=True,
    )
    if started.returncode != 0:
        die(f"screen を起動できません: {started.stderr.strip()}")
    text = ""
    try:
        deadline = time.time() + LAUNCH_TIMEOUT
        while time.time() < deadline:
            time.sleep(1)
            text = screen_capture(screen_id, cap)
            if EXIT_MARK in text:
                break
        else:
            die(f"{LAUNCH_TIMEOUT}秒以内にクラウド起動が完了しませんでした。画面:\n{text.strip()}")
    finally:
        subprocess.run([SCREEN, "-S", screen_id, "-X", "quit"], capture_output=True)
        cap.unlink(missing_ok=True)
    return text


def cmd_ls(args: argparse.Namespace) -> None:
    records = []
    if STORE.is_dir():
        for p in sorted(STORE.glob("*.json")):
            try:
                records.append(json.loads(p.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                print(f"sc cloud: 台帳を読めません: {p}", file=sys.stderr)
    if args.json:
        print(json.dumps(records, ensure_ascii=False, indent=2))
        return
    if not records:
        print("(no sc cloud sessions)")
        return
    for r in records:
        pulled = ",".join(r.get("pulled_as", [])) or "-"
        print(f"{r['name']}  {r['session_id']}  {r['url']}  pulled={pulled}  created={r.get('created_at', '?')}")
        print(f"  repo={r.get('repo_dir', '?')} branch={r.get('branch', '?')} task={r.get('task', '')[:60]}")


def cmd_new(args: argparse.Namespace) -> None:
    if record_path(args.name).exists():
        die(f"同名の台帳があります: {args.name} (sc cloud ls)")
    task = " ".join(args.task).strip()
    if not task:
        die("タスク文が必要です: sc cloud new <name> [--dir D] <task...>")
    info = repo_info(os.path.abspath(args.dir))
    if info["dirty"]:
        print("注意: 未コミットの変更があります。クラウドセッションには入りません(コミット済みの内容だけ)", file=sys.stderr)
    text = launch_cloud(info["repo_dir"], task, args.name)
    session_id, notes = parse_launch_output(text)
    rc = re.search(re.escape(EXIT_MARK) + r"(\d+)\]", text)
    if not session_id or (rc and rc.group(1) != "0"):
        die("クラウドセッションの起動を確認できません。画面:\n" + text.strip())
    rec = {
        "name": args.name, "session_id": session_id, "url": session_url(session_id),
        "task": task, "created_at": now_iso(), "pulled_as": [], "sent": 0, **info,
    }
    rec.pop("dirty")
    save_record(rec)
    print(f"OK {args.name} {session_id} {rec['url']}")
    for n in notes:
        print(f"  note: {n}")
    print(f"  追送: sc cloud send {args.name} <message>  /  引き取り: sc cloud pull {args.name}")


def cmd_send(args: argparse.Namespace) -> None:
    rec = load_record(args.name)
    message = " ".join(args.message).strip()
    if not message:
        die("メッセージが必要です: sc cloud send <name> <message...>")
    try:
        proc = subprocess.run(
            [CLAUDE, "-p", message, "--cloud", rec["session_id"], "--output-format", "json"],
            capture_output=True, text=True, timeout=SEND_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        die(f"{SEND_TIMEOUT}秒以内に応答がありません。送信されたかは {rec['url']} で確認してください")
    try:
        result = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.stdout.strip() else {}
    except ValueError:
        result = {}
    if proc.returncode != 0 or not result.get("ok"):
        die(f"追送に失敗しました (rc={proc.returncode}): {(proc.stderr or proc.stdout).strip()[:500]}")
    rec["sent"] = rec.get("sent", 0) + 1
    rec["last_sent_at"] = now_iso()
    save_record(rec)
    print(f"OK {args.name} sent {result.get('url', rec['url'])}")


def default_branch(repo: str) -> str:
    ref = git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").stdout.strip()
    return ref if ref else "origin/main"


def cmd_pull(args: argparse.Namespace) -> None:
    rec = load_record(args.name)
    if rec.get("pulled_as") and not args.again:
        die(
            f"{args.name} は既に引き取り済みです ({', '.join(rec['pulled_as'])})。"
            "もう一度引き取ると会話が二つに分かれます。必要なら --again を付けてください"
        )
    repo = rec.get("repo_dir", "")
    if not repo or not Path(repo).is_dir():
        die(f"元リポジトリが見つかりません: {repo}")
    remote = git(repo, "config", "--get", "remote.origin.url").stdout.strip()
    if remote != rec.get("remote"):
        die(f"元リポジトリの origin が記録と違います (記録: {rec.get('remote')} / 現在: {remote})")
    local_name = args.local_name or args.name
    worktree = Path(args.dir) if args.dir else Path(f"{repo}-{local_name}")
    if worktree.exists():
        die(f"引き取り先が既に存在します: {worktree} (--dir で別の場所を指定)")
    fetch = git(repo, "fetch", "origin")
    if fetch.returncode != 0:
        die(f"git fetch origin に失敗: {fetch.stderr.strip()[:300]}")
    add = git(repo, "worktree", "add", "--detach", str(worktree), default_branch(repo))
    if add.returncode != 0:
        die(f"worktree を作れません: {add.stderr.strip()[:300]}")
    status = git(str(worktree), "status", "--porcelain").stdout.strip()
    if status:
        die(f"引き取り先に未コミット変更があります(teleport の要件): {worktree}")
    new = subprocess.run(
        [WK_BIN, "new", local_name, "--teleport", rec["session_id"], str(worktree)],
        capture_output=True, text=True,
    )
    sys.stdout.write(new.stdout)
    if new.returncode != 0:
        sys.stderr.write(new.stderr)
        die(f"sc new が失敗しました。worktree は残してあります: {worktree}", new.returncode or 1)
    m = re.search(r"^OK (\S+) ", new.stdout, re.M)
    started_name = m.group(1) if m else local_name
    rec.setdefault("pulled_as", []).append(started_name)
    rec["pulled_at"] = now_iso()
    rec["pulled_worktree"] = str(worktree)
    save_record(rec)
    warn = check_branch_checkout(started_name)
    print(f"引き取り: クラウド {rec['session_id']} → wk セッション {started_name} ({worktree})")
    print("  引き取り後のローカル作業はクラウド側に反映されません(別コピー)")
    if warn:
        print(f"  WARN: {warn}")
        print("  クラウド側でブランチが push されていないと、会話だけ引き取られ作業ブランチは入りません")


def check_branch_checkout(wk_name: str) -> str:
    """teleport 直後の画面に出るブランチ取得失敗の表示を読む。無ければ空文字。"""
    deadline = time.time() + BRANCH_CHECK_SECONDS
    while time.time() < deadline:
        cap = subprocess.run([WK_BIN, "capture", wk_name], capture_output=True, text=True)
        for line in cap.stdout.splitlines():
            if "Session resumed without branch" in line or "Failed to checkout branch" in line:
                return line.strip()
        time.sleep(2)
    return ""


def main() -> None:
    ap = argparse.ArgumentParser(prog="sc cloud", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ls")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_ls)
    p = sub.add_parser("new")
    p.add_argument("name")
    p.add_argument("--dir", default=os.getcwd())
    p.add_argument("task", nargs="*")
    p.set_defaults(fn=cmd_new)
    p = sub.add_parser("send")
    p.add_argument("name")
    p.add_argument("message", nargs="*")
    p.set_defaults(fn=cmd_send)
    p = sub.add_parser("pull")
    p.add_argument("name")
    p.add_argument("--local-name")
    p.add_argument("--dir")
    p.add_argument("--again", action="store_true")
    p.set_defaults(fn=cmd_pull)
    # オプションの後ろに続くタスク文・メッセージの語は argparse が位置引数として拾えないので、
    # 余った語を足す。"--" で始まる未知の語は誤字の可能性が高いので受け付けない。
    args, extra = ap.parse_known_args()
    if extra:
        field = {"new": "task", "send": "message"}.get(args.cmd)
        bad = [e for e in extra if e.startswith("--")]
        if field is None or bad:
            ap.error(f"未知の引数: {' '.join(bad or extra)} (本文が -- で始まる場合は先に -- を置く)")
        setattr(args, field, [*getattr(args, field), *extra])
    args.fn(args)


if __name__ == "__main__":
    main()

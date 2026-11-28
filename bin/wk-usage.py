#!/usr/bin/env python3
"""直近N分に活動した Claude Code セッションのコンテキスト使用量ランキングを表示する。

~/.claude/projects/*/*.jsonl と、sc new が SID 台帳に記録した config_dir 配下の
projects/*/*.jsonl を走査し、各セッションを時系列に追ってコンテキスト使用量を求める。
assistant usage (input+cache_creation+cache_read) を随時更新しつつ、
compact_boundary に出会ったら compactMetadata.postTokens で上書きする
（compact直後はまだ新しいassistant usageが記録されておらず、素朴に「末尾から遡って
最初のassistant usage」を拾うとcompact前の古い値を返してしまうため）。
`sc usage` から呼ばれる。
"""
import argparse
import glob
import json
import os
from pathlib import Path
import re
import time
from datetime import datetime, timezone

PROJ_ROOT = os.path.expanduser("~/.claude/projects")
SID_DIR = os.path.expanduser("~/.local/share/wk-spawn/sid")


def project_roots():
    """既定rootと、現在のSID台帳が記録した別アカウントrootを重複なしで返す。"""
    roots = [Path(PROJ_ROOT)]
    seen = {os.path.realpath(PROJ_ROOT)}
    for path in sorted(Path(SID_DIR).glob("*.sid")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            continue
        if len(lines) != 1:
            continue
        fields = lines[0].split("\t")
        # wk_sid_publish_atomic writes 4 or 5 columns; legacy 2-column records
        # have no account information. Never infer a root from the display name.
        if len(fields) not in (4, 5):
            continue
        config_dir = fields[2]
        if config_dir == "-" or "\x00" in config_dir or not os.path.isabs(config_dir):
            continue
        root = Path(config_dir) / "projects"
        canonical = os.path.realpath(root)
        if canonical not in seen:
            roots.append(root)
            seen.add(canonical)
    return roots


def _encode_prefix(path):
    """Claude Code の project-dir エンコード規則をディレクトリのプレフィックスに対して
    再現する。wk本体の wk_encode_project_key()(wk-common.sh)と対応させること。

    Claude Codeは絶対パスの英数字以外の文字を1文字ごとに'-'へ置換してproject-dir名を
    作る('/'だけでなく'.'や'_'も'-'になり、連続する特殊文字も畳み込まれず1文字ずつ
    '-'になる。2026-10-05、ホームディレクトリ名に'.'を含む環境で`claude -p`を実際に
    一時dirで実行し、生成されたprojects/配下のdir名を直接確認して特定した)。"""
    enc = re.sub(r"[^A-Za-z0-9]", "-", path.rstrip("/"))
    return enc + "-"


_HOME = os.path.expanduser("~")
_PROJECTS_BASE = os.environ.get("WK_PROJECTS_BASE", os.path.join(_HOME, "workspace", "GitHub"))
# 対応表の既定探索先(wk本体のWK_PROJECTS_BASEと同じ既定値)と $HOME 直下の2種類を
# プレフィックスとして剥がす。$HOME や既定探索先はユーザー固有だが動的に導出するため
# リポジトリには実パスをハードコードしない。
KNOWN_PREFIXES = (
    _encode_prefix(_PROJECTS_BASE),
    _encode_prefix(_HOME),
)


def strip_prefix(name):
    for p in KNOWN_PREFIXES:
        if name.startswith(p):
            return name[len(p):]
    return name.lstrip("-")


def label_for(dirname):
    if "--claude-worktrees-" in dirname:
        base, wt = dirname.split("--claude-worktrees-", 1)
        wt = re.sub(r"-[0-9a-f]{4,8}$", "", wt)
        return f"{strip_prefix(base)}（worktree: {wt}）"
    return strip_prefix(dirname)


def parse_ts(ts):
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def scan_file(path):
    """(usage, last_ts_epoch, title) を返す。usage/title は None もありうる。"""
    usage = None
    last_ts = None
    custom_title = None
    slug = None
    first_user = None
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return None, None, None
    for line in lines:
        try:
            o = json.loads(line)
        except ValueError:
            continue
        ts = parse_ts(o.get("timestamp"))
        if ts is not None:
            last_ts = ts
        if o.get("customTitle"):
            custom_title = o["customTitle"]
        if slug is None and o.get("slug"):
            slug = o["slug"]
        if first_user is None and o.get("type") == "user":
            m = o.get("message") or {}
            c = m.get("content")
            if isinstance(c, str):
                t = c
            elif isinstance(c, list):
                t = "".join(x.get("text", "") for x in c if isinstance(x, dict) and x.get("type") == "text")
            else:
                t = ""
            t = t.strip()
            if t and not t.startswith("<"):
                first_user = t[:24]
        if o.get("type") == "assistant":
            u = (o.get("message") or {}).get("usage")
            if u:
                usage = (
                    u.get("input_tokens", 0)
                    + u.get("cache_creation_input_tokens", 0)
                    + u.get("cache_read_input_tokens", 0)
                )
        elif o.get("type") == "system" and o.get("subtype") == "compact_boundary":
            post = (o.get("compactMetadata") or {}).get("postTokens")
            if post is not None:
                usage = post  # compact直後はこれが最新の確定値。以降の新しいassistant usageで上書きされる
    title = custom_title or slug or first_user
    return usage, last_ts, title


def fmt_k(n):
    return f"約{n / 1000:.0f}k" if n >= 1000 else str(n)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("-m", "--minutes", type=int, default=60, help="活動判定の窓(分)")
    ap.add_argument("-n", "--top", type=int, default=20, help="表示件数上限")
    args = ap.parse_args()

    cutoff = time.time() - args.minutes * 60
    rows = []  # (usage, dirname, ts, title, sid)
    for root in project_roots():
        for d in sorted(glob.glob(os.path.join(glob.escape(str(root)), "*"))):
            if not os.path.isdir(d):
                continue
            for f in glob.glob(os.path.join(glob.escape(d), "*.jsonl")):
                u, ts, title = scan_file(f)
                if ts is None or ts < cutoff or u is None:
                    continue
                sid = os.path.splitext(os.path.basename(f))[0][:8]
                rows.append((u, os.path.basename(d), ts, title, sid))
    # Different accounts can have the same project, usage and timestamp; an
    # absent title must not make tuple sorting compare None with a string.
    rows.sort(key=lambda row: (row[0], row[1], row[2], row[3] or "", row[4]), reverse=True)

    if not rows:
        print(f"直近{args.minutes}分に活動したセッションなし")
        return

    # 同一ディレクトリで複数セッションが同時に活動中なら区別できるようタイトルを付す
    dir_counts = {}
    for u, dirname, ts, title, sid in rows:
        dir_counts[dirname] = dir_counts.get(dirname, 0) + 1

    print("|順位|セッション|コンテキスト使用量|最終更新|")
    print("|--|--|--|--|")
    for i, (u, dirname, ts, title, sid) in enumerate(rows[: args.top], 1):
        label = label_for(dirname)
        if dir_counts[dirname] > 1:
            label += f"［{title or sid}］"
        hhmm = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().strftime("%H:%M")
        print(f"|{i}|{label}|{fmt_k(u)}|{hhmm}|")


if __name__ == "__main__":
    main()

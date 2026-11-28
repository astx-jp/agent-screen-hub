#!/usr/bin/env python3
"""sc orphans / state backup helper.

  wk-orphans.py list [--since SPEC] [--json] [--live NAME ...]
      Read-only. Lists sessions that were active since SPEC and whose last
      recorded phase is not "ended" (= closed by the user), i.e. candidates
      that an OS restart or crash took down. Never launches anything.
  wk-orphans.py backup-state STATE_JSON
      Copies STATE_JSON to state.prev.json beside it, unless it is a fresh
      "starting" record (a relaunch must not overwrite the pre-crash evidence).

SPEC: "HH:MM" (today, local time), "Nh"/"Nm"/"Nd" (relative), or ISO 8601.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

DATA = Path(os.environ.get("WK_DATA_DIR", Path.home() / ".local/share/wk-spawn"))
SID_DIR = Path(os.environ.get("WK_SID_DIR", DATA / "sid"))
STATE_DIR = Path(os.environ.get("WK_STATE_DIR", DATA / "status"))
PROJECTS_GLOB = os.environ.get(
    "WK_TRANSCRIPT_GLOB", str(Path.home() / ".claude/projects/*/{sid}.jsonl")
)
PREV_NAME = "state.prev.json"


def parse_since(spec: str, now: datetime) -> datetime:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", spec)
    if m:
        return now.replace(hour=int(m[1]), minute=int(m[2]), second=0, microsecond=0)
    m = re.fullmatch(r"(\d+)([mhd])", spec)
    if m:
        unit = {"m": "minutes", "h": "hours", "d": "days"}[m[2]]
        return now - timedelta(**{unit: int(m[1])})
    dt = datetime.fromisoformat(spec)
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt


def load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def read_state(name: str) -> tuple[str, str, str]:
    """-> (phase, event, observed_at). A fresh "starting" record from a
    relaunch is replaced by the backed-up pre-relaunch record when present."""
    base = STATE_DIR / name
    cur = load_json(base / "state.json")
    if cur.get("phase") == "starting":
        prev = load_json(base / PREV_NAME)
        if prev:
            cur = prev
    return (cur.get("phase") or "-", cur.get("event") or "-", cur.get("observed_at") or "")


def transcript_mtime(sid: str) -> datetime | None:
    paths = glob.glob(PROJECTS_GLOB.format(sid=sid))
    if not paths:
        return None
    return datetime.fromtimestamp(max(os.path.getmtime(p) for p in paths))


def parse_observed(text: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt


def cmd_list(args: argparse.Namespace) -> int:
    now = datetime.now()
    since = parse_since(args.since, now) if args.since else None
    live = set(args.live or [])
    rows = []
    for f in sorted(SID_DIR.glob("*.sid")):
        name = f.stem
        if name in live:
            continue
        try:
            cols = f.read_text().splitlines()[0].split("\t")
        except (OSError, IndexError):
            continue
        if len(cols) < 2 or not cols[1].startswith("/"):
            continue
        sid, d = cols[0], cols[1]
        phase, event, observed = read_state(name)
        times = [t for t in (transcript_mtime(sid), parse_observed(observed)) if t]
        last = max(times) if times else None
        if last is None or (since and last < since):
            continue
        if phase == "ended":
            continue
        rows.append(
            {
                "name": name,
                "sid": sid,
                "dir": d,
                "dir_exists": os.path.isdir(d),
                "phase": phase,
                "event": event,
                "last_activity": last.isoformat(timespec="seconds"),
            }
        )
    rows.sort(key=lambda r: r["last_activity"])
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    if not rows:
        print("(候補なし)")
        return 0
    print("NAME\tSID\tDIR\tDIR_EXISTS\tPHASE\tLAST_ACTIVITY")
    for r in rows:
        print(
            f"{r['name']}\t{r['sid']}\t{r['dir']}\t{'yes' if r['dir_exists'] else 'NO'}"
            f"\t{r['phase']}/{r['event']}\t{r['last_activity']}"
        )
    return 0


def cmd_backup(args: argparse.Namespace) -> int:
    src = Path(args.state)
    if src.is_symlink() or not src.is_file():
        return 0
    if load_json(src).get("phase") == "starting":
        return 0
    dst = src.with_name(PREV_NAME)
    if dst.is_symlink():
        print(f"wk-orphans: {dst} is a symlink; backup skipped", file=sys.stderr)
        return 1
    tmp = dst.with_name(PREV_NAME + ".tmp")
    try:
        shutil.copyfile(src, tmp)
        os.chmod(tmp, 0o600)
        os.replace(tmp, dst)
    except OSError as e:
        print(f"wk-orphans: backup failed: {e}", file=sys.stderr)
        return 1
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list")
    p.add_argument("--since")
    p.add_argument("--json", action="store_true")
    p.add_argument("--live", action="append")
    p.set_defaults(fn=cmd_list)
    b = sub.add_parser("backup-state")
    b.add_argument("state")
    b.set_defaults(fn=cmd_backup)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())

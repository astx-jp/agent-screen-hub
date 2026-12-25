#!/usr/bin/env python3
"""SessionEnd を出さずに終わった claude の Remote Control セッションを claude.ai 側でアーカイブする。

使い方: wk-rc-archive.py run [--apply | --check-remote] [--wait SEC] [--deadline SEC] [--json] [--verbose] [name ...]

- name 無し: status ディレクトリ全件が対象(掃除モード。直近 120 秒以内の更新・14 日超の古いものは触らない)。
- 無印は dry-run(ネットワークを使わず、何をするかを表示するだけ)。
- --check-remote は候補ごとに 1 件 GET(読み取りのみ)してアプリ側の状態に合わせて表示する。
- --apply は候補ごとに 1 件 GET し、status=="active" かつ connection_status=="disconnected" の
  時だけ POST する(許可方式。欠落・想定外の値は SKIP)。connected は絶対にアーカイブしない。
- OAuth トークンの refresh はしない(refresh token が回転して稼働中の claude を壊すため)。
  トークンは決して出力しない。HTTP リダイレクトは拒否する。

環境変数:
  WK_RC_ARCHIVE=1               自動アーカイブと手動の API 呼び出しを有効化(既定は無効)
  WK_RC_API_BASE                API の base URL(既定 https://api.anthropic.com)。既定以外は WK_RC_TOKEN 必須
  WK_RC_TOKEN                   トークンを直接指定(試験用。設定時は Keychain を見ない)
  WK_RC_ARCHIVE_MAX_AGE_DAYS    掃除時、state と jsonl の両方がこの日数より古いものは対象外(既定 14)
  WK_RC_PS                      ps の実体(試験用。既定 /bin/ps)
  WK_STATE_DIR / WK_SID_DIR / WK_DATA_DIR / WK_SCREEN / WK_CLAUDE_BIN
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

RECENT_SEC = 120
HTTP_TIMEOUT = 10
DEFAULT_BASE = "https://api.anthropic.com"

DATA = Path(os.environ.get("WK_DATA_DIR", Path.home() / ".local/share/wk-spawn"))
SID_DIR = Path(os.environ.get("WK_SID_DIR", DATA / "sid"))
STATE_DIR = Path(os.environ.get("WK_STATE_DIR", DATA / "status"))

DEADLINE_AT: float | None = None  # time.monotonic() 基準
_SECRETS: set[str] = set()


def short_id(cse: str) -> str:
    # cse id は先頭が時刻順に並ぶため、12 文字では近い時刻の別セッションが同じ表示になった。
    return cse[:20]


def scrub(text: str) -> str:
    for s in _SECRETS:
        if s:
            text = text.replace(s, "***")
    return text


def remaining() -> float | None:
    return None if DEADLINE_AT is None else DEADLINE_AT - time.monotonic()


MIN_PROBE_SEC = 0.5


def probe_timeout(maximum: float) -> float:
    """screen/ps/security 用の timeout。残り時間から求め(最大は maximum)、尽きていたら始めない。"""
    rem = remaining()
    if rem is None:
        return maximum
    if rem < MIN_PROBE_SEC:
        raise DeadlineExceeded()
    return min(maximum, rem)


# ---------------------------------------------------------------- local state

def read_state(path: Path) -> tuple[str, dict]:
    """-> ('missing'|'unreadable'|'ok', data)"""
    if not path.exists():
        return "missing", {}
    try:
        data = json.loads(path.read_bytes().decode("utf-8", errors="replace"))
    except (OSError, ValueError):
        return "unreadable", {}
    return ("ok", data) if isinstance(data, dict) else ("unreadable", {})


def state_ended(state: dict) -> bool:
    return state.get("phase") == "ended" or state.get("event") == "SessionEnd"


def read_ledger_config(name: str) -> str:
    """sid台帳(TSV: sid, dir, config, launch)の config 列。無ければ '-'。"""
    try:
        text = (SID_DIR / f"{name}.sid").read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return "-"
    lines = text.splitlines()
    cols = (lines[0] if lines else "").split("\t")
    cols += [""] * (3 - len(cols))
    return cols[2].strip() or "-"


def default_config_dir() -> Path:
    return Path(os.path.abspath(os.path.expanduser("~/.claude")))


def resolve_config_dir(config: str) -> tuple[Path, bool]:
    """-> (config_dir, is_default)"""
    default = default_config_dir()
    if config in ("", "-"):
        return default, True
    p = Path(os.path.abspath(os.path.expanduser(config)))
    return p, p == default


def find_jsonl(config_dir: Path, sid: str) -> Path | None:
    if not sid or "/" in sid:
        return None
    best = None
    for p in (config_dir / "projects").glob(f"*/{sid}.jsonl"):
        try:
            if best is None or p.stat().st_mtime > best.stat().st_mtime:
                best = p
        except OSError:
            continue
    return best


def bridge_ids(jsonl: Path) -> list[str]:
    """jsonl に出る異なる bridgeSessionId を出現順に全部返す(resume で 1 つの jsonl に複数載る)。"""
    found: list[str] = []
    try:
        with jsonl.open("rb") as fh:
            for raw in fh:
                if b'"bridge-session"' not in raw:
                    continue
                try:
                    rec = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("type") == "bridge-session":
                    cse = rec.get("bridgeSessionId")
                    if isinstance(cse, str) and cse and cse not in found:
                        found.append(cse)
    except OSError:
        return []
    return found


# ---------------------------------------------------------------- liveness

_SCREEN_LINE = re.compile(r"^\s*\d+\.\S+\s+\(.*\)\s*$", re.M)
_CACHE: dict = {}
CACHE_TTL = 5.0


def _cached(key: str, fn, fresh: bool):
    hit = _CACHE.get(key)
    if hit and not fresh and time.monotonic() - hit[0] < CACHE_TTL:
        return hit[1]
    val = fn()
    _CACHE[key] = (time.monotonic(), val)
    return val


_PROBE_ERR: dict = {}  # "screen -ls"/"ps" -> 直近の取得失敗の内容(取得できたら消す)


def _probe_exit(res, detail: str) -> str:
    first = next((ln.strip() for ln in detail.splitlines() if ln.strip()), "")
    return f"exit {res.returncode}" + (f" {scrub(first)[:80]}" if first else " 出力なし")


def _screen_out() -> str | None:
    screen = os.environ.get("WK_SCREEN") or "screen"
    # ps と同じく、一時的な失敗は 1 回だけ取り直す(タイムアウトは待ち時間が倍になるので取り直さない)。
    for _ in range(2):
        try:
            res = subprocess.run([screen, "-ls"], capture_output=True, text=True, errors="replace",
                                 stdin=subprocess.DEVNULL, timeout=probe_timeout(10))
        except subprocess.TimeoutExpired as e:
            _PROBE_ERR["screen -ls"] = f"timeout {e.timeout:.1f}s"
            return None
        except (OSError, subprocess.SubprocessError) as e:
            _PROBE_ERR["screen -ls"] = type(e).__name__
            continue
        # 終了コードは当てにならない(no sockets で 1 を返す版がある)。出力が「No Sockets found」か
        # 解釈できるセッション一覧の時だけ有効とみなし、権限エラー等は unknown にする。
        out = res.stdout
        if "No Sockets found" in out or _SCREEN_LINE.search(out):
            _PROBE_ERR.pop("screen -ls", None)
            return out
        _PROBE_ERR["screen -ls"] = _probe_exit(res, res.stderr + "\n" + out)
    return None


def _ps_out() -> str | None:
    ps = os.environ.get("WK_RC_PS") or "/bin/ps"
    # macOS の ps は走査中にプロセスが消えると非 0 で終わることがある(負荷が高い時に起きやすい)。
    # 途中までの出力では生きている claude を見落としうるので採用せず、1 回だけ取り直す。
    for _ in range(2):
        try:
            res = subprocess.run([ps, "-axo", "pid=,command="], capture_output=True, text=True,
                                 errors="replace", stdin=subprocess.DEVNULL, timeout=probe_timeout(10))
        except subprocess.TimeoutExpired as e:
            _PROBE_ERR["ps"] = f"timeout {e.timeout:.1f}s"
            return None
        except (OSError, subprocess.SubprocessError) as e:
            _PROBE_ERR["ps"] = type(e).__name__
            continue
        if res.returncode == 0 and res.stdout.strip():
            _PROBE_ERR.pop("ps", None)
            return res.stdout
        # stdout は他プロセスの引数を含むので理由に載せない
        _PROBE_ERR["ps"] = _probe_exit(res, res.stderr)
    return None


def screen_alive(name: str, fresh: bool = False) -> bool | None:
    """True/False。screen -ls が実行できなかった時は None(居ないとは言えない)。"""
    out = _cached("screen", _screen_out, fresh)
    if out is None:
        return None
    targets = {f"wk-{name}", f"rc-{name}"}
    for line in out.splitlines():
        fields = line.split()
        if not fields or "(Dead" in line:
            continue
        pid, _, logical = fields[0].partition(".")
        if pid.isdigit() and logical in targets:
            return True
    return False


def claude_alive(name: str, sid: str, fresh: bool = False) -> str | None:
    """-> 'name'(--name <name> で生存) / 'sid'(同じ sid を --resume/--session-id で使う claude が生存)
    / ''(居ない) / None(ps が失敗)。名前の基準は bin/wk-common.sh の wk_find_named_claude_pid。"""
    out = _cached("ps", _ps_out, fresh)
    if out is None:
        return None
    claude_bin = os.environ.get("WK_CLAUDE_BIN") or str(Path.home() / ".local/bin/claude")
    me = os.getpid()
    by_sid = ""
    for line in out.splitlines():
        f = line.split()
        if len(f) < 3 or not f[0].isdigit() or int(f[0]) == me:
            continue
        if f[1] != claude_bin and os.path.basename(f[1]) != "claude":
            continue
        for i in range(2, len(f)):
            nxt = f[i + 1] if i + 1 < len(f) else None
            if f[i] == "--name" and nxt == name:
                return "name"
            if sid and ((f[i] in ("--resume", "--session-id") and nxt == sid)
                        or f[i] in (f"--resume={sid}", f"--session-id={sid}")):
                by_sid = "sid"
    return by_sid


# ---------------------------------------------------------------- token / API

class TokenError(Exception):
    pass


class DeadlineExceeded(Exception):
    pass


MIN_REQUEST_SEC = 2.0


class ApiFailure(Exception):
    """同じ (config, token) への以降の呼び出しも失敗扱いにする API 障害。"""


class RateLimited(ApiFailure):
    """HTTP 429。ERROR ではなく SKIP として扱い、以降は叩かない。"""


def keychain_service(config_dir: Path, is_default: bool) -> str:
    base = "Claude Code-credentials"
    if is_default:
        return base
    digest = hashlib.sha256(str(config_dir).encode()).hexdigest()[:8]
    return f"{base}-{digest}"


def api_base() -> str:
    return os.environ.get("WK_RC_API_BASE", DEFAULT_BASE).rstrip("/")


def get_token(config_dir: Path, is_default: bool) -> str:
    env = os.environ.get("WK_RC_TOKEN")
    if env:
        _SECRETS.add(env)
        return env
    if api_base() != DEFAULT_BASE:
        # 既定以外の宛先へ Keychain の本物のトークンを送らない
        raise TokenError("WK_RC_API_BASE が既定以外のため WK_RC_TOKEN が必要(Keychain は読まない)")
    service = keychain_service(config_dir, is_default)
    try:
        res = subprocess.run(["security", "find-generic-password", "-s", service, "-w"],
                             capture_output=True, text=True, errors="replace",
                             stdin=subprocess.DEVNULL, timeout=probe_timeout(15))
    except (OSError, subprocess.SubprocessError):
        raise TokenError("keychain unavailable")
    if res.returncode != 0 or not res.stdout.strip():
        raise TokenError("no credentials in keychain")
    try:
        oauth = json.loads(res.stdout)["claudeAiOauth"]
        token = oauth["accessToken"]
    except (ValueError, KeyError, TypeError):
        raise TokenError("credentials unreadable")
    if isinstance(token, str) and token:
        _SECRETS.add(token)
    exp = oauth.get("expiresAt")
    if isinstance(exp, (int, float)) and exp / 1000.0 <= time.time():
        raise TokenError("token expired (refresh しない)")
    if not token:
        raise TokenError("no access token")
    return token


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None  # 認証ヘッダを別ホストへ送らない。3xx のまま HTTPError になる


_OPENER = urllib.request.build_opener(_NoRedirect)


class Api:
    def __init__(self, token: str):
        self.base = api_base()
        self.token = token
        self.failed: str | None = None
        self.rate_limited = False

    def _req(self, method: str, path: str, body: bytes | None = None) -> tuple[int, dict]:
        if self.failed:
            raise (RateLimited if self.rate_limited else ApiFailure)(self.failed)
        timeout = HTTP_TIMEOUT
        rem = remaining()
        if rem is not None:
            if rem < MIN_REQUEST_SEC:
                raise DeadlineExceeded()  # 時間が足りないなら始めない(POST も同じ)
            timeout = min(timeout, rem)
        req = urllib.request.Request(self.base + path, data=body, method=method, headers={
            "Authorization": f"Bearer {self.token}",
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "environments-2025-11-01",
            "Content-Type": "application/json",
            "User-Agent": "wk-rc-archive/1",
        })
        try:
            with _OPENER.open(req, timeout=timeout) as resp:
                raw = resp.read()
                code = resp.status
        except urllib.error.HTTPError as e:
            code, raw = e.code, b""
        except (OSError, urllib.error.URLError) as e:  # timeout / 接続失敗
            self.failed = scrub(f"{type(e).__name__}: {str(e)}")[:80]
            raise ApiFailure(self.failed)
        if code == 429:
            self.failed, self.rate_limited = "HTTP 429", True
            raise RateLimited(self.failed)
        if code in (401, 403) or code >= 500 or 300 <= code < 400:
            self.failed = f"HTTP {code}"
            raise ApiFailure(self.failed)
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        return code, data if isinstance(data, dict) else {}

    def get(self, cse: str) -> dict | None:
        """GET /v1/code/sessions/{cse}。404 は None。{"response_shape": {...}} の包みは剥がす。"""
        code, data = self._req("GET", f"/v1/code/sessions/{urllib.request.quote(cse, safe='')}")
        if code == 404:
            return None
        if code != 200:
            raise RuntimeError(f"get HTTP {code}")
        body = data.get("response_shape") if isinstance(data.get("response_shape"), dict) else data
        if body.get("id") != cse:
            raise RuntimeError("get: unexpected response (id mismatch)")
        return body

    def archive(self, cse: str) -> int:
        code, _ = self._req("POST", f"/v1/code/sessions/{urllib.request.quote(cse, safe='')}/archive", b"{}")
        return code


# ---------------------------------------------------------------- judgement

def max_age_days() -> float:
    try:
        return float(os.environ.get("WK_RC_ARCHIVE_MAX_AGE_DAYS", "14"))
    except ValueError:
        return 14.0


def mtime_of(p: Path | None) -> float | None:
    try:
        return p.stat().st_mtime if p is not None else None
    except OSError:
        return None


def recorded_archived(name: str) -> set:
    """処理済みの cse id(rc-archived に 1 行 1 件)。"""
    try:
        text = (STATE_DIR / name / "rc-archived").read_text(errors="replace")
    except OSError:
        return set()
    return {ln.strip() for ln in text.splitlines() if ln.strip()}


def write_archived_record(name: str, cse: str) -> None:
    if cse in recorded_archived(name):
        return
    try:
        with (STATE_DIR / name / "rc-archived").open("a") as fh:
            fh.write(cse + "\n")
    except OSError:
        pass


UNKNOWN = "liveness unknown"


def liveness_block(name: str, sid: str, fresh: bool) -> str:
    """生存しているか判定できない/生存している時は SKIP 理由、問題なければ ''。"""
    sc = screen_alive(name, fresh)
    if sc is True:
        return "screen が生存"
    cl = claude_alive(name, sid, fresh)
    if fresh and sc is False:
        # POST 直前の確認では、ps の間(取り直しを含む)に新しい screen が立った場合に備えて、
        # ps の後でもう一度 screen を見る。
        sc = screen_alive(name, True)
        if sc is True:
            return "screen が生存"
    if sc is None or cl is None:
        return f"{UNKNOWN}({'; '.join(f'{k}: {v}' for k, v in _PROBE_ERR.items())})"
    if cl == "name":
        return "orphan: sc orphans で確認(screen 無しで claude が生存)"
    if cl == "sid":
        return "同じ sid を使う claude が生存"
    return ""


def judge_local(name: str, wait: float, sweep: bool) -> tuple[str, str, list, dict]:
    """ネットワーク前の判定。-> (verdict, reason, cse 一覧, ctx)。verdict は 'SKIP' か 'CANDIDATE'。"""
    state_file = STATE_DIR / name / "state.json"
    ctx: dict = {"sid": "", "snap": (None, None), "state_file": state_file}
    st, state = read_state(state_file)
    if st == "missing":
        return "SKIP", "state 無し", [], ctx
    if st == "unreadable":
        return "SKIP", "state unreadable", [], ctx
    if state_ended(state):
        return "SKIP", "SessionEnd 記録あり", [], ctx
    sid = state.get("session_id")
    sid = sid if isinstance(sid, str) else ""
    ctx["sid"] = sid
    config_dir, _ = resolve_config_dir(read_ledger_config(name))
    jsonl = find_jsonl(config_dir, sid)
    cses = None  # jsonl の中身は、生存判定と日付判定を通った候補だけ読む
    if wait > 0:  # kill 経路: bridge が無いなら SessionEnd を待つ意味が無いので先に見る
        cses = bridge_ids(jsonl) if jsonl else []
        if not cses:
            return "SKIP", "bridge 記録なし", [], ctx
    # screen/claude が居なくて SessionEnd 未記録なら、最大 wait 秒だけ記録を待つ
    rem = remaining()
    deadline = time.monotonic() + (wait if rem is None else max(0.0, min(wait, rem - 1)))
    fresh = False
    while wait > 0 and time.monotonic() < deadline:
        if screen_alive(name, fresh) is not False or claude_alive(name, sid, fresh) != "":
            break
        fresh = True
        time.sleep(0.5)
        st, s2 = read_state(state_file)
        if st == "ok":
            state = s2
            if state_ended(state):
                return "SKIP", "SessionEnd 記録あり", [], ctx
    reason = liveness_block(name, sid, fresh)  # 生存判定は名前単位で先に行う
    if reason:
        return "SKIP", reason, [], ctx
    ctx["snap"] = (state.get("launch_id"), state.get("phase"))
    if sweep:
        mts = [m for m in (mtime_of(state_file), mtime_of(jsonl)) if m is not None]
        if mts and time.time() - max(mts) < RECENT_SEC:
            return "SKIP", f"直近 {RECENT_SEC} 秒以内に更新あり", [], ctx
        if mts and time.time() - max(mts) > max_age_days() * 86400:
            return "SKIP", f"old({max_age_days():g} 日超)", [], ctx
    if cses is None:
        cses = bridge_ids(jsonl) if jsonl else []
    if not cses:
        return "SKIP", "bridge 記録なし", [], ctx
    done = recorded_archived(name)
    cses = [c for c in cses if c not in done]
    if not cses:
        return "SKIP", "archived 記録あり", [], ctx
    return "CANDIDATE", "", cses, ctx


def recheck(name: str, ctx: dict) -> str:
    """POST 直前に、キャッシュを使わず生存と state を判定し直す。変化していたら理由を返す。"""
    reason = liveness_block(name, ctx["sid"], True)
    if reason:
        return reason if reason.startswith(UNKNOWN) else "直前に再起動を検出"
    st, s = read_state(ctx["state_file"])
    if st != "ok":
        return "直前に再起動を検出(state unreadable)"
    if state_ended(s):
        return "SessionEnd 記録あり"
    if (s.get("launch_id"), s.get("phase")) != ctx["snap"]:
        return "直前に再起動を検出"
    return ""


def quiet_minutes() -> float:
    try:
        return float(os.environ.get("WK_RC_ARCHIVE_QUIET_MIN", "5"))
    except ValueError:
        return 5.0


def parse_event_time(v) -> float | None:
    """last_event_at(ISO 8601 文字列、または epoch 秒/ミリ秒) -> epoch 秒。解釈できなければ None。"""
    from datetime import datetime, timezone
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v / 1000.0 if v > 1e11 else float(v)
    if isinstance(v, str) and v.strip():
        t = v.strip().replace("Z", "+00:00").replace("z", "+00:00")
        try:
            dt = datetime.fromisoformat(t)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return None


def remote_verdict(item: dict | None, sid_short: str) -> tuple[str, str] | None:
    """アプリ側の状態で止める理由があれば (act, reason)。POST してよければ None。
    許可方式: archived 以外で active かつ disconnected かつ last_event_at が静かな期間より前の時だけ。"""
    if item is None:
        return "SKIP", f"{sid_short} not found"
    status, conn = item.get("status"), item.get("connection_status")
    if status == "archived":
        return "ALREADY", f"{sid_short} 済み"
    if conn == "connected":
        return "SKIP", f"{sid_short} connected(別の Mac で稼働中かもしれない)"
    if not (status == "active" and conn == "disconnected"):
        return "SKIP", (f"{sid_short} 想定外の状態 status={str(status)[:20]!r} "
                        f"connection_status={str(conn)[:20]!r}")
    ev = parse_event_time(item.get("last_event_at"))
    if ev is None:
        return "SKIP", f"{sid_short} remote last_event_at 不明"
    if time.time() - ev < quiet_minutes() * 60:
        return "SKIP", f"{sid_short} remote recently active"
    return None


HANDLED: set = set()  # (config, cse): アーカイブ済み/予定済み。同じ cse が複数名に出た時の 2 件目以降は ALREADY


def process(name: str, apply: bool, wait: float, sweep: bool, apis: dict,
            check_remote: bool = False) -> list:
    try:
        verdict, reason, cses, ctx = judge_local(name, wait, sweep)
    except DeadlineExceeded:
        return [("SKIP", "deadline。掃除で再試行")]
    if verdict == "SKIP":
        return [("SKIP", reason)]
    outs = []
    for c in cses:
        try:
            outs.append(process_one(name, c, ctx, apply, apis, check_remote))
        except DeadlineExceeded:
            outs.append(("SKIP", f"{short_id(c)} deadline。掃除で再試行"))
    return outs


def process_one(name: str, cse: str, ctx: dict, apply: bool, apis: dict,
                check_remote: bool) -> tuple[str, str]:
    config_dir, is_default = resolve_config_dir(read_ledger_config(name))
    sid_short = short_id(cse)
    if not apply and not check_remote:
        return "WOULD-ARCHIVE", f"{sid_short} (dry-run。--check-remote でアプリ側と照合)"
    key = str(config_dir)
    if (key, cse) in HANDLED:
        if apply:
            write_archived_record(name, cse)
        return "ALREADY", f"{sid_short} 同じ id を別の名前で処理済み"
    if key not in apis:
        try:
            apis[key] = Api(get_token(config_dir, is_default))
        except TokenError as e:
            apis[key] = ("token", str(e))
    api = apis[key]
    if isinstance(api, tuple):
        return "ERROR", f"{sid_short} {api[0]}: {api[1]}"
    try:
        item = api.get(cse)  # 候補ごとに 1 件 GET。POST は直前の GET 群が許可条件を満たす時だけ
        v = remote_verdict(item, sid_short)
        if v:
            if v[0] == "ALREADY":
                if apply:
                    write_archived_record(name, cse)
                HANDLED.add((key, cse))
            return v
        if not apply:
            HANDLED.add((key, cse))
            return "WOULD-ARCHIVE", f"{sid_short} (アプリ側で確認済み。--apply で実行)"
        changed = recheck(name, ctx)  # GET の最中に再起動されていないか
        if changed:
            return "SKIP", f"{sid_short} {changed}"
        # API に条件付きアーカイブは無い。窓を狭めるため POST 直前にもう一度 1 件 GET して再確認する
        v = remote_verdict(api.get(cse), sid_short)
        if v:
            if v[0] == "ALREADY":
                write_archived_record(name, cse)
                HANDLED.add((key, cse))
            return v
        code = api.archive(cse)
    except DeadlineExceeded:
        return "SKIP", f"{sid_short} deadline。掃除で再試行"
    except RateLimited:
        return "SKIP", f"{sid_short} rate limited。掃除で再試行"
    except ApiFailure as e:
        return "ERROR", f"{sid_short} api: {scrub(str(e))[:80]}"
    except RuntimeError as e:
        return "ERROR", f"{sid_short} {scrub(str(e))[:80]}"
    if code == 409 or 200 <= code < 300:
        write_archived_record(name, cse)
        HANDLED.add((key, cse))
        return ("ALREADY", f"{sid_short} 済み(409)") if code == 409 else ("ARCHIVED", sid_short)
    return "ERROR", f"{sid_short} archive HTTP {code}"


def cmd_run(args: argparse.Namespace) -> int:
    global DEADLINE_AT
    if (args.apply or args.check_remote) and os.environ.get("WK_RC_ARCHIVE") != "1":
        print("[]" if args.json else "SKIP (all) API 呼び出しは無効です。有効にするには WK_RC_ARCHIVE=1 を設定してください")
        return 0
    if args.deadline is not None:
        DEADLINE_AT = time.monotonic() + args.deadline
    sweep = not args.names
    names = list(args.names)
    if sweep:
        try:
            names = sorted(p.name for p in STATE_DIR.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            names = []
    results = []
    apis: dict = {}
    for name in names:
        if not name or "/" in name or name.startswith("."):
            results.append(("SKIP", name, "不正な名前"))
            continue
        rem = remaining()
        if rem is not None and rem <= 0:
            results.append(("SKIP", name, "deadline。掃除で再試行"))
            continue
        try:
            outs = process(name, args.apply, args.wait, sweep, apis, args.check_remote)
        except Exception as e:  # 1 件の失敗で全体を止めない。例外文は伏せ字を先に掛けてから切り詰める
            outs = [("ERROR", scrub(f"{type(e).__name__}: {e}")[:80])]
        results.extend((act, name, reason) for act, reason in outs)
    shown = results if (not sweep or args.verbose) else [x for x in results if x[0] != "SKIP"]
    if args.json:
        print(json.dumps([{"action": a, "name": n, "reason": r} for a, n, r in shown], ensure_ascii=False))
    else:
        for a, n, r in shown:
            print(f"{a} {n} {r}")
        if sweep:
            cnt = {k: sum(1 for x in results if x[0] == k) for k in ("WOULD-ARCHIVE", "ARCHIVED", "ALREADY", "SKIP", "ERROR")}
            cand = len(results) - cnt["SKIP"]
            print(f"rc-archive: candidates={cand} archived={cnt['ARCHIVED']} already={cnt['ALREADY']} "
                  f"skipped={cnt['SKIP']} errors={cnt['ERROR']}" + (f" would-archive={cnt['WOULD-ARCHIVE']}" if not args.apply else ""))
    if sweep:  # 掃除では SKIP 行を隠すので、判定できずに見送った分は候補なしと区別できるように知らせる
        unknown = [r[r.index(UNKNOWN):] for _, _, r in results if UNKNOWN in r]
        if unknown:
            print(f"rc-archive: 生存を判定できず {len(unknown)} 件を見送り: {unknown[0]}", file=sys.stderr)
    return 1 if any(a == "ERROR" for a, _, _ in results) else 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="wk-rc-archive.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    mode = run.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--check-remote", action="store_true", help="dry-run でも 1 件 GET(読み取りのみ)で照合する")
    run.add_argument("--wait", type=float, default=0.0, metavar="SEC")
    run.add_argument("--deadline", type=float, default=None, metavar="SEC", help="全体の制限時間。超えたら残りは SKIP")
    run.add_argument("--json", action="store_true")
    run.add_argument("--verbose", action="store_true", help="掃除時も SKIP 行を出す")
    run.add_argument("names", nargs="*")
    run.set_defaults(fn=cmd_run)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())

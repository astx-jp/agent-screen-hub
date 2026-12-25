"""wk-rc-archive.py: SessionEnd 無しで終わった Remote Control セッションのアーカイブ試験。

API は 127.0.0.1 の偽サーバーだけ。WK_RC_TOKEN を必ず設定し、実 Keychain は読まない。
screen は偽スクリプト(WK_SCREEN)、claude は WK_CLAUDE_BIN 配下の偽プロセスで再現する。
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import importlib.util
import plistlib
from datetime import datetime, timezone
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "wk-rc-archive.py"
TOKEN = "SECRET-TOKEN-XYZ-12345"


class FakeApi:
    def __init__(self):
        self.pages = {}  # cursor("" = 先頭) -> (items, next_cursor)
        self.archive_codes = {}  # cse -> status
        self.requests = []  # (method, path, auth)
        self.wrap = True  # GET の応答を {"response_shape": ...} で包むか
        self.get_overrides = {}  # cse -> (code, body)
        self.redirect_to = None
        self.get_seq = {}  # cse -> [body, ...]: GET ごとに先頭から消費(最後の 1 件は繰り返す)
        self.on_get = None  # GET を受けた時に呼ぶ(GET の最中の状態変化を再現する)
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                outer.requests.append(("GET", self.path, self.headers.get("Authorization")))
                if outer.on_get:
                    outer.on_get()
                if outer.redirect_to:
                    self.send_response(302)
                    self.send_header("Location", outer.redirect_to)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                cse = self.path.rstrip("/").split("/")[-1]
                if cse in outer.get_overrides:
                    code, body = outer.get_overrides[cse]
                    self._send(code, body)
                    return
                if outer.get_seq.get(cse):
                    seq = outer.get_seq[cse]
                    body = seq.pop(0) if len(seq) > 1 else seq[0]
                    self._send(200, {"response_shape": body})
                    return
                found = None
                for items, _nxt in outer.pages.values():
                    for it in items:
                        if it.get("id") == cse:
                            found = it
                if found is None:
                    self._send(404, {})
                else:
                    self._send(200, {"response_shape": found} if outer.wrap else found)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(n)
                outer.requests.append(("POST", self.path, self.headers.get("Authorization")))
                cse = self.path.split("/")[-2]
                self._send(outer.archive_codes.get(cse, 200), {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def posts(self):
        return [r for r in self.requests if r[0] == "POST"]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def iso_ago(sec):
    return datetime.fromtimestamp(time.time() - sec, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def item(cse, status="active", conn="disconnected", ago=3600):
    return {"id": cse, "title": "t", "status": status, "connection_status": conn, "worker_status": "idle",
            "last_event_at": iso_ago(ago)}


class RcArchiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.state = self.root / "status"
        self.sid = self.root / "sid"
        self.proj = self.home / ".claude" / "projects" / "-work"
        for d in (self.home, self.state, self.sid, self.proj):
            d.mkdir(parents=True)
        self.screen_ls = self.root / "screen-ls.txt"
        self.screen_ls.write_text("No Sockets found.\n")
        self.screen = self.root / "screen"
        self.screen.write_text(f"#!/bin/sh\ncat '{self.screen_ls}'\n")
        self.screen.chmod(0o755)
        self.claude_bin = str(self.root / "bin" / "claude")
        self.procs = []
        self.addCleanup(self._kill_procs)
        self.api = FakeApi()
        self.addCleanup(self.api.close)

    def _kill_procs(self):
        for p in self.procs:
            p.kill()
            p.wait()

    def env(self):
        return dict(
            {k: v for k, v in os.environ.items() if k not in ("SC_CONF_FILE", "WK_CONF_DIR")},
            HOME=str(self.home),
            WK_STATE_DIR=str(self.state),
            WK_SID_DIR=str(self.sid),
            WK_SCREEN=str(self.screen),
            WK_CLAUDE_BIN=self.claude_bin,
            WK_RC_ARCHIVE="1",
            WK_RC_API_BASE=self.api.base,
            WK_RC_TOKEN=TOKEN,
        )

    def add(self, name, cse="cse_0123456789abcdefXYZ", phase="idle", event="Stop", age=600, bridge=True,
            extra=()):
        sid = f"sid-{name}"
        d = self.state / name
        d.mkdir()
        sf = d / "state.json"
        sf.write_text(json.dumps({"session_id": sid, "phase": phase, "event": event,
                                  "observed_at": "2026-01-01T00:00:00Z"}))
        (self.sid / f"{name}.sid").write_text(f"{sid}\t/work\t-\tl\n")
        jl = self.proj / f"{sid}.jsonl"
        lines = [json.dumps({"type": "user", "message": "hi"})]
        if bridge:
            for c in (*extra, cse, cse):  # 同じ id の重複記録も混ぜる
                lines.append(json.dumps({"type": "bridge-session", "sessionId": sid, "bridgeSessionId": c}))
        jl.write_text("\n".join(lines) + "\n")
        t = time.time() - age
        os.utime(sf, (t, t))
        os.utime(jl, (t, t))
        return sf

    def run_cli(self, *args, env_extra=None):
        env = self.env()
        env.update(env_extra or {})
        r = subprocess.run([sys.executable, str(SCRIPT), "run", *args], capture_output=True,
                           text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)
        self.assertNotIn(TOKEN, r.stdout + r.stderr)
        return r

    CSE = "cse_0123456789abcdefXYZ"

    def test_session_end_skip(self):
        self.add("a", phase="ended", event="SessionEnd")
        self.api.pages[""] = ([item(self.CSE)], None)
        r = self.run_cli("--apply", "a")
        self.assertIn("SKIP a SessionEnd", r.stdout)
        self.assertEqual(self.api.requests, [])

    def test_connected_not_posted(self):
        self.add("a")
        self.api.pages[""] = ([item(self.CSE, conn="connected")], None)
        r = self.run_cli("--apply", "a")
        self.assertIn("SKIP a", r.stdout)
        self.assertIn("connected", r.stdout)
        self.assertEqual(self.api.posts(), [])

    def test_disconnected_active_posts(self):
        self.add("a")
        self.api.pages[""] = ([item(self.CSE)], None)
        r = self.run_cli("--apply", "a")
        self.assertEqual(r.stdout.strip(), "ARCHIVED a cse_0123456789abcdef")
        self.assertEqual(len(self.api.posts()), 1)
        self.assertEqual(self.api.posts()[0][1], f"/v1/code/sessions/{self.CSE}/archive")
        self.assertEqual(self.api.posts()[0][2], f"Bearer {TOKEN}")
        self.assertNotIn(self.CSE, r.stdout)  # 先頭12文字だけ

    def test_409_is_already(self):
        self.add("a")
        self.api.pages[""] = ([item(self.CSE)], None)
        self.api.archive_codes[self.CSE] = 409
        r = self.run_cli("--apply", "a")
        self.assertTrue(r.stdout.startswith("ALREADY a "), r.stdout)

    def test_already_archived_in_list(self):
        self.add("a")
        self.api.pages[""] = ([item(self.CSE, status="archived")], None)
        r = self.run_cli("--apply", "a")
        self.assertTrue(r.stdout.startswith("ALREADY a "), r.stdout)
        self.assertEqual(self.api.posts(), [])

    def test_single_get_per_candidate(self):
        self.add("a")
        self.api.pages[""] = ([item("cse_other00000001")], "c1")
        self.api.pages["c1"] = ([item(self.CSE)], None)
        r = self.run_cli("--apply", "a")
        self.assertTrue(r.stdout.startswith("ARCHIVED a "), r.stdout)
        gets = [x[1] for x in self.api.requests if x[0] == "GET"]
        # 一覧は引かない。POST 直前の再確認で同じ 1 件をもう一度引く
        self.assertEqual(gets, [f"/v1/code/sessions/{self.CSE}"] * 2)

    def test_unwrapped_body_accepted(self):
        self.add("a")
        self.api.wrap = False
        self.api.pages[""] = ([item(self.CSE)], None)
        r = self.run_cli("--apply", "a")
        self.assertTrue(r.stdout.startswith("ARCHIVED a "), r.stdout)

    def test_not_in_list_skips(self):
        self.add("a")
        self.api.pages[""] = ([item("cse_other00000001")], None)
        r = self.run_cli("--apply", "a")
        self.assertIn("SKIP a", r.stdout)
        self.assertEqual(self.api.posts(), [])

    def test_screen_alive_skip(self):
        self.add("a")
        self.screen_ls.write_text("There is a screen on:\n\t4242.wk-a\t(Detached)\n1 Socket in x.\n")
        self.api.pages[""] = ([item(self.CSE)], None)
        r = self.run_cli("--apply", "a")
        self.assertIn("SKIP a screen", r.stdout)
        self.assertEqual(self.api.requests, [])

    def test_claude_alive_skip(self):
        self.add("a")
        os.makedirs(self.root / "bin", exist_ok=True)
        # argv[0] を claude の偽パスにした bash(python は framework 経由で再 exec され argv[0] が変わるため使わない)
        p = subprocess.Popen([self.claude_bin, "-c", "sleep 60; true", "--name", "a"],
                             executable="/bin/bash", stdin=subprocess.DEVNULL)
        self.procs.append(p)
        time.sleep(0.5)
        self.api.pages[""] = ([item(self.CSE)], None)
        r = self.run_cli("--apply", "a")
        self.assertIn("SKIP a orphan", r.stdout)
        self.assertIn("sc orphans", r.stdout)
        self.assertEqual(self.api.requests, [])

    def test_no_bridge_skip(self):
        self.add("a", bridge=False)
        r = self.run_cli("--apply", "a")
        self.assertIn("SKIP a bridge 記録なし", r.stdout)
        self.assertEqual(self.api.requests, [])

    def test_no_state_skip(self):
        r = self.run_cli("--apply", "ghost")
        self.assertIn("SKIP ghost state 無し", r.stdout)

    def test_dry_run_no_network(self):
        self.add("a")
        self.api.pages[""] = ([item(self.CSE)], None)
        r = self.run_cli("a")
        self.assertTrue(r.stdout.startswith("WOULD-ARCHIVE a "), r.stdout)
        self.assertEqual(self.api.requests, [])

    def test_wait_session_end_written(self):
        sf = self.add("a")
        self.api.pages[""] = ([item(self.CSE)], None)

        def later():
            time.sleep(1.5)
            sf.write_text(json.dumps({"session_id": "sid-a", "phase": "ended", "event": "SessionEnd"}))

        t = threading.Thread(target=later)
        t.start()
        r = self.run_cli("--apply", "--wait", "8", "a")
        t.join()
        self.assertIn("SKIP a SessionEnd", r.stdout)
        self.assertEqual(self.api.requests, [])

    def test_sweep_skips_recent(self):
        self.add("old", age=600)
        self.add("fresh", cse="cse_FRESH0000000000", age=5)
        self.api.pages[""] = ([item(self.CSE), item("cse_FRESH0000000000")], None)
        r = self.run_cli("--apply")
        self.assertIn("ARCHIVED old ", r.stdout)
        self.assertNotIn("SKIP", r.stdout)
        self.assertIn("rc-archive: candidates=1 archived=1 already=0 skipped=1 errors=0", r.stdout)
        self.assertEqual(len(self.api.posts()), 1)
        v = self.run_cli("--verbose")
        self.assertIn("SKIP fresh 直近", v.stdout)

    def test_broken_utf8_in_jsonl_and_state(self):
        sf = self.add("a")
        jl = self.proj / "sid-a.jsonl"
        good = jl.read_bytes()
        cut = "あ".encode()[:2]  # 途中で切れたマルチバイト文字
        jl.write_bytes(b'{"type":"user","message":"' + cut + b'"}\n'
                       + b'{"type":"bridge-session","x":"' + cut + b'\n' + good)
        sf.write_bytes(sf.read_bytes()[:-1] + b',"note":"' + cut + b'"}')
        self.api.pages[""] = ([item(self.CSE)], None)
        r = self.run_cli("--apply", "a")
        self.assertTrue(r.stdout.startswith("ARCHIVED a "), r.stdout)

    def test_named_ignores_recent_check(self):
        self.add("fresh", age=5)
        self.api.pages[""] = ([item(self.CSE)], None)
        r = self.run_cli("--apply", "fresh")
        self.assertTrue(r.stdout.startswith("ARCHIVED fresh "), r.stdout)

    def test_error_does_not_leak_token(self):
        self.add("a")
        self.api.pages[""] = ([item(self.CSE)], None)
        self.api.archive_codes[self.CSE] = 500
        r = self.run_cli("--apply", "a")
        self.assertTrue(r.stdout.startswith("ERROR a "), r.stdout)
        self.assertEqual(r.returncode, 1)

    def test_check_remote_no_post(self):
        self.add("act", cse="cse_ACT00000000000")
        self.add("arc", cse="cse_ARC00000000000")
        self.add("con", cse="cse_CON00000000000")
        self.add("gone", cse="cse_GONE0000000000")
        self.api.pages[""] = ([item("cse_ACT00000000000"), item("cse_ARC00000000000", status="archived")], "c1")
        self.api.pages["c1"] = ([item("cse_CON00000000000", conn="connected")], None)
        r = self.run_cli("--check-remote", "act", "arc", "con", "gone")
        out = r.stdout.splitlines()
        self.assertTrue(out[0].startswith("WOULD-ARCHIVE act "), out)
        self.assertTrue(out[1].startswith("ALREADY arc "), out)
        self.assertTrue(out[2].startswith("SKIP con ") and "connected" in out[2], out)
        self.assertTrue(out[3].startswith("SKIP gone ") and "not found" in out[3], out)
        self.assertEqual(self.api.posts(), [])
        self.assertEqual(len([x for x in self.api.requests if x[0] == "GET"]), 4)  # 候補ごとに 1 件

    def test_duplicate_cse_posts_once(self):
        self.add("agent-wk-8")
        self.add("agent-wk-8_replay")
        self.api.pages[""] = ([item(self.CSE)], None)
        r = self.run_cli("--apply", "agent-wk-8", "agent-wk-8_replay")
        lines = r.stdout.splitlines()
        self.assertTrue(lines[0].startswith("ARCHIVED agent-wk-8 "), lines)
        self.assertTrue(lines[1].startswith("ALREADY agent-wk-8_replay "), lines)
        self.assertEqual(len(self.api.posts()), 1)
        self.assertEqual(len([x for x in self.api.requests if x[0] == "GET"]), 2)  # 1 件目だけ GET 2 回(POST 直前の再確認)

    # ---- 許可方式(active かつ disconnected の時だけ POST)
    def test_missing_or_unexpected_values_not_posted(self):
        cases = {
            "nocon": {"id": "cse_NOCON0000000000", "status": "active"},
            "nostatus": {"id": "cse_NOSTAT000000000", "connection_status": "disconnected"},
            "weirdconn": item("cse_WEIRDC000000000", conn="reconnecting"),
            "weirdstatus": item("cse_WEIRDS000000000", status="paused"),
        }
        for name, it in cases.items():
            self.add(name, cse=it["id"])
        self.api.pages[""] = (list(cases.values()), None)
        r = self.run_cli("--apply", *cases)
        self.assertEqual(self.api.posts(), [])
        self.assertEqual(r.stdout.count("SKIP "), 4, r.stdout)

    def test_get_connected_right_before_post_blocks(self):
        self.add("a")
        self.api.pages[""] = ([item(self.CSE, conn="connected")], None)
        r = self.run_cli("--apply", "a")
        self.assertIn("connected", r.stdout)
        self.assertEqual(self.api.posts(), [])

    def test_404_is_not_found(self):
        self.add("a")
        r = self.run_cli("--apply", "a")
        self.assertIn("SKIP a", r.stdout)
        self.assertIn("not found", r.stdout)

    # ---- API 失敗は 1 回だけ叩く
    def test_api_failure_hit_once(self):
        for n, c in (("a", "cse_AAAA000000000000"), ("b", "cse_BBBB000000000000"), ("c", "cse_CCCC000000000000")):
            self.add(n, cse=c)
            self.api.get_overrides[c] = (503, {})
        r = self.run_cli("--apply", "a", "b", "c")
        self.assertEqual(r.stdout.count("ERROR "), 3, r.stdout)
        self.assertEqual(len([x for x in self.api.requests if x[0] == "GET"]), 1)
        self.assertEqual(self.api.posts(), [])
        self.assertEqual(r.returncode, 1)

    def test_token_failure_is_error_without_requests(self):
        self.add("a")
        r = self.run_cli("--apply", "a", env_extra={"WK_RC_TOKEN": ""})
        # 非既定 base で WK_RC_TOKEN 無し -> Keychain を読まず ERROR
        self.assertTrue(r.stdout.startswith("ERROR a "), r.stdout)
        self.assertIn("WK_RC_TOKEN", r.stdout)
        self.assertEqual(self.api.requests, [])

    def test_redirect_refused(self):
        self.add("a")
        other = FakeApi()
        self.addCleanup(other.close)
        self.api.redirect_to = other.base + "/v1/code/sessions/x"
        r = self.run_cli("--apply", "a")
        self.assertTrue(r.stdout.startswith("ERROR a "), r.stdout)
        self.assertEqual(other.requests, [])  # 認証ヘッダを別ホストへ送らない
        self.assertEqual(self.api.posts(), [])

    # ---- 処理済み記録
    def test_archived_record_skips_second_run(self):
        self.add("a")
        self.api.pages[""] = ([item(self.CSE)], None)
        r = self.run_cli("--apply", "a")
        self.assertTrue(r.stdout.startswith("ARCHIVED a "), r.stdout)
        self.assertEqual((self.state / "a" / "rc-archived").read_text().strip(), self.CSE)
        n = len(self.api.requests)
        r = self.run_cli("--apply", "a")
        self.assertIn("SKIP a archived 記録あり", r.stdout)
        self.assertEqual(len(self.api.requests), n)

    def test_already_writes_record(self):
        self.add("a")
        self.api.pages[""] = ([item(self.CSE, status="archived")], None)
        self.run_cli("--apply", "a")
        self.assertTrue((self.state / "a" / "rc-archived").exists())

    def test_sweep_skips_old(self):
        self.add("ancient", age=20 * 86400)
        self.add("recentish", cse="cse_RECENT000000000", age=3 * 86400)
        self.api.pages[""] = ([item(self.CSE), item("cse_RECENT000000000")], None)
        r = self.run_cli("--apply", "--verbose")
        self.assertIn("SKIP ancient old", r.stdout)
        self.assertIn("ARCHIVED recentish ", r.stdout)

    # ---- 生存判定
    def test_ps_failure_is_unknown(self):
        self.add("a")
        r = self.run_cli("--apply", "a", env_extra={"WK_RC_PS": "/usr/bin/false"})
        self.assertIn("SKIP a liveness unknown", r.stdout)
        self.assertEqual(self.api.requests, [])

    def test_transient_ps_failure_is_retried(self):
        # 1 回目だけ失敗する ps(負荷時に走査中のプロセスが消えた状況)。取り直して判定を続ける。
        self.add("a")
        flag = self.root / "ps-failed-once"
        ps = self.root / "ps"
        # 失敗した 1 回目の出力には claude が無く、取り直した出力には生きている claude がある。
        # 1 回目を採用してしまうと GET に進むので、API に何も送られないことで取り直しを確かめる。
        ps.write_text(f"#!/bin/sh\nif [ ! -e '{flag}' ]; then touch '{flag}'; echo partial; exit 1; fi\n"
                      f"echo '    4242 {self.claude_bin} --name a'\n")
        ps.chmod(0o755)
        r = self.run_cli("--apply", "a", env_extra={"WK_RC_PS": str(ps)})
        self.assertTrue(flag.exists())
        self.assertNotIn("liveness unknown", r.stdout)
        self.assertIn("SKIP a orphan", r.stdout)
        self.assertEqual(self.api.requests, [])

    def test_screen_started_during_final_ps_blocks_post(self):
        # POST 直前の確認で、ps を見ている間に新しい screen が立った場合(screen→ps の隙間)。
        self.add("a")
        count = self.root / "ps-count"
        ps = self.root / "ps"
        ps.write_text(f"#!/bin/sh\necho x >> '{count}'\n"
                      f"if [ \"$(wc -l < '{count}')\" -ge 2 ]; then\n"
                      f"  printf 'There is a screen on:\\n\\t4242.wk-a\\t(Detached)\\n' > '{self.screen_ls}'\n"
                      "fi\necho '    1 /sbin/launchd'\n")
        ps.chmod(0o755)
        self.api.get_seq[self.CSE] = [item(self.CSE), item(self.CSE)]
        r = self.run_cli("--apply", "a", env_extra={"WK_RC_PS": str(ps)})
        self.assertIn("直前に再起動を検出", r.stdout)
        self.assertEqual(self.api.posts(), [])

    def test_screen_failure_is_unknown(self):
        self.add("a")
        r = self.run_cli("--apply", "a", env_extra={"WK_SCREEN": str(self.root / "nonexistent")})
        self.assertIn("SKIP a liveness unknown", r.stdout)
        self.assertEqual(self.api.requests, [])

    def test_transient_screen_failure_is_retried(self):
        # 1 回目だけ失敗する screen -ls。取り直した一覧にある生存中の screen を見つける。
        self.add("a")
        flag = self.root / "screen-failed-once"
        self.screen.write_text(f"#!/bin/sh\nif [ ! -e '{flag}' ]; then touch '{flag}'; exit 1; fi\n"
                               "printf 'There is a screen on:\\n\\t4242.wk-a\\t(Detached)\\n'\n")
        r = self.run_cli("--apply", "a")
        self.assertTrue(flag.exists())
        self.assertIn("SKIP a screen が生存", r.stdout)
        self.assertEqual(self.api.requests, [])

    def test_unknown_reason_names_the_failed_probe(self):
        self.add("a")
        bad = self.root / "bad"
        bad.write_text("#!/bin/sh\necho 'boom detail' >&2\nexit 3\n")
        bad.chmod(0o755)
        for key, probe in (("WK_RC_PS", "ps"), ("WK_SCREEN", "screen -ls")):
            with self.subTest(probe=probe):
                r = self.run_cli("--apply", "a", env_extra={key: str(bad)})
                self.assertIn(f"SKIP a liveness unknown({probe}: exit 3", r.stdout)
                self.assertIn("boom detail", r.stdout)
        r = self.run_cli("--apply", "a", env_extra={"WK_SCREEN": str(self.root / "nonexistent")})
        self.assertIn("screen -ls: FileNotFoundError", r.stdout)
        self.assertEqual(self.api.requests, [])

    def test_unknown_right_before_post_is_not_reported_as_restart(self):
        # 最初の判定は通り、POST 直前の確認で ps が失敗し続ける場合。送らず、理由も再起動と書かない。
        self.add("a")
        flag = self.root / "ps-ok-once"
        ps = self.root / "ps"
        ps.write_text(f"#!/bin/sh\nif [ -e '{flag}' ]; then exit 1; fi\ntouch '{flag}'\necho '    1 /sbin/launchd'\n")
        ps.chmod(0o755)
        self.api.get_seq[self.CSE] = [item(self.CSE), item(self.CSE)]
        r = self.run_cli("--apply", "a", env_extra={"WK_RC_PS": str(ps)})
        self.assertIn("liveness unknown(ps: exit 1", r.stdout)
        self.assertNotIn("再起動", r.stdout)
        self.assertEqual(self.api.posts(), [])

    def test_sweep_reports_unknown_on_stderr(self):
        self.add("a")
        self.add("b", cse="cse_BBBB000000000000")
        for mode in ([], ["--json"]):
            with self.subTest(mode=mode):
                r = self.run_cli("--apply", *mode, env_extra={"WK_RC_PS": "/usr/bin/false"})
                self.assertEqual(r.returncode, 0)
                self.assertIn("生存を判定できず 2 件を見送り", r.stderr)
                self.assertIn("ps: exit 1", r.stderr)
        self.assertEqual(self.api.requests, [])
        r = self.run_cli()
        self.assertEqual(r.stderr, "")

    def test_dead_screen_not_alive(self):
        self.add("a")
        self.screen_ls.write_text("There is a screen on:\n\t4242.wk-a\t(Dead ???)\n")
        self.api.pages[""] = ([item(self.CSE)], None)
        r = self.run_cli("--apply", "a")
        self.assertTrue(r.stdout.startswith("ARCHIVED a "), r.stdout)

    def test_same_sid_other_name_alive(self):
        self.add("a")
        os.makedirs(self.root / "bin", exist_ok=True)
        p = subprocess.Popen([self.claude_bin, "-c", "sleep 60; true", "--name", "other", "--resume", "sid-a"],
                             executable="/bin/bash", stdin=subprocess.DEVNULL)
        self.procs.append(p)
        time.sleep(0.5)
        r = self.run_cli("--apply", "a")
        self.assertIn("SKIP a 同じ sid を使う claude が生存", r.stdout)
        self.assertEqual(self.api.requests, [])

    def test_state_unreadable(self):
        sf = self.add("a")
        sf.write_text("{not json")
        r = self.run_cli("--apply", "a")
        self.assertIn("SKIP a state unreadable", r.stdout)
        self.assertEqual(self.api.requests, [])

    def test_no_bridge_does_not_wait(self):
        self.add("a", bridge=False)
        t0 = time.time()
        r = self.run_cli("--apply", "--wait", "20", "a")
        self.assertIn("SKIP a bridge 記録なし", r.stdout)
        self.assertLess(time.time() - t0, 10)

    def test_deadline_skips_rest(self):
        self.add("a")
        self.add("b", cse="cse_BBBB000000000000")
        r = self.run_cli("--apply", "--deadline", "0", "a", "b")
        self.assertEqual(r.stdout.count("deadline"), 2, r.stdout)
        self.assertEqual(self.api.requests, [])

    # ---- オプション・bin/wk 経由
    def test_apply_and_check_remote_exclusive(self):
        r = self.run_cli("--apply", "--check-remote", "a")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.api.requests, [])

    def test_wk_rc_archive_without_args(self):
        wk = SCRIPT.parent / "wk"
        env = self.env()
        env["WK_SCRIPT_DIR_UNUSED"] = "1"
        r = subprocess.run(["/bin/bash", str(wk), "rc-archive"], capture_output=True, text=True,
                           env=env, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        self.assertIn("rc-archive: candidates=0", r.stdout)

    # ---- 再レビュー指摘
    def test_restart_during_get_blocks_post(self):
        sf = self.add("a")
        self.api.pages[""] = ([item(self.CSE)], None)

        def appear():  # GET の最中に screen が現れ SessionStart が書かれる
            self.screen_ls.write_text("There is a screen on:\n\t4242.wk-a\t(Detached)\n")
            sf.write_text(json.dumps({"session_id": "sid-a", "phase": "starting", "event": "SessionStart",
                                      "launch_id": "L2"}))

        self.api.on_get = appear
        r = self.run_cli("--apply", "a")
        self.assertIn("直前に再起動を検出", r.stdout)
        self.assertEqual(self.api.posts(), [])

    def test_state_change_during_get_blocks_post(self):
        sf = self.add("a")
        self.api.pages[""] = ([item(self.CSE)], None)
        self.api.on_get = lambda: sf.write_text(json.dumps(
            {"session_id": "sid-a", "phase": "busy", "event": "UserPromptSubmit"}))
        r = self.run_cli("--apply", "a")
        self.assertIn("直前に再起動を検出", r.stdout)
        self.assertEqual(self.api.posts(), [])

    def test_archive_named_does_not_sweep(self):
        self.add("other", cse="cse_OTHER000000000")
        self.api.pages[""] = ([item("cse_OTHER000000000")], None)
        wk = SCRIPT.parent / "wk"
        env = self.env()
        r = subprocess.run(["/bin/bash", str(wk), "archive", "--apply", "nosuch"], capture_output=True,
                           text=True, env=env, stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(self.api.requests, [], r.stdout + r.stderr)
        r = subprocess.run(["/bin/bash", str(wk), "archive", "--apply"], capture_output=True,
                           text=True, env=env, stdin=subprocess.DEVNULL, timeout=120)
        self.assertEqual(len(self.api.posts()), 1, r.stdout + r.stderr)

    def test_screen_permission_error_is_unknown(self):
        self.add("a")
        self.screen.write_text("#!/bin/sh\necho 'Cannot open your terminal /dev/pts/0' >&2\necho 'Permission denied'\nexit 1\n")
        r = self.run_cli("--apply", "a")
        self.assertIn("SKIP a liveness unknown", r.stdout)
        self.assertEqual(self.api.requests, [])

    def test_screen_no_sockets_nonzero_exit_ok(self):
        self.add("a")
        self.screen.write_text("#!/bin/sh\necho 'No Sockets found in /run/screen/S-x.'\nexit 1\n")
        self.api.pages[""] = ([item(self.CSE)], None)
        r = self.run_cli("--apply", "a")
        self.assertTrue(r.stdout.startswith("ARCHIVED a "), r.stdout)

    def test_multiple_bridge_ids_in_one_jsonl(self):
        self.add("a", cse="cse_SECOND000000000", extra=("cse_FIRST0000000000",))
        self.api.pages[""] = ([item("cse_FIRST0000000000"), item("cse_SECOND000000000")], None)
        r = self.run_cli("--apply", "a")
        self.assertEqual(r.stdout.count("ARCHIVED a "), 2, r.stdout)
        self.assertEqual(len(self.api.posts()), 2)
        rec = (self.state / "a" / "rc-archived").read_text().split()
        self.assertEqual(rec, ["cse_FIRST0000000000", "cse_SECOND000000000"])

    def test_resume_adds_second_id_after_first_processed(self):
        self.add("a", cse="cse_FIRST0000000000")
        self.api.pages[""] = ([item("cse_FIRST0000000000"), item("cse_SECOND000000000")], None)
        self.run_cli("--apply", "a")
        self.assertEqual(len(self.api.posts()), 1)
        n_get = len([x for x in self.api.requests if x[0] == "GET"])
        # resume で jsonl に 2 本目の bridge が増えた
        jl = self.proj / "sid-a.jsonl"
        with jl.open("a") as fh:
            fh.write(json.dumps({"type": "bridge-session", "sessionId": "sid-a",
                                 "bridgeSessionId": "cse_SECOND000000000"}) + "\n")
        r = self.run_cli("--apply", "a")
        self.assertTrue(r.stdout.startswith("ARCHIVED a "), r.stdout)
        self.assertEqual(len(self.api.posts()), 2)
        # 記録済みの 1 本目は API を引かない(GET は 2 本目の 1 回だけ増える)
        self.assertEqual(len([x for x in self.api.requests if x[0] == "GET"]), n_get + 2)

    def test_deadline_too_short_for_request(self):
        # ps が遅い環境でも揺れないよう、プロセスを介さず Api を直接呼んで確かめる
        spec = importlib.util.spec_from_file_location("rcmod2", SCRIPT)
        with mock.patch.dict(os.environ, {"HOME": str(self.home), "WK_RC_API_BASE": self.api.base}):
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mod.DEADLINE_AT = time.monotonic() + 1.5  # 2 秒未満 -> 始めない
            api = mod.Api(TOKEN)
            with self.assertRaises(mod.DeadlineExceeded):
                api.get(self.CSE)
            with self.assertRaises(mod.DeadlineExceeded):
                api.archive(self.CSE)
        self.assertEqual(self.api.requests, [])

    # ---- 3 回目レビュー指摘
    def test_remote_recently_active_not_posted(self):
        self.add("a")
        self.api.pages[""] = ([item(self.CSE, ago=60)], None)
        r = self.run_cli("--apply", "a")
        self.assertIn("remote recently active", r.stdout)
        self.assertEqual(self.api.posts(), [])

    def test_last_event_at_missing_or_garbage_not_posted(self):
        self.add("m", cse="cse_MISSING000000000")
        self.add("g", cse="cse_GARBAGE000000000")
        no = item("cse_MISSING000000000")
        del no["last_event_at"]
        bad = item("cse_GARBAGE000000000")
        bad["last_event_at"] = "yesterday-ish"
        self.api.pages[""] = ([no, bad], None)
        r = self.run_cli("--apply", "m", "g")
        self.assertEqual(r.stdout.count("last_event_at 不明"), 2, r.stdout)
        self.assertEqual(self.api.posts(), [])

    def test_quiet_min_env(self):
        self.add("a")
        self.api.pages[""] = ([item(self.CSE, ago=60)], None)
        r = self.run_cli("--apply", "a", env_extra={"WK_RC_ARCHIVE_QUIET_MIN": "0.5"})
        self.assertTrue(r.stdout.startswith("ARCHIVED a "), r.stdout)

    def test_reconnect_between_gets_blocks_post(self):
        self.add("a")
        self.api.get_seq[self.CSE] = [item(self.CSE), item(self.CSE, conn="connected")]
        r = self.run_cli("--apply", "a")
        self.assertIn("connected", r.stdout)
        self.assertEqual(len([x for x in self.api.requests if x[0] == "GET"]), 2)
        self.assertEqual(self.api.posts(), [])

    def test_recent_event_between_gets_blocks_post(self):
        self.add("a")
        self.api.get_seq[self.CSE] = [item(self.CSE), item(self.CSE, ago=5)]
        r = self.run_cli("--apply", "a")
        self.assertIn("remote recently active", r.stdout)
        self.assertEqual(self.api.posts(), [])

    def test_archived_between_gets_is_already(self):
        self.add("a")
        self.api.get_seq[self.CSE] = [item(self.CSE), item(self.CSE, status="archived")]
        r = self.run_cli("--apply", "a")
        self.assertTrue(r.stdout.startswith("ALREADY a "), r.stdout)
        self.assertEqual(self.api.posts(), [])

    def test_probe_not_started_when_deadline_spent(self):
        self.add("a")
        marker = self.root / "screen-called"
        self.screen.write_text(f"#!/bin/sh\ntouch '{marker}'\necho 'No Sockets found.'\n")
        r = self.run_cli("--apply", "--deadline", "0.3", "a")
        self.assertIn("SKIP a deadline", r.stdout)
        self.assertFalse(marker.exists())
        self.assertEqual(self.api.requests, [])

    def test_rate_limited_hit_once_and_skip(self):
        for n, c in (("a", "cse_AAAA000000000000"), ("b", "cse_BBBB000000000000")):
            self.add(n, cse=c)
            self.api.get_overrides[c] = (429, {})
        r = self.run_cli("--apply", "a", "b")
        self.assertEqual(r.stdout.count("rate limited"), 2, r.stdout)
        self.assertNotIn("ERROR", r.stdout)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(len([x for x in self.api.requests if x[0] == "GET"]), 1)

    def test_jsonl_not_read_before_liveness_and_date_checks(self):
        self.add("a", age=5)  # 直近更新(掃除時は SKIP)
        spec = importlib.util.spec_from_file_location("rcmod", SCRIPT)
        env = {k: v for k, v in self.env().items() if k.startswith(("HOME", "WK_"))}
        with mock.patch.dict(os.environ, env):
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)

            def boom(_):
                raise AssertionError("jsonl を読んだ")

            mod.bridge_ids = boom
            v = mod.judge_local("a", 0, True)
            self.assertEqual(v[0], "SKIP")
            self.assertIn("直近", v[1])
            self.screen_ls.write_text("There is a screen on:\n\t4242.wk-a\t(Detached)\n")
            mod._CACHE.clear()
            v = mod.judge_local("a", 0, False)
            self.assertIn("screen が生存", v[1])

    def test_codex_adapter_passes_rc_archive(self):
        codex = SCRIPT.parent / "wk-codex.py"
        for args in (["rc-archive"], ["rc-archive", "--apply", "someone"]):
            r = subprocess.run([sys.executable, str(codex), *args], capture_output=True, text=True,
                               env=self.env(), stdin=subprocess.DEVNULL, timeout=60)
            self.assertEqual(r.returncode, 75, r.stdout + r.stderr)

    def test_stale_sweep_opts_in_and_preserves_stale_exit_code(self):
        tmpl = SCRIPT.parent.parent / "launchagents" / "com.example.sc-stale-sweep.plist.template"
        data = plistlib.loads(tmpl.read_bytes())
        sc = self.root / "sc"
        sc.write_text('#!/bin/sh\necho "$*"\nif [ "$1" = stale ]; then exit 17; fi\n')
        sc.chmod(0o755)
        cmd = data["ProgramArguments"][2].replace("__LOCAL_BIN__", str(self.root))
        for value in (None, "", "0", "true", "1"):
            with self.subTest(value=value):
                env = self.env()
                env.pop("WK_RC_ARCHIVE")
                if value is not None:
                    env["WK_RC_ARCHIVE"] = value
                env.update(data["EnvironmentVariables"])
                r = subprocess.run(["/bin/bash", "-c", cmd], env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 17, r.stderr)
                expected = ["stale --probe --apply"]
                if value == "1":
                    expected.append("rc-archive --apply")
                self.assertEqual(r.stdout.splitlines(), expected)

    def test_manual_remote_modes_require_opt_in(self):
        self.add("a")
        self.api.pages[""] = ([item(self.CSE)], None)
        for value in (None, "", "0", "true"):
            env = self.env()
            env.pop("WK_RC_ARCHIVE")
            if value is not None:
                env["WK_RC_ARCHIVE"] = value
            for mode in ([], ["--check-remote"], ["--apply"]):
                with self.subTest(value=value, mode=mode):
                    r = subprocess.run([str(SCRIPT.parent / "sc"), "rc-archive", *mode, "a"],
                                       env=env, capture_output=True, text=True, timeout=60)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertEqual(self.api.requests, [])
                    self.assertIn("WK_RC_ARCHIVE=1" if mode else "WOULD-ARCHIVE a ", r.stdout)

    def test_archive_sweep_requires_opt_in(self):
        self.add("a")
        self.api.pages[""] = ([item(self.CSE)], None)
        env = self.env()
        env.pop("WK_RC_ARCHIVE")
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                if enabled:
                    env["WK_RC_ARCHIVE"] = "1"
                r = subprocess.run([str(SCRIPT.parent / "sc"), "archive", "--apply"],
                                   env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 0, r.stderr)
                if enabled:
                    self.assertEqual(len(self.api.posts()), 1)
                else:
                    self.assertEqual(self.api.requests, [])
                    self.assertNotIn("rc-archive", r.stdout)

    def test_json_output(self):
        self.add("a")
        self.api.pages[""] = ([item(self.CSE)], None)
        r = self.run_cli("--apply", "--json", "a")
        data = json.loads(r.stdout)
        self.assertEqual(data[0]["action"], "ARCHIVED")
        self.assertEqual(data[0]["name"], "a")


if __name__ == "__main__":
    unittest.main()

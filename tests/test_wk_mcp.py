"""bin/sc-mcp のテスト。

wk 本体の代わりに受け取った argv を JSON で出す偽スクリプトを使い、各ツールが組み立てる
コマンドと入力検査を確かめる。HTTP の認証テストは mcp パッケージがある時だけ動く
(`uv run --with mcp==2.3.0 --with uvicorn --with httpx python tests/test_wk_mcp.py`)。
"""

import importlib.machinery
import importlib.util
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
FAKE = """#!/usr/bin/env python3
import json, sys, os
argv = sys.argv[1:]
if os.path.basename(sys.argv[0]) == "wk" and argv[:2] == ["status", "--json"]:
    print(json.dumps({"schema_version": 1, "sessions": [
        {"name": "a", "state": "idle", "argv": argv, "tui": {"busy": {"marker": "x"}}}]}))
elif argv[:1] == ["capture"]:
    sys.stdout.buffer.write(b"screen\\xff text\\n")
elif argv[:1] == ["fail"]:
    print("boom", file=sys.stderr)
    sys.exit(3)
elif "--prompt-file" in argv:
    pf = argv[argv.index("--prompt-file") + 1]
    print(json.dumps({"tool": os.path.basename(sys.argv[0]), "argv": argv,
                      "prompt": open(pf, encoding="utf-8").read()}))
else:
    print(json.dumps({"tool": os.path.basename(sys.argv[0]), "argv": argv}))
"""


def import_server():
    loader = importlib.machinery.SourceFileLoader("sc_mcp", str(ROOT / "bin" / "sc-mcp"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def load_module(tmp: Path):
    for n in ("wk", "wk-req"):
        p = tmp / n
        p.write_text(FAKE)
        p.chmod(p.stat().st_mode | stat.S_IXUSR)
    with patch.dict(os.environ, {"WK_MCP_WK": str(tmp / "wk"),
                                 "WK_MCP_AUDIT_LOG": str(tmp / "audit.log")}):
        return import_server()


class WkMcpToolsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.m = load_module(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def out(self, res):
        self.assertEqual(res["exit_code"], 0, res)
        return json.loads(res["stdout"])

    def test_default_commands_use_sc(self):
        with patch.dict(os.environ, clear=True):
            server = import_server()
        self.assertEqual(Path(server.SC), ROOT / "bin" / "sc")
        self.assertEqual(Path(server.SC_REQ), ROOT / "bin" / "sc-req")

    def test_status_parses_json(self):
        res = self.m.wk_status(names=["a", "b"], match="x*", brief=False)
        self.assertEqual(res["sessions"][0]["argv"], ["status", "--json", "--match", "x*", "a", "b"])
        brief = self.m.wk_status()["sessions"][0]
        self.assertEqual((brief["name"], brief["state"], brief["busy"]), ("a", "idle", "x"))
        self.assertNotIn("argv", brief)

    def test_cmd_argv_and_wait_clamp(self):
        o = self.out(self.m.wk_cmd("s1", "/compact keep it", wait=9999, force=True))
        self.assertEqual(o["argv"], ["cmd", "s1", "/compact keep it", "--wait", "600", "--force"])

    def test_cmd_rejects_reserved_and_empty(self):
        for t in ("--force", "  ", ""):
            with self.assertRaises(self.m.ToolError):
                self.m.wk_cmd("s1", t)

    def test_name_validation(self):
        for bad in ("-x", "--hard", "a b", "a/b", "", "a;b", ".x", "../x"):
            with self.assertRaises(self.m.ToolError):
                self.m.wk_kill(bad)
        self.assertEqual(self.out(self.m.wk_kill("ok-1"))["argv"], ["kill", "ok-1"])
        self.assertEqual(self.out(self.m.wk_kill("_triage-1"))["argv"], ["kill", "_triage-1"])

    def test_new_agent_explicit_or_default(self):
        self.assertEqual(self.out(self.m.wk_new("job"))["argv"], ["job"])
        self.assertEqual(self.out(self.m.wk_new("job", agent="claude"))["argv"],
                         ["job", "--agent", "claude"])

    def test_audit_redacts_text_and_is_private(self):
        self.m.wk_cmd("s1", "secret-value-xyz")
        log = self.tmp / "audit.log"
        body = log.read_text()
        self.assertNotIn("secret-value-xyz", body)
        self.assertIn("<16 chars>", body)
        self.assertEqual(stat.S_IMODE(log.stat().st_mode) & 0o077, 0)

    def test_capture_tolerates_invalid_utf8(self):
        res = self.m.wk_capture("s1")
        self.assertIn("�", res["stdout"])

    def test_child_env_drops_token(self):
        with patch.dict(os.environ, {"WK_MCP_TOKEN": "x" * 40}):
            res = self.m.run(["/bin/sh", "-c", '[ -z "${WK_MCP_TOKEN+x}" ] && [ "$PAGER" = cat ]'],
                             10, "t", {})
        self.assertEqual(res["exit_code"], 0)

    def test_select(self):
        self.assertEqual(self.out(self.m.wk_select("s", 2))["argv"], ["select", "s", "2"])
        with self.assertRaises(self.m.ToolError):
            self.m.wk_select("s", 0)

    def test_new_passes_prompt_file_and_cleans_up(self):
        with patch.dict(os.environ, {"WK_TMP_DIR": str(self.tmp / "scratch")}):
            o = self.out(self.m.wk_new("job", directory=str(self.tmp), agent="codex", auto=True,
                                        prompt="こんにちは\n"))
        self.assertEqual(o["tool"], "wk-req")
        self.assertEqual(o["argv"][:4], ["job", "--agent", "codex", "--auto"])
        self.assertEqual(o["argv"][-1], str(self.tmp))
        self.assertEqual(o["prompt"], "こんにちは\n")
        pf = Path(o["argv"][o["argv"].index("--prompt-file") + 1])
        self.assertFalse(pf.exists())

    def test_new_stages_prompt_in_wk_scratch_when_audit_is_unavailable(self):
        blocked = self.tmp / "blocked-audit-parent"
        blocked.touch()
        scratch = self.tmp / "prompt scratch"
        with patch.object(self.m, "AUDIT_LOG", blocked / "audit.log"), \
                patch.dict(os.environ, {"WK_TMP_DIR": str(scratch)}):
            result = self.out(self.m.wk_new("job", prompt="hello\n"))
        self.assertEqual(result["prompt"], "hello\n")
        prompt_file = Path(result["argv"][result["argv"].index("--prompt-file") + 1])
        self.assertEqual(prompt_file.parent.parent, scratch)
        self.assertFalse(prompt_file.parent.exists())

    def test_new_rejects_bad_dir_and_agent(self):
        with self.assertRaises(self.m.ToolError):
            self.m.wk_new("job", directory="relative/path")
        with self.assertRaises(self.m.ToolError):
            self.m.wk_new("job", agent="bash")

    def test_audit_log_written(self):
        self.m.wk_ls()
        lines = (self.tmp / "audit.log").read_text().splitlines()
        self.assertTrue(any(json.loads(line)["tool"] == "wk_ls" for line in lines))


try:
    import mcp  # noqa: F401
    import httpx  # noqa: F401
    HAVE_MCP = True
except ImportError:
    HAVE_MCP = False


@unittest.skipUnless(HAVE_MCP, "mcp/httpx not installed")
class WkMcpHttpAuthTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.m = load_module(Path(self._tmp.name))
        self.token = "t" * 40

    def tearDown(self):
        self._tmp.cleanup()

    def test_rejects_missing_or_wrong_token(self):
        import asyncio

        app = self.m.build_http_app(self.token, 8765)

        async def go():
            tr = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=tr, base_url="http://127.0.0.1:8765") as c:
                r1 = await c.post("/mcp", json={})
                r2 = await c.post("/mcp", json={}, headers={"Authorization": "Bearer wrong"})
                return r1.status_code, r2.status_code

        self.assertEqual(asyncio.run(go()), (401, 401))

    def _post_initialize(self, host):
        import asyncio

        app = self.m.build_http_app(self.token, 8765)
        body = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                           "clientInfo": {"name": "t", "version": "0"}}}
        headers = {"Authorization": f"Bearer {self.token}", "Host": host,
                   "Accept": "application/json, text/event-stream"}

        async def go():
            # lifespan を回さないと session manager が動かないので Starlette 側の lifespan を使う
            from contextlib import AsyncExitStack
            inner = app.app
            async with AsyncExitStack() as st:
                await st.enter_async_context(inner.router.lifespan_context(inner))
                tr = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=tr, base_url="http://127.0.0.1:8765") as c:
                    r = await c.post("/mcp", json=body, headers=headers)
                    return r.status_code

        return asyncio.run(go())

    def test_valid_token_initializes(self):
        self.assertEqual(self._post_initialize("127.0.0.1:8765"), 200)

    def test_unknown_host_rejected(self):
        self.assertEqual(self._post_initialize("evil.example.com"), 421)

    def test_configured_proxy_host_initializes(self):
        with patch.dict(os.environ, {"WK_MCP_ALLOWED_HOSTS": "mcp.example.com"}):
            self.assertEqual(self._post_initialize("mcp.example.com"), 200)

    def test_guide_reaches_client(self):
        import asyncio

        srv = self.m.build_server()
        self.assertIn("自分で選ばない", srv.instructions)
        tools = {t.name: t for t in asyncio.run(srv.list_tools())}
        self.assertIn("wk_guide", tools)
        self.assertIn("ユーザーに聞き", tools["wk_select"].description)
        res = asyncio.run(srv.call_tool("wk_guide", {}))
        self.assertIn("wk_status", str(res))

    def test_tool_failures_are_mcp_errors(self):
        import asyncio
        from mcp.server.mcpserver.exceptions import ToolError

        srv = self.m.build_server()
        with self.assertRaises(ToolError):
            asyncio.run(srv.call_tool("wk_select", {"name": "s", "option": 0}))
        ok = asyncio.run(srv.call_tool("wk_select", {"name": "s", "option": 1}))
        self.assertTrue(ok)


if __name__ == "__main__":
    unittest.main()

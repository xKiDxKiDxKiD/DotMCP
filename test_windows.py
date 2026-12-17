"""Run with python -m unittest test_windows in dot_mcp. No external dispatch."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import server
from i18n import tr
from runtime_spec import ASTRA, normalize_env, validate_and_lint_agents


class WindowsTest(unittest.IsolatedAsyncioTestCase):
    async def test_environment(self):
        rpc = await server.dispatch_jsonrpc_message(None, {"client_id": "test"},
            {"id": 1, "method": "tools/list"}, orchestrator=True)
        spawn = next(t for t in rpc["result"]["tools"] if t["name"] == "spawn_subagents")
        props = spawn["inputSchema"]["properties"]["agents"]["items"]["properties"]
        self.assertIn("local_windows", props["environment"]["enum"])
        self.assertEqual(normalize_env("local"), "local_mac")
        self.assertEqual(normalize_env(""), "cloud_computer")
        self.assertNotEqual(normalize_env("darwin"), "local_windows")
        for alias in ["Win", "Windows 11", "本地 Windows", "local_win", "로컬 Windows"]:
            self.assertEqual(normalize_env(alias), "local_windows")
        _, _, err = validate_and_lint_agents([{"prompt": "test", "environment": "invalid"}],
                                             execution_mode="direct")
        self.assertTrue(err)

    async def test_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(server, "DB_PATH", Path(tmp)/"test.db"), \
                patch.object(server, "dispatch_native_run", new=AsyncMock()):
            server.init_db()
            win = dict(prompt="检查目录", environment="local_windows", workdir=r"C:\项目\demo",
                       read_only=True, model=ASTRA, effort="high")
            mac = dict(win, environment="local_mac", workdir="/tmp/demo")
            for mode, agents, actual, expected in [
                ("subagent", [win, mac], "Win11", "matched"),
                ("direct", [win], "local_mac", "mismatch"),
                ("direct", [win], "", "unknown"),
            ]:
                result = await server.spawn_native_run(None, dict(run_title="test", execution_mode=mode, agents=agents))
                self.assertFalse(result["warnings"])
                rid = result["run_id"]
                body = server.get_thread_full(rid)["messages"][0]["body"]
                self.assertIn(tr("승인된 로컬 Windows", "Authorized local Windows"), body)
                self.assertIn(win["workdir"], body)
                self.assertIn(tr("읽기 전용", "read-only"), body)
                self.assertIn(win["prompt"], body)
                if mode == "subagent":
                    self.assertIn(mac["workdir"], body)
                server.runtime.report("agent_complete", dict(agent_id=result["agent_ids"][0],
                    actual_model=ASTRA, actual_effort="high", actual_environment=actual,
                    status="completed", full_output="test"))
                ag = server.runtime.get(rid)["agents"][0]
                self.assertEqual(ag["spec_check"]["status"], expected)

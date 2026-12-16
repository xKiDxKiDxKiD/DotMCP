import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import linux_proof as proof
import server
from runtime_spec import normalize_env


class LinuxTest(unittest.IsolatedAsyncioTestCase):
    async def test_local_only(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(proof, "ROOT", Path(tmp)/"proof"), \
                patch.object(server, "DB_PATH", Path(tmp)/"stub"), \
                patch.object(server, "dispatch_native_run", side_effect=AssertionError), \
                patch.object(proof, "identity", return_value=dict(os="ubuntu", kernel="fixture", arch="x86_64")):
            receipt = await proof.dispatch("1a"*32)
            self.assertEqual(receipt, proof.inspect())
            self.assertEqual(receipt["subscriptions"], 0)
            with self.assertRaises(FileExistsError):
                await proof.dispatch("1a"*32)
            (proof.ROOT/"linux.json").write_bytes(b"bad")
            with self.assertRaises(ValueError):
                proof.inspect()

    def test_scope(self):
        self.assertEqual(normalize_env("local_ubuntu"), "local_linux")
        for label in ("WSL", "cloud_computer", "local_windows", "debian", ""):
            self.assertNotEqual(normalize_env(label), "local_linux")
        with patch("platform.system", return_value="Linux"), patch("platform.release", return_value="5-microsoft"):
            with self.assertRaises(ValueError):
                proof.identity()

    async def test_environment_report(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(server, "DB_PATH", Path(tmp)/"tmp.db"):
            server.init_db()
            for actual, expected in [("", "unknown"), ("cloud_computer", "mismatch"), ("local_linux", "matched")]:
                spec = dict(prompt="test", environment="local_linux", workdir="/tmp/example", read_only=True)
                run = await server.spawn_native_run(None, dict(run_title="test", execution_mode="direct",
                    agents=[spec]), local_receiver=server.runtime.local_received)
                server.runtime.report("agent_complete", dict(agent_id=run["agent_ids"][0],
                    actual_model="fixture", actual_effort="medium", actual_environment=actual,
                    status="completed", full_output="test"))
                agent = server.runtime.get(run["run_id"])["agents"][0]
                self.assertEqual(agent["spec_check"]["status"], expected)

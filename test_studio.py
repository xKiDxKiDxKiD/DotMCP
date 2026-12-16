"""Offline tests against the native DotMCP runtime."""
import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import server
import studio
from runtime_spec import ASTRA


class StudioTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(server, "DB_PATH", Path(tmp) / "studio.db"))
        self.enterContext(patch.object(server, "dispatch_native_run", new=AsyncMock()))
        self.events = []

        def receive(request):
            self.assertIn("webhook-signature", request.headers)
            self.events.append(json.loads(request.content))
            return httpx.Response(200)

        self.client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(receive)))
        server.init_db()
        spec = dict(model=ASTRA, effort="medium", prompt="review")
        run = await server.spawn_native_run(None, dict(run_title="review", agents=[spec], execution_mode="direct"))
        self.target = dict(run_id=run["run_id"], agent_id=run["agent_ids"][0])
        self.report = dict(agent_id=self.target["agent_id"], actual_model=ASTRA, actual_effort="medium")

    async def call(self, **args):
        result = await server.handle_role_tool(self.client, "internal_answer", self.target | args,
                                               orchestrator=True, local=False)
        return json.loads(result["content"][0]["text"])

    async def test_mailbox(self):
        server.runtime.report("agent_ask", dict(self.report, question="Which cut?"))
        seq = (await self.call(action="status"))["question_seq"]
        answer = dict(action="answer", question_seq=seq, message="Use the reviewed cut")
        self.assertIn("error", await self.call(**answer))
        sub = dict(delivery_mode="webhook", id="test", callback_url="https://example.invalid/events",
                   secret="whsec_" + base64.b64encode(bytes(32)).decode())
        with patch.object(server, "active_subscriptions", return_value=[sub, sub]):
            self.assertIn("error", await self.call(**answer))
        with patch.object(server, "active_subscriptions", return_value=[sub]):
            self.assertIn("error", await self.call(**(answer | dict(question_seq=seq+1))))
            sent = await self.call(**answer)
            cid = sent["controls"][0]["id"]
            self.assertFalse((await self.call(**answer))["acknowledged"])
            pending = server.runtime.pending(dict(run_id=self.target["run_id"]))
            self.assertEqual([c["id"] for c in pending["pending_control"]], [cid])
            server.runtime.report("agent_start", dict(self.report, ack_control_ids=[cid]))
            self.assertTrue((await self.call(action="status"))["acknowledged"])
            self.assertEqual((await self.call(**answer))["control_id"], cid)
            self.assertEqual(len(self.events), 1)
            self.assertEqual(self.events[0]["name"], "task.dispatched")
            self.assertEqual(self.events[0]["data"]["thread_id"], self.target["run_id"])
            self.assertTrue(sent["webhook_deliveries"][0]["ok"])
        denied = await server.handle_role_tool(self.client, "internal_answer", self.target | answer,
                                               orchestrator=False, local=False)
        self.assertTrue(denied["isError"])

    def file(self, action, worker=False, **kw):
        return studio.transfer(server.db_connect, self.target | dict(action=action) | kw, worker=worker)

    async def test_resume(self):
        server.runtime.report("agent_start", self.report)
        block = bytes(range(256)) * (studio.BLOCK // 256)
        def parts():
            for i in range(256):
                yield bytes([i]) + block[1:]
            yield b"end"
        expected = hashlib.sha256()
        for part in parts():
            expected.update(part)
        sha = expected.hexdigest()
        plan = dict(revision="cut-2", checks=["audio", "crop"], size=256*studio.BLOCK+3, sha256=sha)
        error = studio.RuntimeErrorDetail
        with self.assertRaises(error):
            self.file("plan", worker=True, **plan)
        self.file("plan", **plan)
        with self.assertRaises(error):
            self.file("plan", **plan)
        with self.assertRaises(error):
            self.file("status", agent_id="other")
        for i, part in enumerate(parts()):
            args = dict(index=i, data=base64.b64encode(part).decode(), part_sha256=studio.digest(part))
            if i == 1:
                self.assertEqual(self.file("status")["missing"][0], 1)
                with self.assertRaises(error):
                    self.file("verify")
                with self.assertRaises(error):
                    self.file("put", worker=True, **(args | dict(index=0)))
                with self.assertRaises(error):
                    self.file("put", worker=True, **(args | dict(part_sha256="0"*64)))
            self.file("put", worker=True, **args)
            if i == 0:
                self.assertTrue(self.file("put", worker=True, **args)["duplicate"])
        self.assertEqual(self.file("verify")["phase"], "review")
        result = hashlib.sha256()
        for i in range(257):
            result.update(base64.b64decode(self.file("get", index=i)["data"]))
        self.assertEqual(result.hexdigest(), sha)
        server.runtime.report("agent_complete", dict(self.report, status="completed", full_output="cut"))
        with self.assertRaises(error):
            self.file("approve", sha256=sha, evidence={"crop": "ok"})
        review = self.file("approve", sha256=sha, evidence={"crop": "frame 7", "audio": "device A"})
        self.assertEqual(review["phase"], "approved")

    async def test_controller(self):
        import io
        import sys
        import studio_control

        server.runtime.report("agent_ask", dict(self.report, question="Which cut?"))
        with patch.object(server, "validate_webhook_url", return_value=(True, "")):
            client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(
                200, json={"challenge": json.loads(req.content)["challenge"]})))
            async with client:
                res = await server.handle_events_subscribe(client, "desktop", 1, {
                    "name": "task.dispatched", "delivery": {"url": "https://example.invalid/events",
                    "secret": "whsec_" + base64.b64encode(bytes(32)).decode()}})
                self.assertIn("result", res)
        state, _ = studio_control.inspect(server.DB_PATH, self.target, "desktop")
        with self.assertRaises(studio.RuntimeErrorDetail):
            studio_control.inspect(server.DB_PATH, self.target, "other")
        args = ["studio_control", "--database", str(server.DB_PATH), "--client", "desktop",
                self.target["run_id"], self.target["agent_id"], "--answer", str(state["question_seq"])]
        events = []

        def offline(request):
            events.append(json.loads(request.content))
            return httpx.Response(503)

        transport = httpx.AsyncClient(transport=httpx.MockTransport(offline))
        with patch.object(sys, "argv", args), patch.object(sys, "stdin") as source, \
                patch.object(httpx, "AsyncClient", return_value=transport), patch("builtins.print"):
            source.buffer = io.BytesIO(b"Use the selected cut")
            await studio_control.main()
            await studio_control.main()
        self.assertEqual(len(events), 1)
        self.assertIn("Use the selected cut", events[0]["data"]["body"])
        self.assertFalse(studio_control.inspect(server.DB_PATH, self.target, "desktop")[0]["acknowledged"])

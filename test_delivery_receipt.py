"""Offline regression coverage for transport receipts and Dot acknowledgments."""
import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

import server
from runtime_spec import ASTRA


class DeliveryReceiptTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(server, "DB_PATH", Path(directory) / "test.db"))
        self.enterContext(patch.object(server, "_VERIFIED_CALLBACKS", {}))
        self.enterContext(patch.object(server, "validate_webhook_url", return_value=(True, "")))
        self.events = []
        self.webhook_status = 200
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.MockTransport(self.receive), trust_env=False)
        )
        server.init_db()
        subscription = await server.handle_events_subscribe(self.client, "offline-fixture", 1, {
            "name": "task.dispatched",
            "arguments": {"channel": "default"},
            "delivery": {
                "url": "https://example.invalid/events",
                "secret": "whsec_" + base64.b64encode(bytes(32)).decode(),
            },
        })
        self.assertIn("result", subscription)
        self.subscription_id = subscription["result"]["id"]

    def receive(self, request):
        event = json.loads(request.content)
        if "challenge" in event:
            return httpx.Response(200, json={"challenge": event["challenge"]})
        self.events.append(event)
        return httpx.Response(self.webhook_status)

    def receipt(self, status=200):
        return [{"subscription_id": self.subscription_id, "ok": status == 200, "status": f"HTTP {status}"}]

    def read_result(self, result):
        self.assertFalse(result["isError"], result)
        return json.loads(result["content"][0]["text"])

    async def worker(self, tool, **args):
        return self.read_result(await server.handle_role_tool(
            self.client, tool, args, orchestrator=False, local=False,
        ))

    async def spawn_batch(self):
        spec = {"model": ASTRA, "effort": "medium", "prompt": "Offline batch task"}
        return await server.spawn_native_run(self.client, {"run_title": "Offline batch", "agents": [spec, spec]})

    async def test_plain_and_batch_queues_filter_by_channel(self):
        user_body = "Message from chat"
        user_id, user_message_id, _, _, cursor = server.create_or_append_gemini_message(
            body=user_body, sender="user",
        )
        self.assertEqual(await server.deliver_saved_event(self.client, cursor), self.receipt())

        gemini = self.read_result(await server.handle_tool_call(
            self.client, "send_to_dot", {"body": "Message from orchestrator"},
        ))
        self.assertEqual(gemini["webhook_deliveries"], self.receipt())
        filtered = self.read_result(await server.handle_tool_call(
            self.client, "send_to_dot", {"body": "Message from another channel", "channel": "review"},
        ))
        self.assertEqual(filtered["webhook_deliveries"], [])
        batch = await self.spawn_batch()
        batch_id = batch["run_id"]
        self.assertEqual(batch["runs"][0]["webhook_deliveries"], self.receipt())
        self.assertEqual(batch["runs"][0]["dispatch_state"], "delivered")
        self.assertFalse(batch["all_finished"])
        self.assertEqual({agent["status"] for agent in batch["runs"][0]["agents"]}, {"queued"})
        self.assertEqual(
            [(event["data"]["thread_id"], event["data"]["sender"]) for event in self.events],
            [(user_id, "user"), (gemini["thread_id"], "gemini"), (batch_id, "gemini")],
        )

        ordinary = await self.worker("get_pending_tasks", channel="default")
        self.assertEqual(ordinary["pending_count"], 2)
        plain = {task["thread_id"]: task for task in ordinary["tasks"]}
        self.assertEqual(set(plain), {user_id, gemini["thread_id"]})
        self.assertEqual(plain[user_id]["body"], user_body)
        self.assertEqual(plain[user_id]["latest_message_id"], user_message_id)
        self.assertEqual(plain[gemini["thread_id"]]["latest_message_id"], gemini["message_id"])
        self.assertEqual((await self.worker("get_pending_tasks"))["pending_count"], 3)
        review = await self.worker("get_pending_tasks", channel="review")
        self.assertEqual(review["pending_count"], 1)
        self.assertEqual([task["thread_id"] for task in review["tasks"]], [filtered["thread_id"]])
        pending_runs = await self.worker("get_pending_runs", channel="default")
        self.assertEqual([run["run_id"] for run in pending_runs["runs"]], [batch_id])
        self.assertEqual((await self.worker("get_pending_runs", channel="review"))["runs"], [])

        received = await self.worker("get_dot_reply", thread_id=user_id, latest_only=True)
        self.assertEqual(received["status"], "waiting")
        self.assertIsNone(received["latest_reply"])
        update = await self.worker("dot_status_update", thread_id=user_id, note="Reading the task")
        self.assertTrue(update["ok"])
        self.assertEqual((await self.worker("get_pending_tasks", channel="default"))["pending_count"], 2)
        progress = await self.worker("get_dot_reply", thread_id=user_id, latest_only=True)
        self.assertEqual(progress["progress_note"], "Reading the task")
        self.assertIsNone(progress["latest_reply"])
        reply = await self.worker("dot_reply", thread_id=user_id, body="Completed")
        remaining = await self.worker("get_pending_tasks", channel="default")
        self.assertEqual(remaining["pending_count"], 1)
        self.assertEqual([task["thread_id"] for task in remaining["tasks"]], [gemini["thread_id"]])
        completed = await self.worker("get_dot_reply", thread_id=user_id, latest_only=True)
        self.assertEqual(completed["status"], "replied")
        self.assertEqual(completed["latest_reply"]["id"], reply["message_id"])
        self.assertEqual(completed["latest_reply"]["sender"], "dot")
        self.assertEqual(completed["latest_reply"]["body"], "Completed")

    async def answer_question(self, http_status):
        batch = await self.spawn_batch()
        target = {"run_id": batch["run_id"], "agent_id": batch["agent_ids"][0]}
        config = {"agent_id": target["agent_id"], "actual_model": ASTRA, "actual_effort": "medium"}
        await self.worker("agent_ask", **config, question="Which fixture should I use?")
        status = await server.steer_native_run(self.client, {**target, "action": "status"}, internal=True)
        answer = {**target, "action": "answer", "question_seq": status["question_seq"], "message": "Use this fixture."}
        self.webhook_status = http_status
        self.events.clear()
        with patch.object(server.asyncio, "sleep", new_callable=AsyncMock) as retry_delay:
            sent = await server.steer_native_run(
                self.client, answer, sender="user", internal=True, expected_subscription=self.subscription_id,
            )
            duplicate = await server.steer_native_run(
                self.client, answer, sender="user", internal=True, expected_subscription=self.subscription_id,
            )
        retry_delay.assert_not_awaited()
        control_id = sent["control_id"]
        self.assertEqual(sent["webhook_deliveries"], self.receipt(http_status))
        self.assertFalse(sent["acknowledged"])
        self.assertEqual(duplicate["control_id"], control_id)
        self.assertFalse(duplicate["acknowledged"])
        self.assertEqual(len(self.events), 1)
        event = self.events[0]
        self.assertEqual(event["name"], "task.dispatched")
        self.assertEqual(event["data"]["thread_id"], target["run_id"])
        self.assertEqual(event["data"]["sender"], "user")
        self.assertIn(control_id, event["data"]["body"])
        pending = await self.worker("get_pending_runs", run_id=target["run_id"])
        self.assertEqual([control["id"] for control in pending["pending_control"]], [control_id])
        return target, config, control_id

    async def test_control_http_200_requires_explicit_dot_ack(self):
        target, config, control_id = await self.answer_question(200)
        await self.worker("agent_start", **config, ack_control_ids=[control_id])
        status = await server.steer_native_run(self.client, {**target, "action": "status"}, internal=True)
        self.assertEqual(status["control_id"], control_id)
        self.assertTrue(status["acknowledged"])
        pending = await self.worker("get_pending_runs", run_id=target["run_id"])
        self.assertEqual(pending["pending_control"], [])

    async def test_control_http_503_is_one_shot_and_remains_pending(self):
        await self.answer_question(503)

    async def test_old_task_remains_findable_without_exposing_unrelated_bodies(self):
        first, *_ = server.create_or_append_gemini_message(body="old", channel="approved")
        for i in range(32):
            server.create_or_append_gemini_message(body=f"unrelated {i}", channel="other")
        by_channel = await self.worker("get_pending_tasks", channel="approved")
        self.assertEqual([x["thread_id"] for x in by_channel["tasks"]], [first])
        by_id = await self.worker("get_pending_tasks", thread_id=first)
        self.assertEqual([x["body"] for x in by_id["tasks"]], ["old"])
        self.assertEqual((await self.worker("get_pending_tasks", channel="other",thread_id=first))["pending_count"],0)
        self.assertTrue((await self.worker("get_pending_tasks"))["has_more"])

    async def test_followup_is_not_answered_by_the_previous_reply(self):
        tid, *_ = server.create_or_append_gemini_message(body="first")
        await self.worker("dot_reply",thread_id=tid,body="first answer")
        server.create_or_append_gemini_message(thread_id=tid,body="second")
        current=await self.worker("get_dot_reply",thread_id=tid,latest_only=True)
        self.assertIsNone(current["latest_reply"])
        self.assertEqual(current["worker_receipt"],"unconfirmed")
        await self.worker("dot_status_update",thread_id=tid,note="ack")
        current=await self.worker("get_dot_reply",thread_id=tid,latest_only=True)
        self.assertEqual(current["worker_receipt"],"progress")

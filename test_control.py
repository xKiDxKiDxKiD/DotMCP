"""Local transaction tests; no external delivery."""
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import server
from runtime_spec import ASTRA


class ControlTest(unittest.IsolatedAsyncioTestCase):
    async def test_control_does_not_reopen_thread(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(server, "DB_PATH", Path(tmp)/"test.db"), \
                patch.object(server, "dispatch_native_run", new=AsyncMock()), \
                patch.object(server, "deliver_saved_event", new=AsyncMock(return_value=[])):
            server.init_db()
            spec = dict(model=ASTRA, effort="high", prompt="test")
            run = await server.spawn_native_run(None, dict(run_title="test", agents=[spec, spec]))
            rid = run["run_id"]
            first, last = run["agent_ids"]
            def snapshot():
                return server.get_thread_full(rid)
            start = snapshot()["waiting_since"]
            for target, force in [(first, True), (last, False), (last, True)]:
                result = await server.steer_native_run(None, dict(
                    run_id=rid, agent_id=target, action="cancel", force=force), sender="user")
                t = snapshot()
                self.assertIn(result["controls"][0]["id"], t["messages"][-1]["body"])
                if target == last and force:
                    self.assertEqual((t["status"], t["waiting_since"], t["run"]["active_count"]),
                                     ("replied", 0, 0))
                else:
                    self.assertEqual((t["status"], t["waiting_since"], t["run"]["active_count"]),
                                     ("waiting", start, 1))
            self.assertEqual(len(t["messages"]), 4)
            server.create_or_append_gemini_message(body="follow up", thread_id=rid, sender="user")
            self.assertEqual(snapshot()["status"], "waiting")
            server.append_dot_reply(thread_id=rid, body="ok")
            self.assertEqual(snapshot()["status"], "replied")

    async def test_reconnect_after_pre_start_question(self):
        import json
        with tempfile.TemporaryDirectory() as tmp, patch.object(server, "DB_PATH", Path(tmp)/"test.db"), \
                patch.object(server, "dispatch_native_run", new=AsyncMock()):
            server.init_db()
            spec = dict(model=ASTRA, effort="high", prompt="test")
            run = await server.spawn_native_run(None, dict(run_title="test", agents=[spec, spec]))
            rid = run["run_id"]
            first, second = run["agent_ids"]
            for aid in (first, second):
                server.runtime.report("agent_ask", dict(agent_id=aid, question="permission?"))
            server.runtime.report("agent_start", dict(agent_id=first, actual_model=ASTRA, actual_effort="high"))
            with closing(server.db_connect()) as conn, conn:
                self.assertIsNone(conn.execute("SELECT pending_question FROM agents WHERE id=?", (first,)).fetchone()[0])
                conn.execute("UPDATE agents SET pending_question=? WHERE id=?", ('{"question":"old"}', first))
            pending = server.runtime.pending(dict(run_id=rid))["runs"][0]["agents"]
            self.assertIsNone(pending[0]["pending_question"])
            self.assertEqual(pending[1]["pending_question"]["question"], "permission?")
            self.assertEqual(sum(e["kind"] == "question" for e in server.runtime.get(rid)["timeline"]), 2)
            ordinary = server.create_or_append_gemini_message(body="hello", sender="user")[0]
            tasks = await server.handle_tool_call(None, "get_pending_tasks", {})
            self.assertEqual([t["thread_id"] for t in json.loads(tasks["content"][0]["text"])["tasks"]], [ordinary])

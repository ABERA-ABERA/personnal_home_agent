"""真实 Deep Agents 中断和恢复，内存 SQL 与模拟 Redis，禁止联网。"""

import asyncio
import logging
from unittest.mock import patch
from uuid import uuid4

from fakeredis.aioredis import FakeRedis
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.exc import OperationalError

from app.Agents.subagent import build_child_agent
from app.request_context import AgentContext
from Controller.agentApprovalController import router
from Core.redis import RedisStore
from Core.session_fence import acquire_session_fence
from Core.subagent_queue import JOBS
from Service.AgentService import AgentService
from tests.test_conversations import ConversationTestFixture
from tests.test_subagents import ChildModel, tool_call


logger = logging.getLogger(__name__)
URL = "/chat/approvals"


class ApprovalTests(ConversationTestFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.app.include_router(router)
        self.redis = RedisStore(await self.enterAsyncContext(FakeRedis(decode_responses=True)))
        self.saver = InMemorySaver()
        self.model = ChildModel(responses=[
            tool_call("compute", query="6*7"), tool_call("TaskSummary", summary="done"),
        ])
        self.enterContext(patch("app.Agents.mainAgentbuilder.model", self.model))
        self.ctx = AgentContext(
            thread_id=f"{self.owner}:first", user_id=str(self.owner), session_id="first", trace_id="test",
        )
        self.manager = self.restart()

    def restart(self):
        service = AgentService(
            checkpointer=self.saver, redis=self.redis, session_factory=self.app.state.db_sessionmaker,
        )
        self.app.state.agent_service = service
        return service.agent_manager

    async def submit(self, permissions=None):
        return await self.manager.submit(
            self.ctx, name="计算助手", prompt="算一下", permissions=permissions or [],
            agent_id="math", agent_type="normal_agent", workspace="/work", call_id=str(uuid4()),
        )

    async def messages(self, user=None, **params):
        result = await self._request("GET", URL, user=user or self.owner, params=params)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    async def choose(self, row, decision="approve", user=None, **extra):
        return await self._request("POST", f"{URL}/{row['id']}/decision", user=user or self.owner,
                                   json={"decision": decision, **extra})

    async def tools(self, run):
        snapshot = await build_child_agent(run, self.model, self.saver).aget_state(run.config)
        return [m for m in snapshot.values["messages"] if isinstance(m, ToolMessage)]

    async def test_reload_approve_once_and_resume_on_another_worker(self):
        run = await self.submit()
        async with acquire_session_fence(self.redis, self.ctx.thread_id):
            await self.manager.execute(run.run_id)
            self.assertIsNone(await self.manager.queue.claim(JOBS))
            self.assertEqual((await self.manager.get(self.ctx, run.run_id)).status, "waiting_approval")
            self.assertFalse(await self.tools(run))
            events = self.manager.queue.replies(self.owner, "0-0")
            frame = await asyncio.wait_for(anext(events), 2)
            await events.aclose()
            self.assertEqual(frame["type"], "approval_changed")
            self.assertEqual(frame["data"], {"session_id": "first", "run_id": run.run_id})
            worker = self.restart()
            row, = await self.messages()
            self.assertEqual((row["type"], row["choices"]), ("tool_approval", ["approve", "reject"]))
            self.assertEqual(row["tool_args"], {"query": "6*7"})
            self.assertIsNotNone(row["after_message_id"])
            self.assertEqual(await self.messages(session_id="second"), [])
            self.assertEqual((await self.choose(row)).json()["status"], "approved")
            self.assertEqual((await self.choose(row)).status_code, 200)
            self.assertEqual((await self.choose(row, "reject")).status_code, 409)
            self.assertEqual(await self.messages(), [])
            self.assertEqual(await worker.queue.claim(JOBS), run.run_id)
            await worker.execute(run.run_id)
            self.assertEqual((await worker.get(self.ctx, run.run_id)).status, "completed")
        self.assertEqual([m.content for m in await self.tools(run) if m.name == "compute"], ["42"])
        history, = await self.messages(session_id="first", pending_only=False)
        self.assertEqual(history["status"], "approved")
        self.assertEqual(history["choices"], [])
        self.assertTrue(history["resolved_at"])
        logger.info("重建服务后可查询，主会话占用期间子任务独立审批，重复提交只执行一次")

    async def test_parallel_choices_and_repeat_call_needs_new_approval(self):
        self.model.responses = [
            AIMessage(content="", tool_calls=[
                {"name": "compute", "args": {"query": q}, "id": str(uuid4())} for q in ["1+2", "5*8"]
            ]),
            tool_call("compute", query="1+2"),
            tool_call("TaskSummary", summary="done"),
        ]
        run = await self.submit()
        await self.manager.execute(run.run_id)
        a, b = sorted(await self.messages(), key=lambda m: m["tool_args"]["query"])
        self.assertEqual((await self.choose(a)).status_code, 200)
        self.assertIsNone(await self.manager.queue.claim(JOBS))
        self.assertEqual((await self.choose(b, "reject")).status_code, 200)
        await self.manager.execute(run.run_id)
        c, = await self.messages()
        self.assertNotIn(c["id"], {a["id"], b["id"]})
        self.assertEqual(c["tool_args"], a["tool_args"])
        self.assertEqual((await self.choose(c, "reject")).status_code, 200)
        await self.manager.execute(run.run_id)
        results = [m.content for m in await self.tools(run) if m.name == "compute"]
        self.assertEqual(results.count("3"), 1)
        self.assertNotIn("40", results)
        self.assertEqual(len(await self.messages(pending_only=False)), 3)
        logger.info("并行工具分别决定，拒绝未执行，同工具同参数再次提交仍需审批")

    async def test_scope_cancellation_and_no_bypass(self):
        run = await self.submit()
        await self.manager.execute(run.run_id)
        row, = await self.messages()
        path = f"{URL}/{row['id']}"
        self.assertEqual((await self._request("GET", URL)).status_code, 401)
        self.assertEqual((await self._request("GET", path, user=self.owner)).json(), row)
        self.assertEqual(await self.messages(self.other_user), [])
        self.assertEqual((await self._request("GET", path, user=self.other_user)).status_code, 404)
        self.assertEqual((await self.choose(row, user=self.other_user)).status_code, 404)
        self.assertEqual((await self.choose(row, args={"query": "1+1"})).status_code, 422)
        for action in ["pause", "resume"]:
            current = await self.manager.control(self.ctx, run.run_id, action)
            self.assertEqual(current.status, "waiting_approval")
        await self.manager.control(self.ctx, run.run_id, "stop")
        await self.manager.execute(run.run_id)
        self.assertEqual((await self.choose(row)).status_code, 409)
        self.assertEqual((await self.messages(pending_only=False))[0]["status"], "cancelled")
        self.assertIsNone(await self.saver.aget(run.config))
        logger.info("已阻止跨用户、篡改工具参数及普通恢复，停止后原审批失效")

    async def test_granted_tool_has_no_prompt(self):
        run = await self.submit(["compute"])
        await self.manager.execute(run.run_id)
        self.assertEqual(await self.messages(pending_only=False), [])
        self.assertEqual((await self.manager.get(self.ctx, run.run_id)).status, "completed")
        logger.info("预授权计算工具直接执行，无审批记录")

    async def test_waiting_child_does_not_block_parent_chat(self):
        from app.Agents import mainAgentbuilder as builder

        run = await self.submit()
        await self.manager.execute(run.run_id)
        row, = await self.messages()
        parent = ChildModel(responses=[
            tool_call("compute", query="2+3"),
            AIMessage(content="five"),
            AIMessage(content="child finished"),
        ])
        with patch.object(builder, "model", parent), patch.object(builder, "MCPAdapter", side_effect=OSError):
            async with self.app.state.agent_service.open_stream(
                user_id=self.owner, session_id="first", request="another question",
            ) as events:
                result = [event async for event in events]
            self.assertEqual(result[-1]["type"], "done")
            self.assertIn("compute", [event["data"]["name"] for event in result if event["type"] == "tool_start"])
            self.assertEqual(await self.messages(), [row])
            self.assertEqual((await self.choose(row)).status_code, 200)
            await self.manager.execute(run.run_id)
            await self.manager.deliver(run.run_id)
        history = await self._request("GET", "/conversations/first/messages", user=self.owner)
        self.assertEqual([r["content"] for r in history.json()[-3:]], ["another question", "five", "child finished"])
        self.assertEqual(history.json()[-4]["id"], row["after_message_id"])
        logger.info("子任务等待时主 Agent 免审批执行同一工具，子任务完成后原会话追加复核回复")

    async def test_private_workspace_tools_skip_approval(self):
        self.model.responses = [
            tool_call("write_file", file_path="/answer.md", content="draft"),
            tool_call("edit_file", file_path="/answer.md", old_string="draft", new_string="final"),
            tool_call("read_file", file_path="/answer.md"),
            tool_call("ls", path="/"),
            tool_call("glob", pattern="*.md"),
            tool_call("grep", pattern="final"),
            *self.model.responses,
        ]
        run = await self.submit()
        await self.manager.execute(run.run_id)
        row, = await self.messages(pending_only=False)
        self.assertEqual(row["tool_name"], "compute")
        files = await self.tools(run)
        self.assertEqual([m.name for m in files], ["write_file", "edit_file", "read_file", "ls", "glob", "grep"])
        self.assertTrue(all(m.status == "success" for m in files))
        self.assertIn("final", files[2].text)
        self.assertEqual((await self.choose(row)).status_code, 200)
        await self.manager.execute(run.run_id)
        result = await self.manager.get(self.ctx, run.run_id)
        self.assertEqual(result.result.artifacts, [f"/work/{run.run_id}/answer.md"])
        logger.info("私有工作区文件工具直接执行，未预授权的计算工具仍需审批")

    async def test_delete_conversation_invalidates_and_cleans_up(self):
        run = await self.submit()
        await self.manager.execute(run.run_id)
        row, = await self.messages()
        result = await self._request("DELETE", "/conversations/first", user=self.owner)
        self.assertEqual(result.status_code, 204)
        self.assertFalse(await self.messages(pending_only=False))
        self.assertEqual((await self.choose(row)).status_code, 404)
        self.assertEqual(await self.manager.queue.claim(JOBS), run.run_id)
        await self.manager.execute(run.run_id)
        self.assertIsNone(await self.saver.aget(run.config))
        self.assertFalse(await self.manager.queue.active(run.thread_id))
        logger.info("会话删除后不可继续审批，等待中的子线程已清理")

    async def test_failed_requeue_rolls_back_choice(self):
        run = await self.submit()
        await self.manager.execute(run.run_id)
        row, = await self.messages()
        with patch.object(self.manager.queue, "save", return_value=False):
            self.assertEqual((await self.choose(row)).status_code, 409)
        self.assertEqual(await self.messages(), [row])
        self.assertFalse(await self.tools(run))
        self.assertEqual((await self.choose(row, "reject")).status_code, 200)
        logger.info("队列状态竞争时数据库决定回滚，原请求仍可处理")

    async def test_storage_error_fails_closed_and_retry_does_not_duplicate(self):
        run = await self.submit()
        with patch("Mapper.AgentApprovalMapper.AgentApprovalMapper.register",
                   side_effect=OperationalError("offline", {}, Exception())):
            with self.assertRaises(OperationalError):
                await self.manager.execute(run.run_id)
        self.assertEqual(await self.messages(), [])
        self.assertFalse(await self.tools(run))
        events = self.manager.queue.replies(self.owner, None)
        self.assertEqual((await anext(events))["id"], "0-0")
        await events.aclose()
        await self.manager.execute(run.run_id)
        row, = await self.messages()
        self.assertEqual((await self.choose(row, "reject")).status_code, 200)
        await self.manager.execute(run.run_id)
        self.assertEqual(len(await self.messages(pending_only=False)), 1)
        self.assertEqual((await self.manager.get(self.ctx, run.run_id)).status, "completed")
        logger.info("写入失败不执行、不通知，恢复后仅生成一条审批")

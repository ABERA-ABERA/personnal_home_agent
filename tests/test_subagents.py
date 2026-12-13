"""用真实 Deep Agents 图、独立 Redis 客户端和可控模型验证任务生命周期。"""

import asyncio
import logging
import unittest
from dataclasses import replace
from importlib import import_module
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from deepagents.backends.utils import create_file_data
from fakeredis import FakeServer
from fakeredis.aioredis import FakeRedis
from langchain.tools import ToolRuntime
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.Agents.subagent import build_child_agent
from app.request_context import AgentContext
from Core.redis import RedisStore
from Core.session_fence import SessionBusyError, acquire_session_fence
from Core.subagent_queue import EVENTS, JOBS
from Mapper.ConversationMessageMapper import ConversationDeletedError
from Service.AgentManager import AgentManager
from Service.SubagentErrorLog import SubagentErrorLog


logger = logging.getLogger(__name__)
tools = import_module("app.Tools.AgentsOrchestrator ")


def tool_call(tool_name: str, **args) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": tool_name, "args": args, "id": str(uuid4())}])


class ChildModel(FakeMessagesListChatModel):
    gate: asyncio.Event | None = None
    waiting: asyncio.Event | None = None
    bound: list[str] = []

    def bind_tools(self, tools, **kwargs):
        self.bound = [item.name for item in tools]
        return self

    async def _agenerate(self, messages, **kwargs):
        if self.i == 1 and self.gate:
            self.waiting.set()
            await self.gate.wait()
        return self._generate(messages)


class SubagentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = FakeServer()
        self.saver = InMemorySaver()
        self.notify = AsyncMock(return_value=uuid4())
        self.model = ChildModel(responses=[
            tool_call("write_file", file_path="/notes/doc.md", content="test artifact"),
            tool_call("TaskSummary", summary="report ready"),
        ])
        self.manager = self.new_manager()
        self.worker = self.new_manager()
        owner = str(uuid4())
        self.context = AgentContext(
            thread_id=f"{owner}:test", trace_id="test", user_id=owner,
            session_id="test", agent_manager=self.manager,
        )
        self.runtime = ToolRuntime(
            state={}, context=self.context, config={}, stream_writer=lambda data: None,
            tool_call_id="test-1", store=None,
        )
        self.arguments = dict(
            name="test", TaskPrompte="write a report", toolsPermission=["compute", "write_file"],
            agentsID="writer", type="normal_agent", workspace="/reports", runtime=self.runtime,
        )

    def new_manager(self):
        client = FakeRedis(server=self.server, decode_responses=True)
        self.addAsyncCleanup(client.aclose)
        return AgentManager(RedisStore(client), self.saver, self.model, self.notify)

    async def submit(self) -> str:
        report = await tools.subAgentsAsTool.ainvoke(self.arguments)
        self.assertEqual(report["status"], "queued")
        self.assertEqual(self.model.i, 0)
        logger.info("工具立即返回排队状态 run=%s", report["run_id"])
        return report["run_id"]

    async def test_listener_dispatches_and_notifies_after_parent_unlocks(self):
        run_id = await self.submit()
        self.assertEqual(run_id, await self.submit())
        owner = self.context
        async with self.worker.listen():
            async with acquire_session_fence(self.manager.redis, owner.thread_id):
                async with asyncio.timeout(5):
                    while (await self.manager.get(owner, run_id)).status != "completed":
                        await asyncio.sleep(0.05)
                self.notify.assert_not_awaited()
            async with asyncio.timeout(5):
                while await self.manager.redis.client.zscore(EVENTS, run_id) is not None:
                    await asyncio.sleep(0.05)
        self.notify.assert_awaited_once()
        run, files = self.notify.await_args.args
        expected = f"/reports/{run_id}/notes/doc.md"
        logger.info("主会话解锁后通知一次，产物=%s", run.result.artifacts)
        self.assertEqual(run.result.summary, "report ready")
        self.assertEqual(run.result.artifacts, [expected])
        self.assertEqual(files[expected]["content"], "test artifact")
        self.assertIn("compute", self.model.bound)
        self.assertIn("web_search", self.model.bound)
        self.assertNotIn("web_search", run.agent.allowed_tools)
        self.assertFalse(set(self.model.bound) & {"task", "shell", "execute"})
        self.assertEqual(await tools.listRuningSubagents.ainvoke({"runtime": self.runtime}), [])
        self.assertFalse(self.worker.active_runtimes)
        await self.manager.deliver(run_id)
        self.notify.assert_awaited_once()

    async def test_listener_stops_even_if_lock_cleanup_consumes_cancellation(self):
        releasing = asyncio.Event()
        run_id = str(uuid4())
        await self.worker.redis.client.zadd(EVENTS, {run_id: 0})

        async def finish_delivery(_):
            releasing.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                # 模拟退出时恰好在等待已取消的续租任务。
                return

        with patch.object(self.worker, "deliver", side_effect=finish_delivery) as deliver:
            async with asyncio.timeout(3):
                async with self.worker.listen():
                    await releasing.wait()
            deliver.assert_awaited_once_with(run_id)
        logger.info("通知确认与关闭监听器同时发生，所有监听任务均已退出")

    async def test_retry_summary_after_plain_answer(self):
        self.model.responses = [
            self.model.responses[0], AIMessage(content="plain answer"), tool_call("TaskSummary", summary="structured"),
        ]
        run_id = await self.submit()
        await self.worker.execute(run_id)
        run = await self.manager.get(self.context, run_id)
        self.assertEqual(run.result.summary, "structured")
        self.assertEqual(run.step_count, 4)
        self.assertEqual(self.model.bound, ["TaskSummary"])
        self.assertEqual(len(run.result.artifacts), 1)

    async def test_fallback_after_two_summary_retries(self):
        self.model.responses = [AIMessage(content=text) for text in ("first", "second", "final", "too many")]
        run_id = await self.submit()
        await self.worker.execute(run_id)
        run = await self.manager.get(self.context, run_id)
        self.assertEqual((run.status, run.step_count), ("completed", 3))
        self.assertEqual(run.result.summary, "final")

    async def test_continuous_execution_uses_one_invocation(self):
        run_id = await self.submit()
        run = await self.manager.get(self.context, run_id)
        graph = build_child_agent(run, self.model, self.saver, queue=self.worker.queue)
        with patch("Service.AgentManager.build_child_agent", return_value=graph), patch.object(
            graph, "ainvoke", wraps=graph.ainvoke,
        ) as invoke:
            await self.worker.execute(run_id)
        invoke.assert_awaited_once()
        self.assertNotIn("interrupt_after", invoke.await_args.kwargs)
        result = await self.manager.get(self.context, run_id)
        self.assertEqual((result.status, result.step_count), ("completed", 3))
        logger.info("单次图调用完成两次模型调用和一次工具执行")

    async def test_pause_before_second_tool(self):
        self.model.responses.insert(1, tool_call("write_file", file_path="/later.md", content="later"))
        self.model.gate = asyncio.Event()
        self.model.waiting = asyncio.Event()
        run_id = await self.submit()
        work = asyncio.create_task(self.worker.execute(run_id))
        await asyncio.wait_for(self.model.waiting.wait(), 5)
        await self.manager.control(self.context, run_id, "pause")
        self.model.gate.set()
        await asyncio.wait_for(work, 5)
        paused = await self.manager.get(self.context, run_id)
        self.assertEqual((paused.status, paused.step_count), ("paused", 3))
        self.assertEqual(len(paused.workspace.artifacts), 1)
        await self.manager.control(self.context, run_id, "resume")
        await self.new_manager().execute(run_id)
        result = await self.manager.get(self.context, run_id)
        self.assertEqual((result.status, result.step_count), ("completed", 5))
        self.assertEqual(len(result.workspace.artifacts), 2)
        logger.info("挂起后第二次写文件等待恢复，模型没有重复运行")

    async def test_step_budget_blocks_next_tool(self):
        run_id = await self.submit()
        current = await self.manager.get(self.context, run_id)
        near_limit = current.model_copy(update={"step_count": 59})
        self.assertTrue(await self.manager.queue.save(current, near_limit))
        with self.assertLogs("Service.SubagentErrorLog", level="ERROR") as logs:
            await self.worker.execute(run_id)
        result = await self.manager.get(self.context, run_id)
        self.assertEqual((result.status, result.step_count), ("failed", 60))
        self.assertFalse(result.workspace.artifacts)
        self.assertIn("子任务超过执行步数限制", logs.output[0])

    async def test_pause_then_resume_on_another_worker(self):
        self.model.gate = asyncio.Event()
        self.model.waiting = asyncio.Event()
        run_id = await self.submit()
        args = {"run_id": run_id, "runtime": self.runtime}
        work = asyncio.create_task(self.worker.execute(run_id))
        await asyncio.wait_for(self.model.waiting.wait(), 5)
        paused = await tools.hangOffSubagents.ainvoke(args)
        self.assertEqual(paused["status"], "paused")
        self.model.gate.set()
        await asyncio.wait_for(work, 5)
        self.assertIsNone(await self.manager.queue.claim(JOBS))
        progress = await tools.getTheschedule.ainvoke(args)
        self.assertEqual(progress["status"], "paused")
        self.assertEqual(len(progress["workspace"]["artifacts"]), 1)
        self.assertIsNone(progress["result"])
        resumed = await tools.hangOffSubagents.ainvoke({**args, "resume": True})
        self.assertEqual(resumed["status"], "queued")
        replacement = self.new_manager()
        await replacement.execute(run_id)
        run = await replacement.get(self.context, run_id)
        self.assertEqual(run.status, "completed")
        snapshot = await build_child_agent(run, self.model, self.saver).aget_state(run.config)
        self.assertEqual(run.retry_count, 0)
        writes = [
            call for message in snapshot.values["messages"] if isinstance(message, AIMessage)
            for call in message.tool_calls if call["name"] == "write_file"
        ]
        logger.info("跨实例恢复 run=%s 写入工具执行次数=%s", run_id, len(writes))
        self.assertEqual(len(writes), 1)

    async def test_reclaim_after_worker_shutdown_keeps_finished_steps(self):
        self.model.gate = asyncio.Event()
        self.model.waiting = asyncio.Event()
        run_id = await self.submit()
        work = asyncio.create_task(self.worker.execute(run_id))
        await asyncio.wait_for(self.model.waiting.wait(), 5)
        work.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await work
        self.assertFalse(self.worker.active_runtimes)
        # 模拟领取的可见时间已到，新进程使用同一份检查点。
        self.assertIsNone(await self.manager.queue.claim(JOBS))
        await self.manager.queue.retry(JOBS, run_id, delay=0)
        self.assertEqual(await self.manager.queue.claim(JOBS), run_id)
        self.model.gate.set()
        await self.manager.execute(run_id)
        run = await self.manager.get(self.context, run_id)
        self.assertEqual((run.status, run.retry_count), ("completed", 1))
        self.assertEqual(run.result.artifacts, [f"/reports/{run_id}/notes/doc.md"])
        snapshot = await build_child_agent(run, self.model, self.saver).aget_state(run.config)
        writes = [m for m in snapshot.values["messages"] if m.name == "write_file"]
        self.assertEqual(len(writes), 1)
        logger.info("工作进程退出后重新领取，已完成的文件写入未重放 run=%s", run_id)

    async def test_pause_and_cancel_before_first_step(self):
        run_id = await self.submit()
        args = {"run_id": run_id, "runtime": self.runtime}
        await tools.hangOffSubagents.ainvoke(args)
        self.assertIsNone(await self.manager.queue.claim(JOBS))
        await tools.stopRuningSubagents.ainvoke(args)
        self.assertEqual(await self.manager.queue.claim(JOBS), run_id)
        await self.worker.execute(run_id)
        report = await tools.getTheschedule.ainvoke(args)
        self.assertEqual((report["status"], report["step_count"]), ("cancelled", 0))
        self.assertFalse(self.model.bound)
        self.assertFalse(await self.manager.queue.active(self.context.thread_id))
        logger.info("排队任务在首次执行前挂起并停止，未调用模型 run=%s", run_id)

    async def test_stop_clears_only_target_artifacts(self):
        self.model.gate = asyncio.Event()
        self.model.waiting = asyncio.Event()
        run_id = await self.submit()
        work = asyncio.create_task(self.worker.execute(run_id))
        await asyncio.wait_for(self.model.waiting.wait(), 5)
        running = (await tools.listRuningSubagents.ainvoke({"runtime": self.runtime}))[0]
        self.assertTrue(running["workspace"]["artifacts"])
        second = await tools.subAgentsAsTool.ainvoke({
            **self.arguments, "agentsID": "sibling", "runtime": replace(self.runtime, tool_call_id="sibling"),
        })
        stopped = await tools.stopRuningSubagents.ainvoke({"run_id": run_id, "runtime": self.runtime})
        self.assertEqual(stopped["status"], "cancelling")
        await asyncio.wait_for(work, 5)
        run = await self.manager.get(self.context, run_id)
        self.assertEqual(run.status, "cancelled")
        self.assertFalse(run.workspace.artifacts)
        self.assertIsNone(await self.saver.aget(run.config))
        self.assertEqual((await self.manager.get(self.context, second["run_id"])).status, "queued")
        self.assertNotEqual(second["workspace"]["workspace_path"], run.workspace.workspace_path)
        self.assertEqual(await self.manager.queue.claim(EVENTS), run_id)
        logger.info("已停止运行中的子任务 run=%s，子线程已清空", run_id)

    async def test_child_can_only_read_the_granted_virtual_subtree(self):
        self.runtime.state["files"] = {
            "/reports/source.md": create_file_data("input"),
            "/reports/private.bin": create_file_data("ZmlsZQ==", encoding="base64"),
            "/reports-other/secret.txt": create_file_data("outside"),
            f"/reports/{uuid4()}/other.md": create_file_data("sibling"),
        }
        run_id = await self.submit()
        await self.worker.execute(run_id)
        run = await self.manager.get(self.context, run_id)
        snapshot = await build_child_agent(run, self.model, self.saver).aget_state(run.config)
        self.assertEqual(set(snapshot.values["files"]), {"/source.md", "/notes/doc.md"})
        self.assertEqual(run.result.artifacts, [f"/reports/{run_id}/notes/doc.md"])
        self.assertEqual(await self.worker.queue.inputs(run_id), {})
        logger.info("授权目录输入已隔离，原文件和其他子任务产物未重复发布")

    async def test_rejects_forbidden_tools_paths_and_foreign_runs(self):
        for invalid in (
            {"workspace": "../outside"}, {"workspace": "C:\\private"}, {"workspace": "//server/share"},
            {"toolsPermission": ["shell"]}, {"type": "browser_agent", "toolsPermission": ["compute"]},
        ):
            result = await tools.subAgentsAsTool.ainvoke({**self.arguments, **invalid})
            self.assertIsInstance(result, str)
        self.assertIsNone(await self.manager.queue.claim(JOBS))
        run_id = await self.submit()
        other = replace(self.context, thread_id=f"{self.context.user_id}:other", session_id="other")
        with self.assertRaises(ValueError):
            await self.worker.control(other, run_id, "stop")
        self.assertEqual(await self.worker.queue.active(other.thread_id), [])
        self.assertEqual((await self.worker.get(self.context, run_id)).status, "queued")
        logger.info("拒绝越权工具、无效工作区和其他会话的控制请求")

    async def test_child_exceptions_insert_log_with_run_context(self):
        database = MagicMock()
        database.execute = AsyncMock()
        database.__aenter__.return_value = database
        database.begin = MagicMock()
        self.worker.errors = SubagentErrorLog(MagicMock(return_value=database))
        self.model.responses = [tool_call("compute", query="1/0"), tool_call("TaskSummary", summary="done")]
        run_id = await self.submit()
        with patch.object(self.worker, "_save_progress", side_effect=RuntimeError("write failed token=private-value")):
            await self.worker.execute(run_id)
        failed = await self.manager.get(self.context, run_id)
        self.assertEqual(failed.status, "failed")
        inserts = [call.args[1] for call in database.execute.await_args_list]
        self.assertEqual(
            [(row["stage"], row["exception_type"], row["tool_name"]) for row in inserts],
            [("tool", "ZeroDivisionError", "compute"), ("execute", "RuntimeError", None)],
        )
        self.assertTrue(all(str(row["run_id"]) == run_id and row["session_id"] == "test" for row in inserts))
        self.assertIn("_run_agent", inserts[1]["stack_trace"])
        self.assertNotIn("private-value", str(inserts))
        logger.info("已验证工具异常和任务失败的日志入库参数 run=%s", run_id)

    async def test_failure_redelivery_and_deleted_conversation(self):
        run_id = await self.submit()
        self.model.responses = []
        await self.worker.execute(run_id)
        failed = await self.manager.get(self.context, run_id)
        self.assertEqual(failed.status, "failed")
        self.assertTrue(failed.error_message)
        self.notify.side_effect = [SessionBusyError(), ConversationDeletedError()]
        with self.assertRaises(SessionBusyError):
            await self.manager.deliver(run_id)
        self.assertIsNotNone(await self.manager.redis.client.zscore(EVENTS, run_id))
        await self.worker.deliver(run_id)
        self.assertIsNone(await self.manager.redis.client.zscore(EVENTS, run_id))
        replies = self.manager.queue.replies(failed.user_id, None)
        self.assertEqual((await anext(replies))["id"], "0-0")
        await replies.aclose()
        logger.info("会话繁忙时保留通知，删除后跳过消息和页面推送")

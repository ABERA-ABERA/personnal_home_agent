"""后台 Deep Agent 的任务调度和完成通知消费。"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from deepagents.backends.protocol import FileData
from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, StateSnapshot
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.Agents.subagent import (
    PAUSE, SUBAGENT_PROMPT, allowed_tools, artifact_files, build_child_agent, task_summary, update_workspace,
    virtual_path, workspace_inputs,
)
from app.request_context import AgentContext
from Core.checkpointer import build_thread_id
from Core.redis import RedisStore
from Core.session_fence import SessionBusyError, SessionFenceUnavailableError, acquire_session_fence
from Core.subagent_errors import child_error_handler
from Core.subagent_queue import EVENTS, JOBS, SubagentQueue
from Domain.DTO.SubagentDTO import (
    TERMINAL, AgentMetadata, AgentRunState, AgentType, SubagentResult, WorkspaceState,
)
from Mapper.ConversationMessageMapper import ConversationDeletedError
from Service.AgentApprovalService import AgentApprovalService
from Service.SubagentErrorLog import SubagentErrorLog


logger = logging.getLogger(__name__)
NotifyParent = Callable[[AgentRunState, dict[str, FileData]], Awaitable[UUID]]


@dataclass
class AgentRuntime:
    """只在当前进程持有运行对象，跨进程状态由 Redis 和检查点保存。"""

    agent_instance: CompiledStateGraph
    task: asyncio.Task


class AgentManager:
    def __init__(
        self, redis: RedisStore, checkpointer: BaseCheckpointSaver, model: BaseChatModel,
        notify_main_agent: NotifyParent, *, reader: Redis | None = None,
        approvals: AgentApprovalService | None = None,
        errors: SubagentErrorLog | None = None,
    ):
        self.redis = redis
        self.queue = approvals.queue if approvals else SubagentQueue(redis, reader)
        self.approvals = approvals
        self.errors = errors or SubagentErrorLog()
        self.checkpointer = checkpointer
        self.model = model
        self.notify_main_agent = notify_main_agent
        self.active_runtimes: dict[str, AgentRuntime] = {}

    async def submit(
        self, context: AgentContext, *, name: str, prompt: str, permissions: list[str],
        agent_id: str, agent_type: AgentType, workspace: str, call_id: str | None,
        files: dict[str, FileData] | None = None,
    ) -> AgentRunState:
        if not context.user_id or not context.session_id or (
            context.thread_id != build_thread_id(context.user_id, context.session_id)
        ):
            raise ValueError("子任务必须属于已登录用户的当前会话。")
        if not name.strip() or not agent_id.strip() or not prompt.strip():
            raise ValueError("子 Agent 名称、标识和任务内容不能为空。")
        # 重放同一工具调用时复用原记录，避免重复启动。
        run_id = str(uuid5(NAMESPACE_URL, f"{context.thread_id}\0{call_id}")) if call_id else str(uuid4())
        metadata = AgentMetadata(
            agent_id=agent_id.strip(), agent_name=name.strip(), type=agent_type,
            description=prompt.strip()[:120], system_prompt=SUBAGENT_PROMPT,
            allowed_tools=allowed_tools(agent_type, permissions),
            model_name=getattr(self.model, "model_name", None) or type(self.model).__name__,
        )
        directory = virtual_path(workspace)
        run = AgentRunState(
            run_id=run_id, task_id=str(uuid4()), agent=metadata, task_description=prompt.strip(),
            user_id=UUID(context.user_id), thread_id=context.thread_id, session_id=context.session_id,
            workspace=WorkspaceState(workspace_id=run_id, workspace_path=f"{directory}/{run_id}"),
        )
        try:
            accepted = await self.queue.submit(run, workspace_inputs(directory, files or {}))
        except Exception as error:
            await self.errors.record("submit", error, run_id=run_id, session_id=run.session_id)
            raise
        logger.info("子任务已登记 run=%s status=%s", accepted.run_id, accepted.status)
        return accepted

    async def get(self, context: AgentContext, run_id: str) -> AgentRunState:
        try:
            canonical_id = str(UUID(run_id))
        except ValueError as error:
            raise ValueError("无效的 run_id。") from error
        run = await self.queue.get(canonical_id)
        if run is None or run.thread_id != context.thread_id or str(run.user_id) != context.user_id:
            raise ValueError("当前会话没有该子任务。")
        return run

    async def control(self, context: AgentContext, run_id: str, action: str) -> AgentRunState:
        while True:
            current = await self.get(context, run_id)
            if current.status in TERMINAL or current.status == "cancelling":
                return current
            run = current.model_copy(deep=True)
            if action == "stop":
                run.status = "cancelling"
                run.workspace.current_action = "正在停止并清理产物"
            elif action == "pause" and current.status != "waiting_approval":
                run.status = "paused"
                run.workspace.current_action = "已请求在当前步骤后挂起"
            elif action == "resume" and current.status == "paused":
                run.status = "queued"
                run.workspace.current_action = "等待恢复"
            else:
                return current
            if await self.queue.save(current, run):
                logger.info("子任务控制 run=%s action=%s", run_id, action)
                return run

    @asynccontextmanager
    async def listen(self) -> AsyncIterator[None]:
        """在 FastAPI 生命周期内运行。请求和 SSE 关闭后仍继续消费。"""
        stopping = asyncio.Event()
        async with asyncio.TaskGroup() as group:
            workers = [group.create_task(self._listen(JOBS, stopping)) for _ in range(4)]
            workers.append(group.create_task(self._listen(EVENTS, stopping)))
            try:
                yield
            finally:
                # 租约清理可能消化 CancelledError，此时也必须阻止下一次领取。
                stopping.set()
                for worker in workers:
                    worker.cancel()

    async def _listen(self, queue: str, stopping: asyncio.Event) -> None:
        stage = "execute" if queue == JOBS else "deliver"
        while not stopping.is_set():
            run_id = None
            try:
                run_id = await self.queue.claim(queue)
                if not run_id:
                    await asyncio.sleep(0.5)
                    continue
                try:
                    if queue == JOBS:
                        await self.execute(run_id)
                    else:
                        await self.deliver(run_id)
                except SessionBusyError:
                    await self.queue.retry(queue, run_id)
                except Exception as error:
                    await self.errors.record(f"{stage}_retry", error, run_id=run_id)
                    await self.queue.retry(queue, run_id, delay=5)
            except (RedisError, TimeoutError) as error:
                await self.errors.record(f"{stage}_queue", error, run_id=run_id)
                await asyncio.sleep(3)

    async def execute(self, run_id: str) -> None:
        """独立租约保护子线程，允许主会话继续收发消息。"""
        async with acquire_session_fence(self.redis, f"subagent:{run_id}") as fence:
            with fence.guard():
                run = await self.queue.get(run_id)
                if not run or run.status in TERMINAL or run.status in {"paused", "waiting_approval"}:
                    return
                if run.status == "cancelling":
                    await self._cancel(run)
                    return
                stage = "build"
                try:
                    sources = await self.queue.inputs(run_id)
                    agent = build_child_agent(run, self.model, self.checkpointer, queue=self.queue, sources=sources)
                    stage = "execute"
                    await self._run_agent(run, agent, sources)
                except ConversationDeletedError:
                    current = await self.queue.get(run_id)
                    if current and current.status not in TERMINAL:
                        await self._cancel(current)
                except (RedisError, SQLAlchemyError, SessionFenceUnavailableError):
                    raise
                except Exception as error:
                    await self.errors.record(stage, error, run_id=run_id, session_id=run.session_id)
                    current = await self.queue.get(run_id)
                    if current and current.status in {"queued", "running"}:
                        failed = current.model_copy(deep=True)
                        failed.status = "failed"
                        failed.error_message = "子任务执行失败，请核对任务参数和模型服务。"
                        failed.workspace.current_action = "执行失败"
                        failed.finished_at = datetime.now(UTC)
                        await self.queue.save(current, failed)

    async def _cancel(self, run: AgentRunState) -> None:
        # 仅删除本任务专用的子线程。产物只有成功完成后才会合并到主线程。
        if self.approvals:
            await self.approvals.cancel(run)
        await self.checkpointer.adelete_thread(run.child_thread_id)
        cancelled = run.model_copy(deep=True)
        cancelled.status = "cancelled"
        cancelled.finished_at = datetime.now(UTC)
        cancelled.workspace = WorkspaceState(
            workspace_id=run.run_id, workspace_path=run.workspace.workspace_path, current_action="已停止并清空产物",
        )
        await self.queue.save(run, cancelled)

    async def _run_agent(self, run: AgentRunState, agent: CompiledStateGraph, sources: dict[str, FileData]) -> None:
        running = run.model_copy(deep=True)
        running.status = "running"
        if run.status == "running":
            running.retry_count += 1
        running.heartbeated = datetime.now(UTC)
        running.workspace.current_action = "执行任务"
        if not await self.queue.save(run, running):
            return

        snapshot = await agent.aget_state(run.config)
        inputs = None
        if snapshot.interrupts:
            if self._paused(snapshot):
                inputs = Command(resume={item.id: True for item in snapshot.interrupts})
            else:
                inputs = await self._approval_input(running, snapshot)
                if inputs is None:
                    return
        elif not snapshot.values:
            inputs = {"messages": [("user", run.task_description)], "files": sources}
        elif not snapshot.next:
            await self._save_progress(running, snapshot, sources)
            return

        if not await self._invoke(running, agent, inputs):
            return
        snapshot = await agent.aget_state(run.config)
        current = await self.queue.get(run.run_id)
        if not current or current.status in TERMINAL:
            return
        if current.status == "cancelling":
            await self._cancel(current)
        elif snapshot.interrupts and not self._paused(snapshot) and current.status == "running":
            await self._approval_input(current, snapshot)
        else:
            await self._save_progress(current, snapshot, sources)

    @staticmethod
    def _paused(snapshot: StateSnapshot) -> bool:
        return bool(snapshot.interrupts) and all(
            isinstance(item.value, dict) and item.value.get("type") == PAUSE
            for item in snapshot.interrupts
        )

    async def _approval_input(self, run: AgentRunState, snapshot: StateSnapshot) -> Command | None:
        if not self.approvals:
            raise RuntimeError("子任务审批服务未配置")
        command = await self.approvals.request_or_resume(run, snapshot.interrupts)
        if command is None:
            waiting = run.model_copy(deep=True)
            waiting.status = "waiting_approval"
            waiting.workspace.current_action = "等待用户审批工具调用"
            await self.queue.save(run, waiting)
        return command

    async def _invoke(self, run: AgentRunState, agent: CompiledStateGraph, inputs: dict | Command | None) -> bool:
        """持续运行到完成或中断，监控停止请求以取消正在等待的调用。"""
        async def record_handled_error(tool_name: str, error: Exception) -> None:
            await self.errors.record("tool", error, run_id=run.run_id, session_id=run.session_id, tool_name=tool_name)

        token = child_error_handler.set(record_handled_error)
        try:
            invocation = asyncio.create_task(agent.ainvoke(
                inputs, config=run.config, durability="sync",
            ))
        finally:
            child_error_handler.reset(token)
        self.active_runtimes[run.run_id] = AgentRuntime(agent, invocation)
        try:
            while not invocation.done():
                done, _ = await asyncio.wait([invocation], timeout=0.5)
                if done:
                    break
                latest = await self.queue.get(run.run_id)
                if latest is None:
                    return False
                if latest.status == "cancelling":
                    invocation.cancel()
                    await asyncio.gather(invocation, return_exceptions=True)
                    await self._cancel(latest)
                    return False
            await invocation
            return True
        finally:
            self.active_runtimes.pop(run.run_id, None)
            if not invocation.done():
                invocation.cancel()
                await asyncio.gather(invocation, return_exceptions=True)

    async def _save_progress(
        self, current: AgentRunState, snapshot: StateSnapshot, sources: dict[str, FileData],
    ) -> None:
        while True:
            if current is None or current.status in TERMINAL or current.status == "cancelling":
                return
            run = current.model_copy(deep=True)
            workspace = run.workspace
            if current.status == "queued":
                return
            update_workspace(run, snapshot.values, sources)
            if current.status == "paused":
                workspace.current_action = "已挂起"
            elif snapshot.next:
                raise RuntimeError("子任务意外中断")
            else:
                summary = task_summary(snapshot.values)
                run.result = SubagentResult(summary=summary, artifacts=workspace.artifacts)
                run.status = "completed"
                run.finished_at = run.heartbeated
                workspace.progress_summary = summary
                workspace.current_action = "已完成"
            if await self.queue.save(current, run):
                return
            current = await self.queue.get(run.run_id)

    async def deliver(self, run_id: str) -> None:
        """消费已完成通知。主 Agent 与正常聊天在同一把会话锁内串行更新。"""
        run = await self.queue.get(run_id)
        if not run or run.status not in TERMINAL:
            return
        if build_thread_id(run.user_id, run.session_id) != run.thread_id:
            raise ValueError("子任务会话归属无效。")
        async with acquire_session_fence(self.redis, run.thread_id) as fence:
            with fence.guard():
                if await self.redis.client.zscore(EVENTS, run_id) is None:
                    return
                files = {}
                if run.status == "completed":
                    agent = build_child_agent(run, self.model, self.checkpointer)
                    snapshot = await agent.aget_state(run.config)
                    outputs = artifact_files(run, snapshot.values, {})
                    files = {path: outputs[path] for path in run.workspace.artifacts}
                try:
                    message_id = await self.notify_main_agent(run, files)
                except ConversationDeletedError:
                    message_id = None
                await self.queue.acknowledge(run, message_id)
                logger.info("子任务通知已处理 run=%s reply=%s", run_id, message_id)

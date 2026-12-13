"""审批的持久化、用户隔离、一次性决策和子线程恢复。"""

import logging
import re
from typing import Annotated
from uuid import UUID, uuid5

from fastapi import Depends, HTTPException, Request
from langgraph.types import Command, Interrupt
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.Agents.approval_center import approval_args, resume_command
from Core.checkpointer import build_thread_id
from Core.redis import RedisStore
from Core.session_fence import SessionBusyError, SessionFenceUnavailableError, acquire_session_fence
from Core.subagent_queue import SubagentQueue
from Domain.DTO.ApprovalDTO import ApprovalChoice, ApprovalMessage
from Domain.DTO.SubagentDTO import AgentRunState
from Domain.Entity.AgentApproval import AgentApproval
from Mapper.AgentApprovalMapper import AgentApprovalMapper
from Service.SubagentErrorLog import SubagentErrorLog


logger = logging.getLogger(__name__)


def _display_value(value):
    """仅对展示副本隐藏本机路径和敏感参数，实际执行沿用检查点内的原调用。"""
    if isinstance(value, dict):
        return {
            key: "[敏感参数]" if re.search(r"password|token|secret|api[_-]?key|authorization", key, re.I)
            else _display_value(item) for key, item in value.items()
        }
    if isinstance(value, list):
        return [_display_value(item) for item in value]
    if isinstance(value, str) and re.search(r"[A-Za-z]:[\\/]|\\\\|file://|data:\S+;base64,", value, re.I):
        return "[本机路径或内嵌文件已隐藏]"
    return value


def _message(row: AgentApproval) -> ApprovalMessage:
    return ApprovalMessage(
        id=row.id, session_id=row.thread_id.split(":", 1)[1], run_id=row.run_id,
        agent_name=_display_value(row.agent_name), tool_name=row.tool_name,
        tool_args=_display_value(row.tool_args), status=row.status, after_message_id=row.after_message_id,
        created_at=row.created_at, resolved_at=row.resolved_at,
    )


class AgentApprovalService:
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], redis: RedisStore, queue: SubagentQueue,
        *, errors: SubagentErrorLog | None = None,
    ):
        self.sessions = session_factory
        self.redis = redis
        self.queue = queue
        self.errors = errors or SubagentErrorLog()

    async def request_or_resume(self, run: AgentRunState, items: tuple[Interrupt, ...]) -> Command | None:
        """调用方持有子线程租约。事务提交后才允许发布通知或执行工具。"""
        requests = []
        run_id = UUID(run.run_id)
        for item in items:
            name, args = approval_args(item)
            requests.append(AgentApproval(
                id=uuid5(run_id, item.id), user_id=run.user_id, thread_id=run.thread_id,
                run_id=run_id, interrupt_id=item.id, agent_name=run.agent.agent_name,
                tool_name=name, tool_args=args,
            ))
        async with self.sessions() as db, db.begin():
            rows = await AgentApprovalMapper(db).register(requests)
            command = resume_command(items, rows)
        logger.info("子任务审批 run=%s count=%d ready=%s", run_id, len(rows), command is not None)
        return command

    async def list_messages(
        self, user_id: UUID, session_id: str | None, pending_only: bool,
    ) -> list[ApprovalMessage]:
        try:
            thread = build_thread_id(user_id, session_id) if session_id is not None else None
        except ValueError as exc:
            raise HTTPException(422, detail="会话 ID 无效") from exc
        async with self.sessions() as db:
            rows = await AgentApprovalMapper(db).list_messages(user_id, thread, pending_only)
            return [_message(row) for row in rows]

    async def get(self, user_id: UUID, approval_id: UUID) -> ApprovalMessage:
        async with self.sessions() as db:
            row = await AgentApprovalMapper(db).get(user_id, approval_id)
            if row is None:
                raise HTTPException(404, detail="审批消息不存在")
            return _message(row)

    async def decide(self, user_id: UUID, approval_id: UUID, choice: ApprovalChoice) -> ApprovalMessage:
        target = await self.get(user_id, approval_id)
        status = "approved" if choice.decision == "approve" else "rejected"
        if target.status == status:
            return target
        try:
            async with acquire_session_fence(self.redis, f"subagent:{target.run_id}") as fence:
                with fence.guard():
                    run = await self.queue.get(str(target.run_id))
                    async with self.sessions() as db, db.begin():
                        mapper = AgentApprovalMapper(db)
                        row = await mapper.get(user_id, approval_id, lock=True)
                        if row is None:
                            raise HTTPException(404, detail="审批消息不存在")
                        if row.status == status:
                            return _message(row)
                        if (row.status != "pending" or not run or run.status != "waiting_approval"
                                or run.user_id != user_id or run.thread_id != row.thread_id):
                            raise HTTPException(409, detail="审批已处理或任务已停止，请刷新")
                        ready = await mapper.resolve(row, status)
                        if ready:
                            # 在释放租约前预约唤醒。即使事务回滚，Worker 也必须重新读库核对全部决定。
                            queued = run.model_copy(deep=True)
                            queued.status = "queued"
                            queued.workspace.current_action = "等待应用审批结果"
                            if not await self.queue.save(run, queued):
                                raise HTTPException(409, detail="任务状态已改变，请刷新")
                        result = _message(row)
        except SessionBusyError as exc:
            raise HTTPException(409, detail="任务状态更新中，请稍后重试") from exc
        except (SessionFenceUnavailableError, RedisError, SQLAlchemyError) as exc:
            await self.errors.record("approval_decision", exc, run_id=target.run_id, session_id=target.session_id)
            raise HTTPException(503, detail="任务调度暂不可用，请重试") from exc
        logger.info("已提交审批 id=%s status=%s ready=%s", approval_id, status, ready)
        await self._notify(run)
        return result

    async def cancel(self, run: AgentRunState) -> None:
        async with self.sessions() as db, db.begin():
            changed = await AgentApprovalMapper(db).cancel(UUID(run.run_id))
        if changed:
            await self._notify(run)

    async def cancel_thread(self, db: AsyncSession, user_id: UUID, thread_id: str) -> None:
        """删除会话时，等待审批的子任务也要进入清理队列。"""
        run_ids = await AgentApprovalMapper(db).cancel_thread(user_id, thread_id)
        for run_id in run_ids:
            while True:
                run = await self.queue.get(str(run_id))
                if not run or run.user_id != user_id or run.thread_id != thread_id:
                    break
                if run.status not in {"waiting_approval", "running", "paused", "queued"}:
                    break
                stopping = run.model_copy(deep=True)
                stopping.status = "cancelling"
                stopping.workspace.current_action = "会话已删除，清理子任务"
                if await self.queue.save(run, stopping):
                    break

    async def _notify(self, run: AgentRunState) -> None:
        try:
            await self.queue.approval_changed(run)
        except RedisError as error:
            await self.errors.record("approval_notify", error, run_id=run.run_id, session_id=run.session_id)


def get_approval_service(request: Request) -> AgentApprovalService:
    return request.app.state.agent_service.approvals


AgentApprovalServiceDep = Annotated[AgentApprovalService, Depends(get_approval_service)]

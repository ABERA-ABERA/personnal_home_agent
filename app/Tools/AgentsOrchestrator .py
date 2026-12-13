"""主 Agent 用来派发和管理后台 Deep Agents 的工具。"""

from contextlib import contextmanager
from typing import Annotated

from langchain.tools import ToolException, ToolRuntime, tool
from pydantic import Field
from redis.exceptions import RedisError

from app.request_context import AgentContext
from Domain.DTO.SubagentDTO import AgentType
from Service.AgentManager import AgentManager


@contextmanager
def _manager(runtime: ToolRuntime[AgentContext]):
    context = runtime.context
    if not context or not isinstance(context.agent_manager, AgentManager):
        raise ToolException("当前会话没有启用后台子任务。")
    try:
        yield context.agent_manager
    except ValueError as error:
        raise ToolException(str(error)) from error
    except RedisError as error:
        raise ToolException("子任务队列暂时不可用，请稍后再试。") from error


@tool
async def subAgentsAsTool(
    name: str,
    TaskPrompte: str,
    toolsPermission: list[str],
    agentsID: str,
    type: AgentType,
    workspace: Annotated[str, Field(description="允许的虚拟工作区，如 /research，系统按 run_id 创建独立子目录")],
    runtime: ToolRuntime[AgentContext],
) -> dict:
    """异步提交子任务，立即返回 run_id 和排队状态。每个活动子 Agent 使用不同 agentsID。

    TaskPrompte 是完整的独立任务。workspace 中的文本作为输入副本，子任务看到的根目录为 /。
    所有子任务在私有工作区内均可直接使用 ls、read_file、write_file、edit_file、glob、grep。
    toolsPermission 仅需列出额外预授权的工具，如 write_todos。空列表表示仅放行工作区文件工具。
    该类型支持但未预授权的工具逐次向用户申请，仅允许本次调用。普通恢复无法代替用户批准。
    normal_agent 可选 compute、web_search 和知识库工具，browser_agent 可选 web_search，
    search_agent 可选 web_search、rag_search、rag_search_by_payload、rag_search_by_time_range。
    完成后主 Agent 会收到总结和实际产物路径，自动向当前会话追加回复。
    """
    with _manager(runtime) as manager:
        messages = runtime.state.get("messages", [])
        call_id = runtime.tool_call_id
        if messages and call_id:
            call_id = f"{messages[-1].id}:{call_id}"
        run = await manager.submit(
            runtime.context, name=name, prompt=TaskPrompte, permissions=toolsPermission,
            agent_id=agentsID, agent_type=type, workspace=workspace, call_id=call_id,
            files=runtime.state.get("files", {}),
        )
    return run.report()


@tool
async def listRuningSubagents(runtime: ToolRuntime[AgentContext]) -> list[dict]:
    """列出当前会话的排队、执行、等待审批、挂起和清理中的子任务及其 run_id。"""
    with _manager(runtime) as manager:
        runs = await manager.queue.active(runtime.context.thread_id)
    return [run.report() for run in runs]


@tool
async def stopRuningSubagents(run_id: str, runtime: ToolRuntime[AgentContext]) -> dict:
    """停止指定活动子任务并清空该任务的虚拟产物。cancelling 表示正在清理。"""
    with _manager(runtime) as manager:
        run = await manager.control(runtime.context, run_id, "stop")
    return run.report()


@tool
async def hangOffSubagents(run_id: str, runtime: ToolRuntime[AgentContext], resume: bool = False) -> dict:
    """在当前步骤后挂起子任务，传 resume=true 从检查点继续执行。"""
    with _manager(runtime) as manager:
        run = await manager.control(runtime.context, run_id, "resume" if resume else "pause")
    return run.report()


@tool
async def getTheschedule(run_id: str, runtime: ToolRuntime[AgentContext]) -> dict:
    """按 run_id 查看当前会话子任务的进度、待办、总结及虚拟文件路径。"""
    with _manager(runtime) as manager:
        run = await manager.get(runtime.context, run_id)
    return run.report()


subagent_tools = [
    subAgentsAsTool, listRuningSubagents, stopRuningSubagents, hangOffSubagents, getTheschedule,
]

for subagent_tool in subagent_tools:
    subagent_tool.handle_tool_error = True

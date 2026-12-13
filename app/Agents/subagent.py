"""各子任务复用主模型，独享 LangGraph 线程与 StateBackend。"""

import re
from datetime import UTC, datetime
from typing import Any

from deepagents import FilesystemMiddleware, create_deep_agent
from deepagents.backends import StateBackend
from deepagents.backends.protocol import FileData
from deepagents.backends.utils import file_data_to_string
from langchain.agents.middleware import AgentMiddleware, AgentState, TodoListMiddleware, hook_config
from deepagents.middleware.summarization import create_summarization_tool_middleware
from langchain.agents.structured_output import ToolStrategy
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import interrupt
from typing_extensions import NotRequired, TypedDict

from app.Agents.approval_center import approval_middleware
from app.Harness.model_fallback_harness_middleware import configured_fallback_middleware
from app.RAG.DataSaver import RAG_Tools
from app.Tools.Mytools import compute, web_search
from Core.subagent_errors import report_child_error
from Core.subagent_queue import SubagentQueue
from Domain.DTO.SubagentDTO import AgentRunState


_EXTRA_TOOLS = {item.name: item for item in (compute, web_search, *RAG_Tools)}
_WORKSPACE_TOOLS = ("ls", "read_file", "write_file", "edit_file", "glob", "grep")
_TASK_DIRECTORY = re.compile(r"/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/")
ToolpermissionDict = {
    "normal_agent": frozenset(_EXTRA_TOOLS),
    "normal_subAgents": frozenset(_EXTRA_TOOLS),
    "browser_agent": frozenset({"web_search"}),
    "search_agent": frozenset({"web_search", *(item.name for item in RAG_Tools)}),
}
SUBAGENT_PROMPT = (
    "只执行收到的子任务。虚拟根目录 / 是本次任务的私有工作区，包含主助手授权目录中的输入文件。"
    "将产物写到该目录中，使用绝对虚拟路径。用 write_todos 维护多步任务进展。"
    "工作区内的文件操作可直接执行。其他未预授权的工具会由系统逐次向用户询问。拒绝后改用其他方法或说明限制，不重复申请同一操作。"
    "完成时调用 TaskSummary，简要说明结果与限制，系统会从实际文件生成产物清单。"
)


class TaskSummary(TypedDict):
    """本次子任务的结论和完成情况。"""

    summary: str


class _ChildPermissions(AgentMiddleware):
    """硬性限制当前类型可用的工具，审批不能绕过该限制。"""

    def __init__(self, allowed: set[str]):
        self.allowed = {*allowed, "TaskSummary"}

    async def awrap_model_call(self, request, handler):
        # 重试只允许提交总结，TaskSummary 由 ToolStrategy 在绑定模型时添加。
        if request.state.get("summary_retries"):
            return await handler(request.override(tools=[]))
        tools = [item for item in request.tools if item.name in self.allowed]
        return await handler(request.override(tools=tools))

    async def awrap_tool_call(self, request, handler):
        call = request.tool_call
        if call["name"] not in self.allowed:
            return ToolMessage(
                content="该工具未获授权。", name=call["name"], tool_call_id=call["id"], status="error",
            )
        result = await handler(request)
        if (isinstance(result, ToolMessage) and result.status == "error"
                and result.additional_kwargs.get("lc_source") != "hitl_interrupt_decision"):
            await report_child_error(call["name"], RuntimeError(result.text))
        return result


def _available_tools(agent_type: str) -> set[str]:
    return {*ToolpermissionDict[agent_type], *_WORKSPACE_TOOLS, "write_todos"}


def allowed_tools(agent_type: str, requested: list[str]) -> list[str]:
    """私有工作区内的文件工具默认放行，其他工具按主 Agent 的授权判断。"""
    permissions = set(requested)
    denied = permissions.difference(_available_tools(agent_type))
    if denied:
        raise ValueError("不支持或未授权的子任务工具：" + ", ".join(sorted(denied)))
    return sorted(permissions.union(_WORKSPACE_TOOLS))


def virtual_path(path: str) -> str:
    """拒绝宿主路径和会跨目录的片段，统一虚拟路径前缀。"""
    path = path.strip()
    parts = path.strip("/").split("/")
    if (
        path.startswith("//") or len(path) > 512 or any(c in path for c in ("\\", ":", "\x00", "\n", "\r"))
        or any(part in {"", ".", "..", "~"} for part in parts)
    ):
        raise ValueError("请使用虚拟工作区内的目录或文件名，例如 /reports。")
    return "/" + "/".join(parts)


def workspace_inputs(directory: str, files: dict[str, FileData]) -> dict[str, FileData]:
    """仅复制授权目录中的文本。其他任务的 UUID 目录需要主 Agent 单独授权。"""
    inputs = {}
    for path, data in files.items():
        if not path.startswith(directory + "/") or data.get("encoding") == "base64":
            continue
        relative = virtual_path(path[len(directory):])
        if not _TASK_DIRECTORY.search(relative):
            inputs[relative] = {**data, "content": file_data_to_string(data)}
    return inputs


def artifact_files(
    run: AgentRunState, values: dict, inputs: dict[str, FileData],
) -> dict[str, FileData]:
    """只将当前线程实际生成的文本映射到主 Agent 授权的任务目录。"""
    files = {}
    for filename, data in values.get("files", {}).items():
        if data.get("encoding") == "base64":
            raise ValueError("子任务产物仅支持文本。")
        if data == inputs.get(filename):
            continue
        destination = run.workspace.workspace_path + virtual_path(filename)
        files[destination] = {**data, "content": file_data_to_string(data)}
    return files


PAUSE = "subagent_pause"
MAX_STEPS = 60


def update_workspace(run: AgentRunState, state: dict, sources: dict[str, FileData]) -> None:
    workspace = run.workspace
    workspace.last_activity_at = run.heartbeated = datetime.now(UTC)
    workspace.todo_list = [
        f"{item['status']} {item['content']}" for item in state.get("todos", [])
    ]
    workspace.artifacts = sorted(artifact_files(run, state, sources))
    workspace.progress_summary = f"已执行 {run.step_count} 步，生成 {len(workspace.artifacts)} 个文件"


class SupervisorState(AgentState):
    summary_retries: NotRequired[int]
    summary_fallback: NotRequired[str]


def task_summary(state: dict) -> str:
    response = state.get("structured_response")
    summary = response.get("summary") if isinstance(response, dict) else None
    if isinstance(summary, str) and summary.strip():
        return summary.strip()
    messages = state.get("messages", [])
    last = messages[-1] if messages else None
    text = last.text.strip() if isinstance(last, AIMessage) and not last.tool_calls else ""
    text = text or state.get("summary_fallback", "")
    if not text:
        raise ValueError("子任务结束时缺少 TaskSummary 和有效的最终回答")
    return text[:4000]


class SubagentSupervisor(AgentMiddleware[SupervisorState, None]):
    """在独立的图节点检查控制命令，恢复时不会重放前一个模型或工具节点。"""

    state_schema = SupervisorState

    def __init__(self, run_id: str, queue: SubagentQueue | None, sources: dict[str, FileData]):
        self.run_id = run_id
        self.queue = queue
        self.sources = sources

    async def abefore_model(self, state, runtime):
        await self._check(state, runtime, "调用模型")

    @hook_config(can_jump_to=["model", "end"])
    async def aafter_model(self, state, runtime):
        retries = state.get("summary_retries", 0)
        last = state["messages"][-1]
        pending = state.get("structured_response") is None and getattr(last, "tool_calls", [])
        if pending and not retries:
            await self._check(state, runtime, "调用工具")
            return None

        remaining = await self._check(state, runtime, None)
        if state.get("structured_response") is not None:
            return None
        if retries and (pending or not isinstance(last, AIMessage)):
            # 重试阶段模型若返回其他工具调用，直接使用已保存的正文。
            return {"jump_to": "end"}
        if not isinstance(last, AIMessage):
            return None
        text = last.text.strip() or state.get("summary_fallback", "")
        if not text or retries >= 2 or not remaining:
            return None
        return {
            "summary_retries": retries + 1,
            "summary_fallback": text[:4000],
            "messages": [HumanMessage(content=(
                "任务已完成。请仅调用 TaskSummary，将刚才的最终回答整理到 summary 字段，"
                "保留结论和限制，不超过 4000 字。不要重复执行任务。"
            ))],
            "jump_to": "model",
        }

    async def _check(self, state, runtime, action: str | None) -> bool:
        if self.queue is None:
            return True
        while True:
            current = await self.queue.get(self.run_id)
            if current is None or current.status != "running":
                interrupt({"type": PAUSE, "run_id": self.run_id})
                return True
            if action is None:
                return current.step_count < MAX_STEPS
            # 同一监管节点重试只预留一次步数，多个并行工具合计一步。
            checkpoint = runtime.execution_info.checkpoint_id
            if checkpoint == current.workspace.checkpoint_id:
                return True
            if current.step_count >= MAX_STEPS:
                raise RuntimeError("子任务超过执行步数限制")
            run = current.model_copy(deep=True)
            run.step_count += 1
            run.workspace.checkpoint_id = checkpoint
            update_workspace(run, state, self.sources)
            run.workspace.current_action = action
            if await self.queue.save(current, run):
                return True


def build_child_agent(
    run: AgentRunState, model: BaseChatModel, checkpointer: BaseCheckpointSaver,
    *, queue: SubagentQueue | None = None, sources: dict[str, FileData] | None = None,
):
    permissions = allowed_tools(run.agent.type, run.agent.allowed_tools)
    available = _available_tools(run.agent.type)
    backend = StateBackend()
    summarization_tool_mw = create_summarization_tool_middleware(
    #TODO 暂时先用这个模型之后替换
    model=model,
    backend=backend,
     # 专门用于生成摘要的轻量模型（也可传入 ChatModel 实例）
    # 可选：指定压缩后保留最近几条消息或 Token 预算
    )
    # Middleware augments the agent state with its own schema at runtime.
    middleware: list[AgentMiddleware[Any, Any, Any]] = [
        FilesystemMiddleware(backend=backend, tools=list(_WORKSPACE_TOOLS)),
        TodoListMiddleware(),
        SubagentSupervisor(run.run_id, queue, sources or {}),
        _ChildPermissions(available),
        *configured_fallback_middleware(),
        *approval_middleware(available, permissions),

        summarization_tool_mw
    ]
    
    return create_deep_agent(
        model=model,
        tools=[item for name, item in _EXTRA_TOOLS.items() if name in available],
        system_prompt=run.agent.system_prompt + "已预授权的工具为 " + ("、".join(permissions) or "无"),
        backend=backend,
        middleware=middleware,
        response_format=ToolStrategy(TaskSummary),
        checkpointer=checkpointer,
    )

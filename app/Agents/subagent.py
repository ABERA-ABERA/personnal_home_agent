"""各子任务复用主模型，独享 LangGraph 线程与 StateBackend。"""

import re

from deepagents import FilesystemMiddleware, create_deep_agent
from deepagents.backends import StateBackend
from deepagents.backends.protocol import FileData
from deepagents.backends.utils import file_data_to_string
from langchain.agents.middleware import AgentMiddleware, TodoListMiddleware
from langchain.agents.structured_output import ToolStrategy
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from typing_extensions import TypedDict

from app.RAG.DataSaver import RAG_Tools
from app.Tools.Mytools import compute, web_search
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
    "完成时调用 TaskSummary，简要说明结果与限制，系统会从实际文件生成产物清单。"
)


class TaskSummary(TypedDict):
    """本次子任务的结论和完成情况。"""

    summary: str


class _ChildPermissions(AgentMiddleware):
    """Deep Agents 会自动提供 task，子任务只能使用本次授权的工具。"""

    def __init__(self, allowed: list[str]):
        self.allowed = {*allowed, "write_todos", "TaskSummary"}

    async def awrap_model_call(self, request, handler):
        tools = [item for item in request.tools if item.name in self.allowed]
        return await handler(request.override(tools=tools))

    async def awrap_tool_call(self, request, handler):
        call = request.tool_call
        if call["name"] not in self.allowed:
            return ToolMessage(
                content="该工具未获授权。", name=call["name"], tool_call_id=call["id"], status="error",
            )
        return await handler(request)


def allowed_tools(agent_type: str, requested: list[str]) -> list[str]:
    permissions = set(requested)
    denied = permissions.difference(ToolpermissionDict[agent_type], _WORKSPACE_TOOLS, {"write_todos"})
    if denied:
        raise ValueError("不支持或未授权的子任务工具：" + ", ".join(sorted(denied)))
    workspace = permissions.intersection(_WORKSPACE_TOOLS)
    if not workspace:
        permissions.update(_WORKSPACE_TOOLS)
    permissions.add("read_file")
    return sorted(permissions)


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


def build_child_agent(run: AgentRunState, model: BaseChatModel, checkpointer: BaseCheckpointSaver):
    permissions = run.agent.allowed_tools
    backend = StateBackend()
    return create_deep_agent(
        model=model,
        tools=[_EXTRA_TOOLS[name] for name in permissions if name in _EXTRA_TOOLS],
        system_prompt=run.agent.system_prompt,
        backend=backend,
        middleware=[
            FilesystemMiddleware(
                backend=backend, tools=[name for name in _WORKSPACE_TOOLS if name in permissions],
            ),
            TodoListMiddleware(),
            _ChildPermissions(permissions),
        ],
        response_format=ToolStrategy(TaskSummary),
        checkpointer=checkpointer,
    )

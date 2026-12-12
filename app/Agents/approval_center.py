"""子 Agent 的工具审批策略。批准只用于当前 LangGraph interrupt。"""

from langchain.agents.middleware import HumanInTheLoopMiddleware
from langgraph.types import Command, Interrupt

from Domain.Entity.AgentApproval import AgentApproval


def approval_middleware(available: set[str], granted: list[str]) -> list[HumanInTheLoopMiddleware]:
    ask = available.difference(granted)
    if not ask:
        return []
    return [HumanInTheLoopMiddleware(
        interrupt_mode="per_call",
        interrupt_on={name: {"allowed_decisions": ["approve", "reject"]} for name in sorted(ask)},
        description_prefix="子任务申请本次使用工具",
    )]


def approval_args(item: Interrupt) -> tuple[str, dict]:
    value = item.value
    if not isinstance(value, dict) or value.get("type") != "tool_approval":
        raise ValueError("无法识别的子任务中断")
    return value["name"], value["args"]


def resume_command(items: tuple[Interrupt, ...], rows: list[AgentApproval]) -> Command | None:
    """并行工具各自审批，等本批全部决定后一起恢复，避免重放其他调用。"""
    records = {row.interrupt_id: row for row in rows}
    decisions = {}
    for item in items:
        row = records[item.id]
        if (row.tool_name, row.tool_args) != approval_args(item):
            raise ValueError("审批内容与当前工具调用不一致")
        if row.status == "pending":
            return None
        if row.status not in {"approved", "rejected"}:
            raise ValueError("该审批已失效")
        decisions[item.id] = {"type": "approve" if row.status == "approved" else "reject"}
    return Command(resume=decisions)

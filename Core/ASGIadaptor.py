"""流式事件的输出协议适配。

业务代码内部使用 type、data 和可选 id。前端协议需要调整时，
集中修改这里的映射与编码，避免修改 Agent 和队列逻辑。
"""

import json
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from typing import Any


def map_event(event: Mapping[str, Any]) -> dict[str, Any]:
    """将业务事件映射为前端事件，当前保留全部字段。"""
    return dict(event)


async def sse_frames(events: AsyncIterator[Mapping[str, Any] | None]) -> AsyncGenerator[str, None]:
    """把事件转换为 SSE 帧；None 表示发送保活注释。"""
    async for event in events:
        if event is None:
            yield ": keepalive\n\n"
            continue
        mapped = map_event(event)
        data = json.dumps(mapped["data"], ensure_ascii=False)
        event_id = f'id: {mapped["id"]}\n' if "id" in mapped else ""
        yield f'{event_id}event: {mapped["type"]}\ndata: {data}\n\n'

# Agent 接口分层验证

## 调用链

`main.py` 注册 `agentController` 并在应用启动时创建 `AgentService`。Controller 保留 SSE、审批恢复及 WebSocket 的路由和事件格式。Service 调用 `app/mainAgentbuilder.py`，负责检查会话、调用 Agent、处理审批和保存对话。

同一用户会话的三个入口共用 Redis `session_fence`。长连接期间续期，流完成、中断或断线时释放。会话已被占用时，SSE 在发送响应头前返回 409，WebSocket 的关闭码为 4409。

## 验证结果

| 验证 | 结果 |
| --- | --- |
| Agent 路由回归 | 6 个通过。覆盖 SSE、WebSocket、审批中断与恢复、最终回复落库、断线和并发请求、租约丢失 |
| 会话回归 | 16 个通过，包含已删除会话无法启动 Agent 或恢复审批 |
| 本地 Redis | 两个客户端竞争同一临时键，续期跨过初始有效期，释放后可重新获取 |
| 路由注册 | 主应用 OpenAPI 包含两个 SSE HTTP 路由 |

路由回归使用模拟 Agent，未发起模型请求。[Agent 用例日志](../test_file/test_agent_routes.log) · [会话用例日志](../test_file/test_conversations.log)

```powershell
uv --no-cache run --no-sync python -X utf8 -m unittest discover -s tests -p test_agent_routes.py -v
uv --no-cache run --no-sync python -X utf8 -m unittest discover -s tests -p test_conversations.py -v
```

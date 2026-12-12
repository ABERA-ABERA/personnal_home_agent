# 子 Agent 审批接口与验证记录

2026-12-12（Asia/Shanghai）。本次只交付后端。

## 部署与权限

先由有建表权限的业务库所有者执行 `Core/migrations/003_agent_approval.sql`，确认应用账号对新表有 SELECT、INSERT、UPDATE 权限。脚本只新增业务表 `public.t_agent_approval` 和索引，不修改 LangGraph 内部表。受限的项目管理账号不能建表。本次未在真实库执行迁移。

主 Agent 保持原有工具权限。新派发的子任务以 `toolsPermission` 作为显式预授权清单。`workspace` 仅指定虚拟目录范围。空清单下，计算、网络搜索、知识库检索、文件和待办工具在所属类型允许的范围内逐次申请。系统用于提交结构化总结的 `TaskSummary` 不参与审批。当前类型不可用的工具、宿主 Shell 和递归委派不会因审批获得权限。

## HTTP 和 SSE

以下请求均使用当前用户的 Bearer Token。请求体不能指定用户、工具或替换参数。

| 请求 | 用途 |
| --- | --- |
| `GET /chat/approvals` | 查询当前用户跨会话的全部待审批消息 |
| `GET /chat/approvals?session_id=first&pending_only=false` | 查询会话的全部审批，包含已处理记录 |
| `GET /chat/approvals/{approval_id}` | 查询一条消息 |
| `POST /chat/approvals/{approval_id}/decision` | 提交 `{"decision":"approve"}` 或 `{"decision":"reject"}` |
| `GET /chat/notifications` | 监听 `approval_changed` 和原有 `subagent_reply`，支持 `Last-Event-ID` |

审批响应示例（模拟数据）

```json
{
  "type": "tool_approval",
  "id": "af4a2e6d-44e2-5eb8-b7e6-d4186604ae47",
  "session_id": "first",
  "run_id": "afaf8c85-bbef-5467-b78e-d8375b0aedcb",
  "agent_name": "计算助手",
  "tool_name": "compute",
  "tool_args": {"query": "6*7"},
  "after_message_id": "f87485af-40f6-4a0e-a820-8ec621a13b25",
  "status": "pending",
  "created_at": "2026-12-12T15:40:00Z",
  "resolved_at": null,
  "choices": ["approve", "reject"]
}
```

- `after_message_id` 指向发起审批时原会话最后一条聊天消息，允许为空。审批单独存储，不会把审批 JSON 写进模型上下文。状态为 `approved`、`rejected`、`cancelled` 时 `choices` 为空。
- 初次连接收到 `ready`、重新登录、网络恢复或收到 `approval_changed` 时，调用查询接口同步。通知只含 `session_id`、`run_id`，通知流过期不影响从数据库查找审批。
- 同一决定重复提交返回既有结果。冲突或任务状态已变化返回 409，重新查询后处理。其他用户的审批和已删除会话返回 404。额外字段、无效决定返回 422。
- 并行工具调用各有一条记录。同批决定全部到齐后，Worker 从检查点读取中断，核对工具名与参数，按各中断的决定恢复。拒绝只跳过该次调用。等待期间子任务从执行队列移除，主会话继续聊天。
- 多个进程应共用 PostgreSQL 业务库、LangGraph 检查点和 Redis 任务队列。客户端掉线期间审批仍保存在业务表。若 Redis 任务数据本身丢失，仅有审批记录无法重建运行实例。

## 离线测试

```powershell
uv run pytest -v --log-cli-level=INFO tests/test_approvals.py
```

9 项专项测试通过。采用真实 LangChain Deep Agents 图、脚本模型、共享 InMemorySaver、SQLite 和 fakeredis。验证了重新创建服务后查询与审批、主会话独立运行、预授权、文件隔离、并行审批、同工具重复申请、越权防护、停止与删除、存储失败和调度冲突。已检查 FastAPI OpenAPI 路由及 PostgreSQL 方言生成的表结构和查询。未连接真实 Redis、PostgreSQL 或在线模型。

回归范围还包括聊天路由、工具、会话和子任务，共 49 项测试、8 个子用例通过。原有依赖本地 Redis 的路由测试接入临时 fakeredis TCP 服务。

关键 logging 记录节选

```text
INFO 子任务审批 run=afaf8c85-bbef-5467-b78e-d8375b0aedcb count=1 ready=False
INFO 已提交审批 id=af4a2e6d-44e2-5eb8-b7e6-d4186604ae47 status=approved ready=True
INFO 子任务审批 run=afaf8c85-bbef-5467-b78e-d8375b0aedcb count=1 ready=True
INFO 子任务等待时主 Agent 免审批执行同一工具，子任务完成后原会话追加复核回复
INFO 队列状态竞争时数据库决定回滚，原请求仍可处理
INFO 授权目录与工具权限独立，审批前无文件产物
```

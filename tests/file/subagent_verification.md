# 后台 Deep Agents 验证记录

2026-12-12（Asia/Shanghai）

## 调用约定

主 Agent 通过 `app/Tools/AgentsOrchestrator .py` 注册的五个工具管理当前会话的任务。文件名保留了扩展名前的空格。

| 工具 | 行为 |
| --- | --- |
| `subAgentsAsTool` | 提交 `name`、`TaskPrompte`、`toolsPermission`、`agentsID`、`type`、`workspace`，立即返回 `queued`、`run_id` 和虚拟目录。同一工具调用重放时复用任务。 |
| `listRuningSubagents` | 列出当前会话仍在排队、执行、挂起、清理的任务。 |
| `getTheschedule` | 用 `run_id` 查看状态、步骤数、待办和产物。成功后从 `result.summary` 和 `result.artifacts` 取结果。 |
| `hangOffSubagents` | 当前步骤完成后挂起。给同一个 `run_id` 传 `resume=true` 从检查点继续。 |
| `stopRuningSubagents` | 活动任务先进入 `cancelling`，清空该任务的子线程和暂存输入后进入 `cancelled`。已完成的任务不会被此工具删除。 |

`workspace=/reports` 时，授权目录中的文本被复制到独立的 `StateBackend`。默认跳过二进制文件和其他任务的 UUID 子目录。子 Agent 写入的 `/notes/doc.md` 会在主 Agent 的虚拟目录中映射为 `/reports/<run_id>/notes/doc.md`。只发布实际新建或修改的文本，原文件保持不变。

`create_deep_agent` 复用主模型。默认仅使用虚拟文件和待办工具，额外工具按类型授权。`browser_agent` 目前支持已有的 `web_search`。子任务没有宿主 shell 和递归委派权限。

## 任务完成后

- 每个后端进程启动 4 个执行协程和 1 个完成通知监听器。同一会话的每个 `agentsID` 限 1 个活动任务。工作进程退出后，未确认的任务可以重新领取。任务和主会话分别用各自的 `session_fence` 串行写入。
- Redis 保存任务状态和通知。跨进程恢复需要各实例共用 LangGraph 检查点。主会话繁忙或有待处理审批时推迟复核。主模型可只读查看产物，复核后在原会话追加助手消息。重投使用同一消息 ID 去重。
- 历史提交后才通过独立的 `GET /chat/notifications` 推送。请求使用 Bearer 鉴权，首次返回 `ready`，后续 `subagent_reply` 只携带 `session_id` 和 `message_id`。断线后通过 `Last-Event-ID` 续读。页面自动更新当前会话，其他会话标记“新回复”。
- Redis 中已确认的任务记录保留 7 天，每个用户的通知流约保留最近 1,000 条，最后一次写入后 7 天过期。历史消息独立保存在业务表中。

## 离线验证

在项目根目录运行以下命令可复现专项测试，无需本机 Redis、PostgreSQL 或真实模型密钥。

```powershell
uv run pytest -v --log-cli-level=INFO tests/test_subagents.py tests/test_conversations.py::ConversationMutationTests::test_subagent_reply_is_saved_once_and_streamed_to_its_owner
```

| 验证范围 | 结果 |
| --- | --- |
| 子任务及原会话追加回复 | 10 项通过。使用真实 Deep Agents 图、脚本模型、InMemorySaver、fakeredis 和 SQLite。覆盖挂起恢复、停止清理、权限、实例交接、关闭监听器、确认超时重投、已删除会话和 SSE 鉴权。 |
| 路由、会话、子任务和工具测试 | 在临时 `fakeredis.TcpFakeServer` 上运行 `test_agent_routes.py`、`test_conversations.py`、`test_subagents.py`、`test_tools.py`，40 项测试及 8 个子用例通过。 |
| 双进程测试 | 提交进程断开 SSE，另一进程领取任务、写文件、检查结果并确认，提交进程用旧游标读到对应消息。修复监听器退出竞态后连续 3 次通过。 |
| 页面和构建 | Chrome 中原会话无需刷新便追加一条回复。分片、心跳、半帧断线、重复事件与重连检查通过。`npm.cmd run build` 通过，Vite 提示第三方注释和产物体积。 |
| 环境 | `uv sync --locked --offline --check` 确认锁文件和环境一致，`uv pip check` 未发现依赖冲突。 |

关键判断由 `logging` 记录，以下摘录仅保留与验证有关的字段。

```text
INFO 工具立即返回排队状态 run=57a3e7c4-d7fa-573a-a683-82171068d288
INFO 主会话解锁后通知一次，产物=['/reports/57a3e7c4-d7fa-573a-a683-82171068d288/notes/doc.md']
INFO 跨实例恢复 run=9d3c1dc9-755d-5896-87c9-27e8400194b3 写入工具执行次数=1
INFO 已停止运行中的子任务 run=be7db15a-de84-5436-81a3-e3e9e9a7a217，子线程已清空
INFO 原会话仅有一条主 Agent 复核回复，通知已按用户隔离
```

本次仅做离线验证。跨进程测试覆盖队列、文件结果回传和通知续读。检查点恢复通过多实例共享内存检查点验证。未连接生产 Redis、PostgreSQL、RabbitMQ 或在线模型。

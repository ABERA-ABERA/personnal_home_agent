# 普通 SSE 聊天队列验证

`GET /chat/stream/{streamid}` 对问题去除首尾空白，按用户 ID、会话 ID 和问题计算 SHA-256。任务在运行期间可以复用，终止后 60 秒内重复请求仍读取同一个任务的事件。历史会话和用户消息先提交到 PostgreSQL，随后发布任务，其中包含任务 ID、会话 ID、完整 thread ID 和已提交的消息 ID。

RabbitMQ 交换机为 `ex.personal_agent.agent_events`，队列为 `q_personal_agent_agent_events`，路由键为 `agent.chat.task`。监听器持有会话租约，执行 Agent，把原有事件逐条写入对应的 Redis Stream。生成完成时先提交最终回复，再写入 `done`。审批中断时写入 `interrupt` 并结束这次任务。SSE 从流起点阻塞读取，空闲每 15 秒发送 `: keepalive` 注释。浏览器断开后，RabbitMQ 消费者仍可完成任务。

Redis Stream 在运行期间使用一小时的清理超时。写入 `done`、`interrupt` 或 `error` 时，Redis 在同一次操作中将 Stream 的 TTL 重置为 300 秒。重读事件和迟到的写入都不会延长这段保留时间。去重键在终止后保留 60 秒，任务状态单独保留一小时，用来识别之后的重复投递。

单次 `XREAD` 超出等待时间时，SSE 发送保活注释并从同一个游标继续读取。总空闲超时仍为 10 分钟。模型连接失败会单独输出网络或代理错误提示。

普通对话的 SSE 数据帧包含 `id: <task UUID>:<Redis 毫秒时间>-<序号>`，心跳仍为注释。重连时访问原会话路径，将最后处理过的完整 ID 放入 `Last-Event-ID` 请求头，或放入 `lastRun` 查询参数。重连可以省略 `question`，读取从该 ID 之后开始。已读到终止事件时返回空流。任务归属校验失败返回 404，有效任务的事件已过期返回 410。续读与 60 秒的提交去重窗口独立。

RabbitMQ 地址取 `RABBITMQ_URL` 或 `config.yaml` 的 `rabbitmq.url`，默认使用本机 5672。数据库提交和 MQ 发布分属两个系统。首次发布出现连接、超时或 AMQP 错误时，分别等待 1、2、4 秒重试，沿用原任务 ID。三次重试全部失败时接口返回 503，已提交的用户消息保留，60 秒内重复请求读取原任务的错误事件。若进程在提交后、发布前退出，当前没有数据库 outbox 补发。

| 验证 | 结果 |
| --- | --- |
| Agent 路由与 MQ 发布回归 | 覆盖 Redis Stream 单次读取超时、幂等、断线、保活、发布失败退避、审批和 WebSocket |
| 会话回归 | 16 个通过 |
| RabbitMQ 实际连接 | 本地 RabbitMQ 临时隔离拓扑验证了发布确认、路由和监听器反序列化 |

[Agent 测试日志](../test_file/test_agent_routes.log) · [会话测试日志](../test_file/test_conversations.log)

```powershell
uv --no-cache run --no-sync python -X utf8 -m unittest discover -s tests -p test_agent_routes.py -v
uv --no-cache run --no-sync python -X utf8 -m unittest discover -s tests -p test_conversations.py -v
```

# 会话分表验证

## 接口

| 请求 | 预期 |
| --- | --- |
| `GET /conversations` | 直接查 `t_agent_session`，置顶优先，同组按更新时间倒序 |
| `PATCH /conversations/{session_id}/pin` | 提交 `{"is_pinned": true}` 或 `false`，成功返回 204 |
| `PATCH /conversations/{session_id}/title` | 提交 `{"title": "新名称"}`，标题去掉首尾空白后须为 1 到 80 字，成功返回 204 |
| `DELETE /conversations/{session_id}` | 在同一个事务里软删除会话和消息，成功返回 204 |

变更接口使用 JWT 确定用户。不存在、已删除或属于其他用户的会话均返回 404。`t_agent_session.first_user_question` 保留首条用户消息原文，改名只更新显示标题。`t_chat_message` 及消息响应已移除 `is_pinned`。

## 单元测试

```powershell
uv --no-cache run --no-sync python -X utf8 -m unittest discover -s tests -p test_conversations.py -v
```

16 个用例全部通过。覆盖会话列表只读摘要表、首问只记录一次、改名和置顶、软删除、跨用户访问、无效凭证与无效请求参数。测试使用真实 JWT 鉴权逻辑和内存数据库。每个用例的输入、输出及关键判断见 [test_conversations.log](../test_file/test_conversations.log)。

## PostgreSQL 验证

迁移脚本 [002_split_agent_sessions.sql](../../Core/migrations/002_split_agent_sessions.sql) 已应用于本地 `Personal_Agent`。原表的 14 条消息完整保留，并回填 2 条会话摘要。已核验首问、置顶状态、组合外键和列表索引，消息表的置顶列已移除。

使用回滚事务验证了新会话写入、消息序号分配、置顶、改名、关联软删除及阻止向已删除会话追加消息。验证结束后确认临时会话不存在。

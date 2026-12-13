# PostgreSQL 数据库初始化与权限校验记录

2026-12-13（Asia/Shanghai）。

## 创建的数据库与表结构

1. **主业务数据库 `Personal_Agent`**
   - 用户表：`public."User"`（对应 [User.py](file:///f:/5.develop/1.python/personal_agent/personnal_home_agent/Domain/Entity/User.py)）
   - 会话与消息表：`public.t_agent_session`、`public.t_chat_message`，以及触发器 `trg_conversation_message_session_seq`（按 [001_create_conversation_message.sql](file:///f:/5.develop/1.python/personal_agent/personnal_home_agent/Core/migrations/001_create_conversation_message.sql) 与 [002_split_agent_sessions.sql](file:///f:/5.develop/1.python/personal_agent/personnal_home_agent/Core/migrations/002_split_agent_sessions.sql) 顺序执行）
   - 子 Agent 审批表：`public.t_agent_approval` 及索引 `ix_approval_owner_status`、`ix_approval_thread`（按 [003_agent_approval.sql](file:///f:/5.develop/1.python/personal_agent/personnal_home_agent/Core/migrations/003_agent_approval.sql) 执行）
   - LangGraph 检查点表：`checkpoints`、`checkpoint_blobs`、`checkpoint_writes`、`checkpoint_migrations`（通过 `AsyncPostgresSaver.setup()` 初始化）

2. **长期记忆数据库 `agent_memory`**
   - 长期记忆表：`public.agent_long_term_memory`（`embedding` 维度约束为 `.env` 中的 `MEMORY_EMBEDDING_DIMENSIONS=512`，对应 [postgreSqlOperation.py](file:///f:/5.develop/1.python/personal_agent/personnal_home_agent/app/Tools/postgreSqlOperation.py)）
   - 索引：`agent_memory_user_session_recent_idx`、`agent_memory_terms_idx`（GIN）

## 账号与权限校验

- **PostgreSQL 受限项目管理账号**：`personal_agent_admin`（依据 `.env` 的 `PERSONAL_AGENT_ADMIN_USER` 与 `PERSONAL_AGENT_ADMIN_PASSWORD` 创建并授予 `Personal_Agent` 与 `agent_memory` 两库 `public` 模式下表及序列的读写权限及默认权限；`NOSUPERUSER NOCREATEDB NOCREATEROLE`）。
- **应用层初始用户账号**（用于 `POST /users/login` / 前端登录）：已使用 `personal_agent_admin` 写入 `public."User"`，记录 `id=01930305-341b-4907-a132-8147baf7eeb4`、`nickname=管理员`、`email=admin@local.dev`、`phone=13800000000`、`is_banned=False`（密码通过 `Core.security.hash_password` 加密存库）。

## 关键 logging 记录节选

```text
2026-12-13 16:41:04,398 INFO 已创建数据库: Personal_Agent
2026-12-13 16:41:04,442 INFO 已创建数据库: agent_memory
2026-12-13 16:41:04,468 INFO 已确认业务表 public."User"
2026-12-13 16:41:04,495 INFO 已执行迁移 001_create_conversation_message.sql
2026-12-13 16:41:04,512 INFO 已执行迁移 002_split_agent_sessions.sql
2026-12-13 16:41:04,529 INFO 已执行迁移 003_agent_approval.sql
2026-12-13 16:41:04,623 INFO 已完成 LangGraph AsyncPostgresSaver.setup() 表初始化
2026-12-13 16:41:04,661 INFO 已初始化长期记忆库表 agent_long_term_memory (dimensions=512)
2026-12-13 16:41:04,680 INFO 已创建受限数据库角色: personal_agent_admin
2026-12-13 16:41:04,701 INFO 已为 personal_agent_admin 授予数据库 Personal_Agent 的受限读写权限
2026-12-13 16:41:04,721 INFO 已为 personal_agent_admin 授予数据库 agent_memory 的受限读写权限
2026-12-13 16:41:04,790 INFO 已创建应用管理员账号 id=01930305-341b-4907-a132-8147baf7eeb4 email=admin@local.dev phone=13800000000
2026-12-13 16:41:04,845 INFO 管理员账号密码校验通过
2026-12-13 16:41:04,858 INFO 受限账号 DDL/DROP 权限拦截校验通过 (ddl_blocked=True, drop_blocked=True)
2026-12-13 16:41:04,879 INFO 长期记忆库受限账号查询校验通过 tables=['agent_long_term_memory']
```

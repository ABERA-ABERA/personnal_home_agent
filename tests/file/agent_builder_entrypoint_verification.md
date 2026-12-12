# Agent Builder 入口验证

验证日期：2026-12-12（Asia/Shanghai）

修复前，按绝对文件路径执行会报 `ModuleNotFoundError: No module named 'app'`。以 `-m app.Agents.mainAgentbuilder` 启动时可以解析 `app`，随后会因为漏导入 `web_search` 而报错。

修复后，用项目 `.venv` 分别执行绝对脚本路径和 VS Code 配置中的模块。验证使用临时模型配置并清空 `DATABASE_URL`。两个入口都完成模块导入和工具绑定，随后在预期的数据库配置检查处退出。

```text
INFO agent_entrypoint_verification absolute script path: RuntimeError: Set DATABASE_URL to the Personal_Agent PostgreSQL database.
INFO agent_entrypoint_verification VS Code module: RuntimeError: Set DATABASE_URL to the Personal_Agent PostgreSQL database.
```

| 回归测试 | 结果 |
| --- | --- |
| `python -m unittest -v tests.test_agent_routes tests.test_conversations` | 21 项通过，6 项因本地 Redis 不可用而跳过 |
| `python -m unittest -v tests.test_tools` | 3 项通过 |

入口验证未连接 PostgreSQL，也未调用真实模型或联网搜索。

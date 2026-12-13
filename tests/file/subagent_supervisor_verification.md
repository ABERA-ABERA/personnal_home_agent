# 子 Agent 监管中间件回归验证

执行 `uv run --no-sync pytest -q tests/test_subagents.py tests/test_approvals.py --tb=short --disable-warnings`，22 项通过，21 条依赖警告。

使用真实 Deep Agents 图、模拟模型、FakeRedis 和内存检查点。验证普通任务一次 ainvoke 完成两次模型调用和一批工具，第二次写文件前挂起后可跨执行器继续，累计 60 步时阻止下一批工具。覆盖审批、故障接管、停止清理及异常记录。运行环境使用模拟服务。

# Python 虚拟环境验收记录

验证日期：2026-12-12（Asia/Shanghai）

使用本机 CPython 3.14.7 和 uv 0.12.5，在项目根目录创建 `.venv`。默认 uv 缓存初始化失败，本次使用 `--no-cache` 完成安装。安装使用 `uv --no-cache sync --locked --python C:\Python314\python.exe`，共安装 149 个适用于当前平台及 Python 版本的默认依赖包。

| 验证项 | 结果 |
| --- | --- |
| `uv --no-cache sync --locked --check --offline --python C:\Python314\python.exe` | 检查了 149 个包，环境与锁文件一致 |
| `uv --no-cache pip check --python .venv\Scripts\python.exe` | 检查了 149 个包，依赖兼容性通过 |
| 通过 `uv run --no-sync` 导入 `main.app` 并在进程内请求 `GET /` | 确认使用项目虚拟环境，响应为 HTTP 200，响应体符合预期 |

关键验证日志由 Python `logging` 输出：

```text
INFO venv_verification Python 3.14.7, virtual environment E:\1.python_project\personnal_home_agent\.venv
INFO venv_verification GET / returned HTTP 200
```

本次验证覆盖依赖安装和 FastAPI 入口。进程内请求未运行应用 lifespan，PostgreSQL、Redis 和 RabbitMQ 连接未验证。

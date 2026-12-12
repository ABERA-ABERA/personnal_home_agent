# Project Instructions (AGENTS.md)

## 1. Project Overview & Tech Stack
- **Project**: Full-stack AI Agent Platform (`Agent` backend + `agent_front` frontend).
- **Package Manager**: Strictly use `uv` (`uv run ...`, `uv add ...`) based on `pyproject.toml` and `uv.lock`. Do NOT use raw `pip install`.
- **Backend Stack**: Python, FastAPI (Async), SQLAlchemy 2.0 (Async), Pydantic v2, LangChain / LangGraph, Redis, Qdrant, Aliyun DashScope (`ChatOpenAI` compatible mode).
- **Configuration**: App settings are managed via `config.yaml` and `.env`. Never hardcode API keys or read `apikey.txt` in production code.

## 2. Directory Structure & Architectural Rules
Strictly follow the layered architecture in the root directory:
- `main.py`: FastAPI application entrypoint and lifespan management.
- `Controller/`: HTTP endpoints, SSE streaming routes, and FastAPI `Depends()` injection ONLY. Keep controllers thin; no raw SQL or direct LLM calls here.
- `Service/`: Core business logic, LangGraph agent orchestration, Redis distributed locks (`session_fence`), and SSE event publishing.
- `Mapper/`: Database CRUD operations using async SQLAlchemy (`t_agent_session`, `t_chat_message`).
- `Domain/`: Pydantic request/response schemas, DTOs, and SQLAlchemy ORM models.
- `Core/`: Shared infrastructure (LLM factory, Redis/DB connection pools, JWT auth, OSS upload utilities, exceptions).
- `app/`: Agent graph definitions, custom `@tool` functions, and system prompts.
- `agent_front/`: Frontend web application (do not mix backend Python logic here).
- `tests/`: Automated unit and integration tests.

## 3. Agent, Database & Concurrency Guardrails
- **LangGraph Checkpointer**: Never alter the schema of LangGraph internal tables (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`). Persist UI chat history separately in business tables (`t_agent_session` and `t_chat_message`).
- **Concurrency Control**: Every chat/agent execution entry point in `Service/` must acquire a Redis lock (`session_fence` keyed by `thread_id`) before inserting user messages or invoking LangGraph.
- **Multimodal & Media Output**: Do NOT expose local Windows file paths (e.g., `C:\Users\...`) to the frontend. Upload generated/local images to OSS or serve via static HTTP URLs before saving to `t_chat_message`. Do NOT store raw large Base64 strings inside LangGraph checkpoints.
- **LLM Instantiation**: Prefer `langchain_openai.ChatOpenAI` pointing to DashScope compatible endpoints with shared async HTTP clients over `init_chat_model`.

## 4. Development & Verification Commands
- **Start Backend**: `uv run uvicorn main:app --reload`
- **Run Tests**: `uv run pytest -v`
- **Code Style**: Use `async/await` consistently across `Controller`, `Service`, and `Mapper`. Prefer FastAPI `Annotated[..., Depends(...)]` for dependency injection.

## 5. TEST & Verification Commands
你必须使用logging在关键判断测试内容记录日志数据并新建md文件放在tests/file中

## 6. PostgreSQL Project Admin Account
- For PostgreSQL administration in this project, use the restricted `personal_agent_admin` account configured by `PERSONAL_AGENT_ADMIN_USER` and `PERSONAL_AGENT_ADMIN_PASSWORD` in the local `.env`; do not use the PostgreSQL superuser for routine project work.
- Never copy database credentials into source files, logs, tests, or this instruction file. Read them from environment/configuration at runtime.
- This account can read, insert, update, and delete rows in granted project tables, and use their sequences. It cannot drop tables or databases, change schemas, or act as an object owner/superuser.
- The account's grants cover the existing project tables and default privileges configured for objects created by the current PostgreSQL owner. If a different owner creates a table, grant this account access explicitly.

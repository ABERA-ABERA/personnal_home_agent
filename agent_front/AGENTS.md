# Frontend Project Instructions (agent_front/AGENTS.md)

## 1. Scope & Core Architecture
- **Directory Scope**: This file applies to all frontend code under `agent_front/`. Follow root `AGENTS.md` for global repository rules, and never place Python/backend code here.
- **Backend Alignment**: Communicate strictly via REST APIs and decoupled SSE streams (`/api/chat/send`, `/api/chat/stream/{msg_id}`, `/api/chat/stop/{msg_id}`). Never attempt to query LangGraph checkpoints directly.

## 2. State Management & Storage Rules
- **In-Memory First**: Keep active conversation messages and streaming chunks in memory (e.g., Pinia / Zustand / React state).
- **LocalStorage Restrictions**: NEVER store full chat history in `localStorage` (5MB quota & sync I/O bottleneck). Only persist lightweight state such as `current_thread_id`, auth tokens, and unsent input drafts.
- **Session List Sorting**: Render sidebar sessions sorted by `is_pinned DESC, updated_at DESC` from `GET /api/sessions`.

## 3. SSE Streaming, Reconnection & Stop Protocol
- **Two-Step Send Flow**:
  1. Call `POST /api/chat/send` with `thread_id`, `content`, and a frontend-generated UUID `client_msg_id` (for idempotency).
  2. Immediately append the optimistic user message and an empty `generating` assistant placeholder to UI state, then connect `GET /api/chat/stream/{msg_id}` using the returned `msg_id`.
- **Stream Reconnection (`last_event_id`)**: Track the latest received Redis Stream event ID (`last_event_id`) in memory during active streaming. If the connection drops or the user refreshes while `status === "generating"`, reconnect with `last_event_id` to replay missed tokens without duplication.
- **Stop Generation**: When the user clicks "Stop", call `POST /api/chat/stop/{msg_id}` first, then close the client SSE reader cleanly. Do NOT just abort the fetch request silently without notifying the backend to release `session_fence`.
- **Disable Send While Generating**: Lock the send button (or queue input) for the active `thread_id` while a stream is running to prevent triggering backend `429 Too Many Requests` lock contention.

## 4. Message History & Rendering Rules
- **Cursor-Based Pagination**: Load initial messages via `GET /api/sessions/{thread_id}/messages?limit=20`. When scrolling up to load older history, pass the top message's `id` as `cursor` (`before_id`), and preserve scroll position after prepending. Always order messages by ascending `id` (never rely solely on `created_at`).
- **Multimodal & Media Rendering**: Render images using standard Markdown `![alt](https://...)` or `<img src="...">` URLs returned by the backend. Never render raw Base64 blobs in message lists or reference local `C:\` / `file://` paths.
- **Markdown & Code Blocks**: Support streaming Markdown rendering safely (handle unclosed code fences ` ``` ` gracefully while tokens are still arriving).
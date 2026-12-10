BEGIN;

CREATE TABLE IF NOT EXISTS public."ConversationMessage" (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL,
    role SMALLINT NOT NULL,
    thread_id VARCHAR(255) NOT NULL,
    session_seq BIGINT NOT NULL,
    content TEXT NOT NULL,
    price NUMERIC(18, 8),
    "usage" JSONB DEFAULT NULL,
    cache_hit BOOLEAN DEFAULT NULL,
    is_pinned BOOLEAN NOT NULL DEFAULT FALSE,
    is_deleted BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_conversation_message_user
        FOREIGN KEY (user_id) REFERENCES public."User" (id) ON DELETE CASCADE,
    CONSTRAINT ck_conversation_message_role
        CHECK (role IN (0, 1)),
    CONSTRAINT ck_conversation_message_price_nonnegative
        CHECK (price IS NULL OR price >= 0),
    CONSTRAINT uq_conversation_message_thread_seq
        UNIQUE (user_id, thread_id, session_seq)
);

CREATE INDEX IF NOT EXISTS ix_conversation_message_active_order
    ON public."ConversationMessage" (user_id, thread_id, session_seq)
    WHERE is_deleted = FALSE;

CREATE INDEX IF NOT EXISTS ix_conversation_message_pinned
    ON public."ConversationMessage" (user_id, thread_id, created_at)
    WHERE is_pinned = TRUE AND is_deleted = FALSE;

CREATE OR REPLACE FUNCTION public.assign_conversation_message_session_seq()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    -- 同一用户的同一 thread 串行分配序号，避免并发写入拿到相同 MAX 值。
    PERFORM pg_advisory_xact_lock(
        hashtextextended(NEW.user_id::TEXT || ':' || NEW.thread_id, 0)
    );

    SELECT COALESCE(MAX(session_seq), 0) + 1
      INTO NEW.session_seq
      FROM public."ConversationMessage"
     WHERE user_id = NEW.user_id
       AND thread_id = NEW.thread_id;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_conversation_message_session_seq
    ON public."ConversationMessage";

CREATE TRIGGER trg_conversation_message_session_seq
BEFORE INSERT ON public."ConversationMessage"
FOR EACH ROW
EXECUTE FUNCTION public.assign_conversation_message_session_seq();

COMMENT ON TABLE public."ConversationMessage" IS '每行保存一条用户或 Agent 对话消息';
COMMENT ON COLUMN public."ConversationMessage".role IS '0=用户，1=Agent';
COMMENT ON COLUMN public."ConversationMessage".thread_id IS 'LangGraph thread_id；按 user_id 与会话 ID 组合';
COMMENT ON COLUMN public."ConversationMessage".session_seq IS '同一用户会话内递增的消息顺序号';
COMMENT ON COLUMN public."ConversationMessage"."usage" IS '模型用量 JSON，例如 input_tokens、output_tokens、total_tokens';
COMMENT ON COLUMN public."ConversationMessage".cache_hit IS '是否命中模型缓存；未知或不适用时为 NULL';

COMMIT;

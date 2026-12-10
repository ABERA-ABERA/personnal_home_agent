BEGIN;

SET LOCAL lock_timeout = '5s';

-- 原表改名，保留消息主键、消息序号、时间及删除状态。
DO $migration$
BEGIN
    IF to_regclass('public.t_chat_message') IS NULL THEN
        ALTER TABLE public."ConversationMessage" RENAME TO t_chat_message;
    END IF;
END;
$migration$;

LOCK TABLE public.t_chat_message IN ACCESS EXCLUSIVE MODE;

CREATE TABLE IF NOT EXISTS public.t_agent_session (
    user_id UUID NOT NULL,
    thread_id VARCHAR(255) NOT NULL,
    first_user_question TEXT,
    title VARCHAR(80),
    is_pinned BOOLEAN NOT NULL DEFAULT FALSE,
    is_deleted BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, thread_id),
    CONSTRAINT fk_agent_session_user
        FOREIGN KEY (user_id) REFERENCES public."User" (id) ON DELETE CASCADE
);

DO $migration$
BEGIN
    -- 首次迁移从消息回填；重跑时保留用户已改过的标题和会话状态。
    IF EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid = 'public.t_chat_message'::regclass
          AND attname = 'is_pinned' AND NOT attisdropped
    ) THEN
        INSERT INTO public.t_agent_session (
            user_id, thread_id, first_user_question, title,
            is_pinned, is_deleted, created_at, updated_at
        )
        SELECT summary.user_id, summary.thread_id, first_question.content,
               NULLIF(left(btrim(first_visible.content, E' \t\n\r\f\013'), 80), ''),
               summary.is_pinned, summary.is_deleted, summary.created_at, summary.updated_at
        FROM (
            SELECT user_id, thread_id,
                   bool_or(is_pinned AND NOT is_deleted) AS is_pinned,
                   bool_and(is_deleted) AS is_deleted,
                   coalesce(min(created_at) FILTER (WHERE NOT is_deleted), min(created_at)) AS created_at,
                   coalesce(max(created_at) FILTER (WHERE NOT is_deleted), max(created_at)) AS updated_at
            FROM public.t_chat_message
            GROUP BY user_id, thread_id
        ) AS summary
        LEFT JOIN LATERAL (
            SELECT content FROM public.t_chat_message AS message
            WHERE message.user_id = summary.user_id AND message.thread_id = summary.thread_id
              AND message.role = 0
            ORDER BY message.session_seq
            LIMIT 1
        ) AS first_question ON TRUE
        LEFT JOIN LATERAL (
            SELECT content FROM public.t_chat_message AS message
            WHERE message.user_id = summary.user_id AND message.thread_id = summary.thread_id
              AND message.role = 0 AND NOT message.is_deleted
            ORDER BY message.session_seq
            LIMIT 1
        ) AS first_visible ON TRUE
        ON CONFLICT (user_id, thread_id) DO NOTHING;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.t_chat_message'::regclass
          AND conname = 'fk_chat_message_agent_session'
    ) THEN
        ALTER TABLE public.t_chat_message
            ADD CONSTRAINT fk_chat_message_agent_session
            FOREIGN KEY (user_id, thread_id)
            REFERENCES public.t_agent_session (user_id, thread_id) ON DELETE CASCADE;
    END IF;
END;
$migration$;

ALTER TABLE public.t_chat_message DROP COLUMN IF EXISTS is_pinned;

CREATE INDEX IF NOT EXISTS ix_agent_session_list
    ON public.t_agent_session (user_id, is_pinned DESC, updated_at DESC, thread_id)
    WHERE is_deleted IS FALSE;

-- 保持和 Mapper 使用相同的事务锁，继续为旧会话分配递增消息序号。
CREATE OR REPLACE FUNCTION public.assign_conversation_message_session_seq()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $function$
BEGIN
    PERFORM pg_advisory_xact_lock(
        hashtextextended(NEW.user_id::TEXT || ':' || NEW.thread_id, 0)
    );

    SELECT coalesce(max(session_seq), 0) + 1
      INTO NEW.session_seq
      FROM public.t_chat_message
     WHERE user_id = NEW.user_id
       AND thread_id = NEW.thread_id;

    RETURN NEW;
END;
$function$;

COMMENT ON TABLE public.t_agent_session IS '每个用户会话一行，供会话列表和状态操作使用';
COMMENT ON COLUMN public.t_agent_session.first_user_question IS '首条用户消息原文，改名时保留';
COMMENT ON COLUMN public.t_agent_session.title IS '会话列表显示的标题，可以单独修改';

COMMIT;

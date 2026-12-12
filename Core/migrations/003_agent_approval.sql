-- 由业务库表所有者执行。运行时只需要普通业务表读写权限。
BEGIN;

CREATE TABLE IF NOT EXISTS public.t_agent_approval (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL,
    thread_id varchar(255) NOT NULL,
    run_id uuid NOT NULL,
    interrupt_id varchar(255) NOT NULL,
    agent_name text NOT NULL,
    tool_name text NOT NULL,
    tool_args json NOT NULL,
    after_message_id uuid,
    status varchar(16) NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected', 'cancelled')),
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    resolved_at timestamptz,
    UNIQUE (run_id, interrupt_id),
    FOREIGN KEY (user_id, thread_id) REFERENCES public.t_agent_session (user_id, thread_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_approval_owner_status
    ON public.t_agent_approval (user_id, status, created_at);
CREATE INDEX IF NOT EXISTS ix_approval_thread
    ON public.t_agent_approval (user_id, thread_id, created_at);

COMMIT;

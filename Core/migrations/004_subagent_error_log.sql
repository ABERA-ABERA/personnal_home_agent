-- 由业务库对象所有者执行。应用账号需要向日志表插入的权限。
BEGIN;

CREATE TABLE IF NOT EXISTS public.t_subagent_error_log (
    id uuid PRIMARY KEY,
    occurred_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    run_id uuid,
    session_id text,
    stage text NOT NULL,
    tool_name text,
    exception_type text NOT NULL,
    error_message text NOT NULL,
    stack_trace text NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_subagent_error_run_time
    ON public.t_subagent_error_log (run_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS ix_subagent_error_time
    ON public.t_subagent_error_log (occurred_at DESC);

COMMIT;

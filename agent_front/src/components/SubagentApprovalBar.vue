<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  AlertTriangle,
  Ban,
  Bot,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Loader2,
  RefreshCw,
  ShieldAlert,
  Wrench,
  X,
  XCircle,
} from 'lucide-vue-next'
import type { ToolApprovalChoice, ToolApprovalRecord } from '../types/approval'
import { formatToolArgsPlainText } from '../utils/approvalTimeline'

const props = defineProps<{
  approval: ToolApprovalRecord
  submitting?: boolean
  error?: string | null
  notice?: string | null
}>()

const emit = defineEmits<{
  decide: [approvalId: string, decision: ToolApprovalChoice]
  refresh: [approvalId: string]
}>()

const expanded = ref(false)

const isPending = computed(() => props.approval.status === 'pending')
const canApprove = computed(
  () => isPending.value && props.approval.choices.includes('approve'),
)
const canReject = computed(
  () => isPending.value && props.approval.choices.includes('reject'),
)

const statusLabel = computed(() => {
  switch (props.approval.status) {
    case 'pending':
      return '待审批'
    case 'approved':
      return '已允许一次'
    case 'rejected':
      return '已拒绝'
    case 'cancelled':
      return '已取消'
    default:
      return props.approval.status
  }
})

const formattedArgs = computed(() => formatToolArgsPlainText(props.approval.tool_args))

const formattedTime = computed(() => {
  const raw = props.approval.resolved_at || props.approval.created_at
  if (!raw) return ''
  const date = new Date(raw)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false })
})
</script>

<template>
  <div
    class="approval-bar"
    :class="`status-${approval.status}`"
    :data-approval-id="approval.id"
  >
    <div class="approval-row">
      <div class="approval-main">
        <span class="approval-icon" aria-hidden="true">
          <ShieldAlert v-if="approval.status === 'pending'" :size="15" />
          <CheckCircle2 v-else-if="approval.status === 'approved'" :size="15" />
          <XCircle v-else-if="approval.status === 'rejected'" :size="15" />
          <Ban v-else :size="15" />
        </span>

        <span class="agent-pill" :title="approval.agent_name">
          <Bot :size="12" />
          <span>{{ approval.agent_name || '子助手' }}</span>
        </span>

        <span class="tool-label" :title="approval.tool_name">
          <Wrench :size="12" class="tool-wrench" />
          <span class="tool-name">{{ approval.tool_name }}</span>
        </span>

        <span class="status-badge" :class="`status-${approval.status}`">
          {{ statusLabel }}
        </span>

        <span v-if="formattedTime && !isPending" class="approval-time">
          {{ formattedTime }}
        </span>
      </div>

      <div class="approval-controls">
        <button
          type="button"
          class="args-toggle-btn"
          :aria-expanded="expanded"
          @click="expanded = !expanded"
        >
          <span>参数</span>
          <ChevronDown v-if="expanded" :size="14" />
          <ChevronRight v-else :size="14" />
        </button>

        <template v-if="canApprove || canReject">
          <button
            v-if="canApprove"
            type="button"
            class="decision-btn approve-btn"
            :disabled="Boolean(submitting)"
            @click="emit('decide', approval.id, 'approve')"
          >
            <Loader2 v-if="submitting" :size="13" class="spin" />
            <Check v-else :size="13" />
            <span>允许一次</span>
          </button>

          <button
            v-if="canReject"
            type="button"
            class="decision-btn reject-btn"
            :disabled="Boolean(submitting)"
            @click="emit('decide', approval.id, 'reject')"
          >
            <X :size="13" />
            <span>拒绝</span>
          </button>
        </template>
      </div>
    </div>

    <div v-if="expanded" class="approval-args-wrap">
      <div class="args-label">工具参数</div>
      <pre class="approval-args">{{ formattedArgs }}</pre>
    </div>

    <div v-if="error" class="approval-feedback is-error">
      <AlertTriangle :size="13" />
      <span class="feedback-text">{{ error }}</span>
      <button
        type="button"
        class="feedback-refresh-btn"
        :disabled="Boolean(submitting)"
        @click="emit('refresh', approval.id)"
      >
        <RefreshCw :size="12" />
        <span>重新查询</span>
      </button>
    </div>

    <div v-else-if="notice" class="approval-feedback is-notice">
      <CheckCircle2 :size="13" />
      <span class="feedback-text">{{ notice }}</span>
    </div>
  </div>
</template>

<style scoped>
.approval-bar {
  margin-left: 42px;
  border: 1px solid var(--border-subtle);
  border-radius: 12px;
  background: var(--bg-surface);
  padding: 9px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.approval-bar.status-pending {
  border-color: var(--brand-border);
  background: #fdf7f4;
}

.approval-bar.status-approved {
  border-color: #cfe2d6;
  background: #f5faf7;
}

.approval-bar.status-rejected {
  border-color: #efc7c3;
  background: #fdf4f3;
}

.approval-bar.status-cancelled {
  border-color: var(--border-subtle);
  background: var(--bg-sidebar);
}

.approval-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
}

.approval-main {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
  min-width: 0;
}

.approval-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.status-pending .approval-icon {
  color: var(--brand-primary);
}

.status-approved .approval-icon {
  color: var(--success);
}

.status-rejected .approval-icon {
  color: var(--danger);
}

.status-cancelled .approval-icon {
  color: var(--text-muted);
}

.agent-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--bg-muted);
  border: 1px solid var(--border-subtle);
  color: var(--text-secondary);
  font-size: 11.5px;
  font-weight: 600;
  max-width: 180px;
}

.agent-pill span {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.tool-label {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  color: var(--text-primary);
}

.tool-wrench {
  color: var(--text-muted);
  flex-shrink: 0;
}

.tool-name {
  font-family: var(--font-mono);
  font-size: 12.5px;
  font-weight: 600;
  word-break: break-all;
}

.status-badge {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid transparent;
}

.status-badge.status-pending {
  background: var(--warning-soft);
  border-color: #f0d7a3;
  color: var(--warning);
}

.status-badge.status-approved {
  background: var(--success-soft);
  border-color: #cfe2d6;
  color: var(--success);
}

.status-badge.status-rejected {
  background: var(--danger-soft);
  border-color: #f2ccc8;
  color: var(--danger);
}

.status-badge.status-cancelled {
  background: var(--bg-muted);
  border-color: var(--border-subtle);
  color: var(--text-muted);
}

.approval-time {
  font-size: 11px;
  color: var(--text-muted);
}

.approval-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-left: auto;
}

.args-toggle-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 4px 9px;
  border-radius: 8px;
  border: 1px solid var(--border-subtle);
  background: var(--bg-surface);
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease;
}

.args-toggle-btn:hover {
  background: var(--bg-muted);
  color: var(--text-primary);
}

.decision-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 5px 11px;
  border-radius: 8px;
  border: 1px solid transparent;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease;
}

.decision-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.approve-btn {
  background: var(--brand-primary);
  color: #ffffff;
}

.approve-btn:hover:not(:disabled) {
  background: var(--brand-hover);
}

.reject-btn {
  background: var(--bg-surface);
  border-color: var(--border-strong);
  color: var(--text-secondary);
}

.reject-btn:hover:not(:disabled) {
  background: var(--danger-soft);
  border-color: #f2ccc8;
  color: var(--danger);
}

.approval-args-wrap {
  border-top: 1px solid rgba(20, 20, 19, 0.08);
  padding-top: 8px;
}

.args-label {
  font-size: 11px;
  font-weight: 600;
  color: var(--text-muted);
  margin-bottom: 5px;
}

.approval-args {
  margin: 0;
  padding: 9px 11px;
  border-radius: 8px;
  background: var(--code-bg);
  color: #edece6;
  font-family: var(--font-mono);
  font-size: 11.5px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
  overflow-x: auto;
}

.approval-feedback {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  padding: 6px 9px;
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.45;
}

.approval-feedback.is-error {
  background: var(--danger-soft);
  border: 1px solid #f2ccc8;
  color: var(--danger);
}

.approval-feedback.is-notice {
  background: var(--success-soft);
  border: 1px solid #cfe2d6;
  color: var(--success);
}

.feedback-text {
  flex: 1;
  min-width: 0;
}

.feedback-refresh-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  border-radius: 6px;
  border: 1px solid #f2ccc8;
  background: #ffffff;
  color: var(--danger);
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
}

.feedback-refresh-btn:hover:not(:disabled) {
  background: var(--bg-muted);
}

.feedback-refresh-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

@media (max-width: 640px) {
  .approval-bar {
    margin-left: 0;
  }
}
</style>

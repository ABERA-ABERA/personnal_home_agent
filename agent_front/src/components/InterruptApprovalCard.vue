<script setup lang="ts">
import { computed } from 'vue'
import { Check, ShieldAlert, Wrench, X } from 'lucide-vue-next'

export interface LangChainInterruptLike {
  id?: string
  value?: unknown
}

interface ActionRequestItem {
  name: string
  args: unknown
  description?: string
}

const props = defineProps<{
  interrupt: LangChainInterruptLike
  disabled?: boolean
}>()

const emit = defineEmits<{
  respond: [decision: 'approve' | 'reject']
}>()

const actionRequests = computed<ActionRequestItem[]>(() => {
  const val = props.interrupt?.value
  if (!val || typeof val !== 'object') return []
  const record = val as Record<string, unknown>
  const list = Array.isArray(record.action_requests)
    ? record.action_requests
    : Array.isArray(record.actionRequests)
      ? record.actionRequests
      : []

  return list
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === 'object'))
    .map((item) => ({
      name:
        typeof item.name === 'string'
          ? item.name
          : typeof item.action_name === 'string'
            ? item.action_name
            : 'tool',
      args: item.args ?? {},
      description: typeof item.description === 'string' ? item.description : undefined,
    }))
})

const interruptMessage = computed(() => {
  if (actionRequests.value.length > 0) {
    const firstDesc = actionRequests.value[0]?.description
    if (firstDesc) return firstDesc
    const names = actionRequests.value.map((r) => r.name).join(', ')
    return `助手请求执行敏感操作（${names}），是否允许继续？`
  }
  const val = props.interrupt?.value
  if (typeof val === 'string') return val
  if (val && typeof val === 'object' && 'message' in val) {
    const msg = (val as { message?: unknown }).message
    if (typeof msg === 'string' && msg.trim()) return msg
  }
  return '助手正在等待你的确认以继续执行下一步操作。'
})

function formatArgs(args: unknown): string {
  try {
    return JSON.stringify(args, null, 2)
  } catch {
    return String(args)
  }
}
</script>

<template>
  <div class="hitl-card">
    <div class="hitl-header">
      <div class="hitl-title-group">
        <span class="hitl-icon">
          <ShieldAlert :size="16" />
        </span>
        <div>
          <div class="hitl-title">操作确认</div>
          <div class="hitl-subtitle">需要你的授权才能继续执行</div>
        </div>
      </div>
    </div>

    <div class="hitl-message">{{ interruptMessage }}</div>

    <div v-if="actionRequests.length > 0" class="hitl-requests">
      <div
        v-for="(req, idx) in actionRequests"
        :key="`${req.name}-${idx}`"
        class="hitl-req-item"
      >
        <div class="hitl-req-head">
          <Wrench :size="13" />
          <span class="hitl-req-name">{{ req.name }}</span>
        </div>
        <pre class="hitl-payload">{{ formatArgs(req.args) }}</pre>
      </div>
    </div>

    <div class="hitl-actions">
      <button
        type="button"
        class="hitl-btn approve-btn"
        :disabled="disabled"
        @click="emit('respond', 'approve')"
      >
        <Check :size="15" />
        <span>允许执行</span>
      </button>

      <button
        type="button"
        class="hitl-btn reject-btn"
        :disabled="disabled"
        @click="emit('respond', 'reject')"
      >
        <X :size="15" />
        <span>拒绝</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.hitl-card {
  margin-top: 8px;
  padding: 16px 18px;
  border-radius: 16px;
  border: 1px solid var(--brand-border);
  background: var(--bg-surface);
  display: flex;
  flex-direction: column;
  gap: 12px;
  box-shadow: 0 4px 16px rgba(20, 20, 19, 0.05);
}

.hitl-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.hitl-title-group {
  display: flex;
  align-items: center;
  gap: 10px;
}

.hitl-icon {
  width: 34px;
  height: 34px;
  border-radius: 10px;
  background: var(--brand-soft);
  color: var(--brand-primary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.hitl-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.hitl-subtitle {
  font-size: 12px;
  color: var(--text-muted);
}

.hitl-message {
  font-size: 14px;
  line-height: 1.6;
  color: var(--text-primary);
}

.hitl-requests {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.hitl-req-item {
  border-radius: 10px;
  border: 1px solid var(--border-subtle);
  background: var(--bg-sidebar);
  padding: 9px 11px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.hitl-req-head {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--text-secondary);
}

.hitl-req-name {
  font-family: var(--font-mono);
  font-size: 12.5px;
  font-weight: 600;
}

.hitl-payload {
  margin: 0;
  padding: 9px 11px;
  border-radius: 8px;
  background: var(--code-bg);
  color: #edece6;
  font-family: var(--font-mono);
  font-size: 11.5px;
  overflow-x: auto;
}

.hitl-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.hitl-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 8px 16px;
  border-radius: 10px;
  border: 1px solid transparent;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s ease;
}

.hitl-btn:disabled {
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
  color: var(--text-secondary);
  border-color: var(--border-strong);
}

.reject-btn:hover:not(:disabled) {
  background: var(--bg-muted);
  color: var(--text-primary);
}
</style>

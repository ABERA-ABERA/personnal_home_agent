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
    return `模型请求调用敏感工具（${names}），等待人工审批后继续。`
  }
  const val = props.interrupt?.value
  if (typeof val === 'string') return val
  if (val && typeof val === 'object' && 'message' in val) {
    const msg = (val as { message?: unknown }).message
    if (typeof msg === 'string' && msg.trim()) return msg
  }
  return 'Agent 触发了人机交互中断，请确认是否批准继续执行。'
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
          <div class="hitl-title">Human-in-the-Loop · 等待人工审批</div>
          <div class="hitl-subtitle">
            <span>Interrupt ID:</span>
            <code>{{ interrupt.id ?? 'pending' }}</code>
          </div>
        </div>
      </div>
      <span class="hitl-badge">interrupt</span>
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
        <span>批准执行 (approve)</span>
      </button>

      <button
        type="button"
        class="hitl-btn reject-btn"
        :disabled="disabled"
        @click="emit('respond', 'reject')"
      >
        <X :size="15" />
        <span>拒绝执行 (reject)</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.hitl-card {
  margin-top: 8px;
  padding: 14px 16px;
  border-radius: 12px;
  border: 1px solid #fcd34d;
  background: linear-gradient(to bottom right, #fffbeb, #fef3c7);
  display: flex;
  flex-direction: column;
  gap: 10px;
  box-shadow: 0 2px 8px rgba(217, 119, 6, 0.08);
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
  width: 32px;
  height: 32px;
  border-radius: 8px;
  background: #fde68a;
  color: #b45309;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.hitl-title {
  font-size: 13.5px;
  font-weight: 700;
  color: #92400e;
}

.hitl-subtitle {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  color: #b45309;
}

.hitl-subtitle code {
  font-family: var(--font-mono);
}

.hitl-badge {
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  background: #fde68a;
  color: #92400e;
}

.hitl-message {
  font-size: 13.5px;
  line-height: 1.55;
  color: #78350f;
  font-weight: 500;
}

.hitl-requests {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.hitl-req-item {
  border-radius: 8px;
  border: 1px solid #fde68a;
  background: rgba(255, 255, 255, 0.78);
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.hitl-req-head {
  display: flex;
  align-items: center;
  gap: 6px;
  color: #92400e;
}

.hitl-req-name {
  font-family: var(--font-mono);
  font-size: 12.5px;
  font-weight: 700;
}

.hitl-payload {
  margin: 0;
  padding: 8px 10px;
  border-radius: 6px;
  background: #0f172a;
  color: #e2e8f0;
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
  gap: 5px;
  padding: 7px 14px;
  border-radius: 8px;
  border: 1px solid transparent;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s ease;
}

.hitl-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.approve-btn {
  background: #16a34a;
  color: #ffffff;
}

.approve-btn:hover:not(:disabled) {
  background: #15803d;
}

.reject-btn {
  background: #ffffff;
  color: #dc2626;
  border-color: #fca5a5;
}

.reject-btn:hover:not(:disabled) {
  background: #fef2f2;
}
</style>

<script setup lang="ts">
import { nextTick, ref } from 'vue'
import { Check, MessageSquare, Pencil, Pin, PinOff, Plus, RefreshCw, Trash2, X } from 'lucide-vue-next'

export interface ConversationItem {
  id: string
  title: string
  createdAt: number
  updatedAt?: number
  isDraft?: boolean
  isPinned?: boolean
}

defineProps<{
  conversations: ConversationItem[]
  activeId: string | null
  disabled: boolean
  loading?: boolean
  error?: string | null
  busyId?: string | null
}>()

const emit = defineEmits<{
  select: [id: string]
  create: []
  remove: [id: string]
  togglePin: [id: string]
  rename: [id: string, title: string]
  refresh: []
}>()

const editingId = ref<string | null>(null)
const editingTitle = ref('')
const renameInputRef = ref<HTMLInputElement[] | HTMLInputElement | null>(null)

async function startRename(conv: ConversationItem): Promise<void> {
  if (conv.isDraft) return
  editingId.value = conv.id
  editingTitle.value = conv.title
  await nextTick()
  const target = Array.isArray(renameInputRef.value)
    ? renameInputRef.value[0]
    : renameInputRef.value
  target?.focus()
  target?.select()
}

function cancelRename(): void {
  editingId.value = null
  editingTitle.value = ''
}

function commitRename(conv: ConversationItem): void {
  const next = editingTitle.value.replace(/\0/g, '').trim()
  if (!next || next === conv.title) {
    cancelRename()
    return
  }
  emit('rename', conv.id, next.slice(0, 80))
  cancelRename()
}

function formatTimeLabel(conv: ConversationItem): string {
  if (conv.isDraft) return '未发送'
  const ts = conv.updatedAt ?? conv.createdAt
  if (!ts) return ''
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleDateString('zh-CN', { month: '2-digit', day: '2-digit' })
}
</script>

<template>
  <aside class="conv-sidebar">
    <div class="sidebar-top">
      <button
        type="button"
        class="new-chat-btn"
        :disabled="disabled"
        @click="emit('create')"
      >
        <Plus :size="15" />
        <span>新建对话</span>
      </button>
    </div>

    <div class="sidebar-header-row">
      <span class="sidebar-label">会话列表（固定 UUID）</span>
      <button
        type="button"
        class="refresh-btn"
        title="从服务端刷新会话列表"
        :disabled="disabled || loading"
        @click="emit('refresh')"
      >
        <RefreshCw :size="13" :class="{ spin: loading }" />
      </button>
    </div>

    <div v-if="error" class="sidebar-error">{{ error }}</div>

    <div v-if="loading && conversations.length === 0" class="sidebar-loading">
      正在加载历史会话...
    </div>

    <div v-else-if="!loading && conversations.length === 0" class="sidebar-empty">
      暂无历史会话，点击「新建对话」开始
    </div>

    <div v-else class="conv-list">
      <div
        v-for="conv in conversations"
        :key="conv.id"
        class="conv-item"
        :class="{ active: conv.id === activeId, pinned: Boolean(conv.isPinned), disabled }"
        @click="!disabled && editingId !== conv.id && emit('select', conv.id)"
      >
        <div class="conv-icon">
          <Pin v-if="conv.isPinned" :size="14" />
          <MessageSquare v-else :size="14" />
        </div>
        <div class="conv-info">
          <div v-if="editingId === conv.id" class="rename-row" @click.stop>
            <input
              ref="renameInputRef"
              v-model="editingTitle"
              type="text"
              class="rename-input"
              maxlength="80"
              placeholder="输入会话名称"
              @keydown.enter.prevent="commitRename(conv)"
              @keydown.esc.prevent="cancelRename"
            />
            <button
              type="button"
              class="rename-confirm-btn"
              title="保存名称 (Enter)"
              @click.stop="commitRename(conv)"
            >
              <Check :size="13" />
            </button>
            <button
              type="button"
              class="rename-cancel-btn"
              title="取消 (Esc)"
              @click.stop="cancelRename"
            >
              <X :size="13" />
            </button>
          </div>
          <div v-else class="conv-title-row">
            <div
              class="conv-title"
              :title="conv.title"
              @dblclick.stop="!disabled && !conv.isDraft && busyId !== conv.id && startRename(conv)"
            >
              {{ conv.title }}
            </div>
            <span v-if="conv.isPinned" class="pin-tag">置顶</span>
            <span class="conv-badge" :class="{ draft: conv.isDraft }">
              {{ formatTimeLabel(conv) }}
            </span>
          </div>
          <div class="conv-uuid" :title="`固定会话 ID: ${conv.id}`">
            {{ conv.id }}
          </div>
        </div>
        <div v-if="editingId !== conv.id" class="conv-actions">
          <button
            type="button"
            class="action-icon-btn rename-btn"
            :title="conv.isDraft ? '发送首条消息后可重命名' : '重命名会话'"
            :disabled="disabled || Boolean(conv.isDraft) || busyId === conv.id"
            @click.stop="startRename(conv)"
          >
            <Pencil :size="13" />
          </button>
          <button
            type="button"
            class="action-icon-btn pin-btn"
            :class="{ pinned: conv.isPinned }"
            :title="conv.isDraft ? '发送首条消息后可置顶' : conv.isPinned ? '取消置顶' : '置顶会话'"
            :disabled="disabled || Boolean(conv.isDraft) || busyId === conv.id"
            @click.stop="emit('togglePin', conv.id)"
          >
            <PinOff v-if="conv.isPinned" :size="13" />
            <Pin v-else :size="13" />
          </button>
          <button
            type="button"
            class="action-icon-btn delete-btn"
            :title="conv.isDraft ? '删除未发送草稿' : '删除此会话'"
            :disabled="disabled || busyId === conv.id"
            @click.stop="emit('remove', conv.id)"
          >
            <Trash2 :size="13" />
          </button>
        </div>
      </div>
    </div>
  </aside>
</template>

<style scoped>
.conv-sidebar {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: var(--bg-surface);
  border-right: 1px solid var(--border-subtle);
  min-width: 0;
}

.sidebar-top {
  padding: 12px;
  border-bottom: 1px solid var(--border-subtle);
}

.new-chat-btn {
  width: 100%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 8px 12px;
  border-radius: 9px;
  border: 1px solid var(--brand-primary);
  background: var(--brand-soft);
  color: var(--brand-primary);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s ease;
}

.new-chat-btn:hover:not(:disabled) {
  background: var(--brand-primary);
  color: #ffffff;
}

.new-chat-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.sidebar-header-row {
  padding: 10px 12px 6px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.sidebar-label {
  font-size: 11px;
  font-weight: 600;
  color: var(--text-muted);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}

.refresh-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  border-radius: 6px;
  border: 1px solid var(--border-subtle);
  background: var(--bg-app);
  color: var(--text-secondary);
  cursor: pointer;
}

.refresh-btn:hover:not(:disabled) {
  background: var(--bg-muted);
  color: var(--text-primary);
}

.refresh-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.sidebar-error {
  margin: 0 10px 6px;
  padding: 6px 8px;
  border-radius: 7px;
  background: var(--danger-soft);
  color: var(--danger);
  font-size: 11.5px;
}

.sidebar-loading,
.sidebar-empty {
  padding: 20px 14px;
  text-align: center;
  font-size: 12px;
  line-height: 1.5;
  color: var(--text-muted);
}

.conv-list {
  flex: 1;
  overflow-y: auto;
  padding: 4px 8px 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.conv-item {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 9px 10px;
  border-radius: 9px;
  border: 1px solid transparent;
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease;
}

.conv-item.pinned {
  background: #f3f6fb;
}

.conv-item:hover:not(.disabled) {
  background: var(--bg-app);
}

.conv-item.pinned:hover:not(.disabled) {
  background: #eaf0f9;
}

.conv-item.active,
.conv-item.pinned.active {
  background: var(--brand-soft);
  border-color: #bfdbfe;
}

.conv-item.disabled {
  opacity: 0.65;
  cursor: not-allowed;
}

.conv-icon {
  margin-top: 2px;
  color: var(--text-muted);
  flex-shrink: 0;
}

.conv-item.pinned .conv-icon,
.conv-item.active .conv-icon {
  color: var(--brand-primary);
}

.conv-info {
  flex: 1;
  min-width: 0;
}

.conv-title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.conv-title {
  flex: 1;
  min-width: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.pin-tag {
  flex-shrink: 0;
  font-size: 10px;
  font-weight: 600;
  padding: 1px 5px;
  border-radius: 999px;
  background: var(--brand-soft);
  color: var(--brand-primary);
}

.conv-badge {
  flex-shrink: 0;
  font-family: var(--font-mono);
  font-size: 10px;
  padding: 1px 5px;
  border-radius: 999px;
  background: var(--bg-muted);
  color: var(--text-muted);
}

.conv-badge.draft {
  background: var(--brand-soft);
  color: var(--brand-primary);
}

.conv-uuid {
  margin-top: 2px;
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.rename-row {
  display: flex;
  align-items: center;
  gap: 4px;
}

.rename-input {
  flex: 1;
  min-width: 0;
  padding: 3px 6px;
  border-radius: 6px;
  border: 1px solid var(--brand-primary);
  background: var(--bg-surface);
  color: var(--text-primary);
  font-size: 12.5px;
  outline: none;
}

.rename-confirm-btn,
.rename-cancel-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: 6px;
  border: none;
  background: transparent;
  cursor: pointer;
  flex-shrink: 0;
}

.rename-confirm-btn {
  color: var(--brand-primary);
}

.rename-confirm-btn:hover {
  background: var(--brand-soft);
}

.rename-cancel-btn {
  color: var(--text-muted);
}

.rename-cancel-btn:hover {
  background: var(--bg-muted);
  color: var(--text-primary);
}

.conv-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  flex-shrink: 0;
}

.action-icon-btn {
  opacity: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: 6px;
  border: none;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
  flex-shrink: 0;
  transition: opacity 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}

.conv-item:hover .action-icon-btn,
.conv-item.active .action-icon-btn,
.action-icon-btn.pin-btn.pinned {
  opacity: 1;
}

.action-icon-btn.rename-btn:hover:not(:disabled) {
  background: var(--bg-muted);
  color: var(--text-primary);
}

.action-icon-btn.pin-btn.pinned {
  color: var(--brand-primary);
}

.action-icon-btn.pin-btn:hover:not(:disabled) {
  background: var(--brand-soft);
  color: var(--brand-primary);
}

.action-icon-btn.delete-btn:hover:not(:disabled) {
  background: var(--danger-soft);
  color: var(--danger);
}

.action-icon-btn:disabled {
  opacity: 0.35;
  cursor: not-allowed;
}
</style>

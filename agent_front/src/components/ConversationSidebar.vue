<script setup lang="ts">
import { nextTick, ref } from 'vue'
import {
  Check,
  LogOut,
  Pencil,
  Pin,
  PinOff,
  Plus,
  RefreshCw,
  Trash2,
  X,
} from 'lucide-vue-next'

export interface ConversationItem {
  id: string
  title: string
  createdAt: number
  updatedAt?: number
  isDraft?: boolean
  isPinned?: boolean
}

const props = defineProps<{
  conversations: ConversationItem[]
  activeId: string | null
  pendingReplies: ReadonlyMap<string, string>
  pendingApprovals?: ReadonlyMap<string, number>
  disabled: boolean
  loading?: boolean
  error?: string | null
  busyId?: string | null
  userName?: string
  userSubtitle?: string
}>()

const emit = defineEmits<{
  select: [id: string]
  create: []
  remove: [id: string]
  togglePin: [id: string]
  rename: [id: string, title: string]
  refresh: []
  logout: []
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
  if (conv.isDraft) return '草稿'
  const ts = conv.updatedAt ?? conv.createdAt
  if (!ts) return ''
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleDateString('zh-CN', { month: '2-digit', day: '2-digit' })
}

function userInitial(): string {
  const name = props.userName?.trim()
  return name ? name.charAt(0).toUpperCase() : 'U'
}
</script>

<template>
  <aside class="conv-sidebar">
    <div class="sidebar-top">
      <div class="sidebar-brand">
        <span class="brand-mark" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none">
            <path
              d="M12 2.5v5.2m0 8.6v5.2M2.5 12h5.2m8.6 0h5.2M5.28 5.28l3.68 3.68m6.08 6.08 3.68 3.68M18.72 5.28l-3.68 3.68M8.96 15.04l-3.68 3.68"
              stroke="currentColor"
              stroke-width="2.2"
              stroke-linecap="round"
            />
          </svg>
        </span>
        <span class="brand-name">Personal Agent</span>
      </div>

      <button
        type="button"
        class="new-chat-btn"
        :disabled="disabled"
        @click="emit('create')"
      >
        <span class="new-chat-icon">
          <Plus :size="14" />
        </span>
        <span>新建对话</span>
      </button>
    </div>

    <div class="sidebar-header-row">
      <span class="sidebar-label">最近对话</span>
      <button
        type="button"
        class="refresh-btn"
        title="刷新列表"
        :disabled="disabled || loading"
        @click="emit('refresh')"
      >
        <RefreshCw :size="12" :class="{ spin: loading }" />
      </button>
    </div>

    <div v-if="error" class="sidebar-error">{{ error }}</div>

    <div v-if="loading && conversations.length === 0" class="sidebar-loading">
      正在加载历史对话...
    </div>

    <div v-else-if="!loading && conversations.length === 0" class="sidebar-empty">
      暂无对话记录，点击上方「新建对话」开始
    </div>

    <div v-else class="conv-list">
      <div
        v-for="conv in conversations"
        :key="conv.id"
        class="conv-item"
        :class="{ active: conv.id === activeId, pinned: Boolean(conv.isPinned), disabled }"
        @click="!disabled && editingId !== conv.id && emit('select', conv.id)"
      >
        <div class="conv-info">
          <div v-if="editingId === conv.id" class="rename-row" @click.stop>
            <input
              ref="renameInputRef"
              v-model="editingTitle"
              type="text"
              class="rename-input"
              maxlength="80"
              placeholder="输入对话标题"
              @keydown.enter.prevent="commitRename(conv)"
              @keydown.esc.prevent="cancelRename"
            />
            <button
              type="button"
              class="rename-confirm-btn"
              title="保存"
              @click.stop="commitRename(conv)"
            >
              <Check :size="13" />
            </button>
            <button
              type="button"
              class="rename-cancel-btn"
              title="取消"
              @click.stop="cancelRename"
            >
              <X :size="13" />
            </button>
          </div>

          <div v-else class="conv-title-row">
            <Pin v-if="conv.isPinned" :size="12" class="pin-inline-icon" />
            <div
              class="conv-title"
              :title="conv.title"
              @dblclick.stop="!disabled && !conv.isDraft && busyId !== conv.id && startRename(conv)"
            >
              {{ conv.title }}
            </div>
            <span
              v-if="(pendingApprovals?.get(conv.id) ?? 0) > 0"
              class="conv-approval-badge"
              :title="`有 ${pendingApprovals?.get(conv.id)} 条待审批`"
            >
              待审批 {{ pendingApprovals?.get(conv.id) }}
            </span>
            <span class="conv-date" :class="{ draft: conv.isDraft }">
              {{ pendingReplies.has(conv.id) ? '新回复' : formatTimeLabel(conv) }}
            </span>
          </div>
        </div>

        <div v-if="editingId !== conv.id" class="conv-actions">
          <button
            type="button"
            class="action-icon-btn rename-btn"
            :title="conv.isDraft ? '发送首条消息后可重命名' : '重命名'"
            :disabled="disabled || Boolean(conv.isDraft) || busyId === conv.id"
            @click.stop="startRename(conv)"
          >
            <Pencil :size="12" />
          </button>
          <button
            type="button"
            class="action-icon-btn pin-btn"
            :class="{ pinned: conv.isPinned }"
            :title="conv.isDraft ? '发送首条消息后可置顶' : conv.isPinned ? '取消置顶' : '置顶'"
            :disabled="disabled || Boolean(conv.isDraft) || busyId === conv.id"
            @click.stop="emit('togglePin', conv.id)"
          >
            <PinOff v-if="conv.isPinned" :size="12" />
            <Pin v-else :size="12" />
          </button>
          <button
            type="button"
            class="action-icon-btn delete-btn"
            :title="conv.isDraft ? '删除草稿' : '删除对话'"
            :disabled="disabled || busyId === conv.id"
            @click.stop="emit('remove', conv.id)"
          >
            <Trash2 :size="12" />
          </button>
        </div>
      </div>
    </div>

    <div class="sidebar-footer">
      <div class="user-card">
        <span class="user-avatar">{{ userInitial() }}</span>
        <div class="user-meta">
          <div class="user-name">{{ userName || '当前用户' }}</div>
          <div v-if="userSubtitle" class="user-sub">{{ userSubtitle }}</div>
        </div>
      </div>
      <button
        type="button"
        class="logout-icon-btn"
        title="退出登录"
        @click="emit('logout')"
      >
        <LogOut :size="15" />
      </button>
    </div>
  </aside>
</template>

<style scoped>
.conv-sidebar {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: var(--bg-sidebar);
  border-right: 1px solid var(--border-subtle);
  min-width: 0;
  user-select: none;
}

.sidebar-top {
  padding: 14px 12px 8px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.sidebar-brand {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 2px 4px;
}

.brand-mark {
  width: 26px;
  height: 26px;
  border-radius: 8px;
  background: var(--brand-soft);
  color: var(--brand-primary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.brand-name {
  font-family: var(--font-serif);
  font-size: 15.5px;
  font-weight: 600;
  color: var(--text-primary);
  letter-spacing: -0.01em;
}

.new-chat-btn {
  width: 100%;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 10px;
  border: 1px solid var(--border-subtle);
  background: var(--bg-surface);
  color: var(--text-primary);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease;
}

.new-chat-icon {
  width: 20px;
  height: 20px;
  border-radius: 6px;
  background: var(--brand-primary);
  color: #ffffff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.new-chat-btn:hover:not(:disabled) {
  background: #ffffff;
  border-color: var(--border-strong);
}

.new-chat-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.sidebar-header-row {
  padding: 10px 14px 4px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.sidebar-label {
  font-size: 11px;
  font-weight: 600;
  color: var(--text-muted);
  letter-spacing: 0.02em;
}

.refresh-btn {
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
}

.refresh-btn:hover:not(:disabled) {
  background: var(--bg-subtle);
  color: var(--text-primary);
}

.refresh-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.sidebar-error {
  margin: 4px 10px 6px;
  padding: 7px 9px;
  border-radius: 8px;
  background: var(--danger-soft);
  color: var(--danger);
  font-size: 11.5px;
}

.sidebar-loading,
.sidebar-empty {
  flex: 1;
  padding: 24px 16px;
  text-align: center;
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-muted);
}

.conv-list {
  flex: 1;
  overflow-y: auto;
  padding: 4px 8px 12px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.conv-item {
  position: relative;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 9px;
  border-radius: 9px;
  border: 1px solid transparent;
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease;
}

.conv-item.pinned {
  background: rgba(217, 119, 87, 0.06);
}

.conv-item:hover:not(.disabled) {
  background: #eae7de;
}

.conv-item.active,
.conv-item.pinned.active {
  background: #e5e2d8;
  border-color: var(--border-strong);
}

.conv-item.disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.conv-info {
  flex: 1;
  min-width: 0;
}

.conv-title-row {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}

.pin-inline-icon {
  color: var(--brand-primary);
  flex-shrink: 0;
}

.conv-title {
  flex: 1;
  min-width: 0;
  font-size: 13px;
  font-weight: 500;
  color: var(--text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.conv-item.active .conv-title {
  font-weight: 600;
}

.conv-date {
  flex-shrink: 0;
  font-size: 10.5px;
  color: var(--text-muted);
}

.conv-date.draft {
  color: var(--brand-hover);
  font-weight: 600;
}

.conv-approval-badge {
  flex-shrink: 0;
  font-size: 10px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--warning-soft);
  border: 1px solid #f0d7a3;
  color: var(--warning);
}

.conv-item:hover .conv-date,
.conv-item:hover .conv-approval-badge {
  display: none;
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
  background: var(--bg-subtle);
  color: var(--text-primary);
}

.conv-actions {
  display: none;
  align-items: center;
  gap: 1px;
  flex-shrink: 0;
}

.conv-item:hover .conv-actions,
.conv-item.active .conv-actions {
  display: flex;
}

.action-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: 6px;
  border: none;
  background: transparent;
  color: var(--text-secondary);
  cursor: pointer;
  flex-shrink: 0;
  transition: background-color 0.14s ease, color 0.14s ease;
}

.action-icon-btn.pin-btn.pinned {
  color: var(--brand-primary);
}

.action-icon-btn.rename-btn:hover:not(:disabled) {
  background: rgba(20, 20, 19, 0.08);
  color: var(--text-primary);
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

.sidebar-footer {
  padding: 10px 12px;
  border-top: 1px solid var(--border-subtle);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.user-card {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
}

.user-avatar {
  width: 30px;
  height: 30px;
  border-radius: 999px;
  background: var(--text-primary);
  color: var(--bg-app);
  font-size: 12.5px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.user-meta {
  min-width: 0;
}

.user-name {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.user-sub {
  font-size: 11px;
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.logout-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: 8px;
  border: none;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
  flex-shrink: 0;
}

.logout-icon-btn:hover {
  background: var(--danger-soft);
  color: var(--danger);
}
</style>

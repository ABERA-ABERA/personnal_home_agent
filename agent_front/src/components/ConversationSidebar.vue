<script setup lang="ts">
import { MessageSquare, Plus, Trash2 } from 'lucide-vue-next'

export interface ConversationItem {
  id: string
  title: string
  createdAt: number
}

defineProps<{
  conversations: ConversationItem[]
  activeId: string
  disabled: boolean
}>()

const emit = defineEmits<{
  select: [id: string]
  create: []
  remove: [id: string]
}>()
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

    <div class="sidebar-label">会话列表（固定 UUID）</div>

    <div class="conv-list">
      <div
        v-for="conv in conversations"
        :key="conv.id"
        class="conv-item"
        :class="{ active: conv.id === activeId, disabled }"
        @click="!disabled && emit('select', conv.id)"
      >
        <div class="conv-icon">
          <MessageSquare :size="14" />
        </div>
        <div class="conv-info">
          <div class="conv-title" :title="conv.title">{{ conv.title }}</div>
          <div class="conv-uuid" :title="`固定会话 ID: ${conv.id}`">
            {{ conv.id }}
          </div>
        </div>
        <button
          type="button"
          class="delete-btn"
          title="删除此对话"
          :disabled="disabled"
          @click.stop="emit('remove', conv.id)"
        >
          <Trash2 :size="13" />
        </button>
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

.sidebar-label {
  padding: 10px 12px 6px;
  font-size: 11px;
  font-weight: 600;
  color: var(--text-muted);
  text-transform: uppercase;
  letter-spacing: 0.04em;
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

.conv-item:hover:not(.disabled) {
  background: var(--bg-app);
}

.conv-item.active {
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

.conv-item.active .conv-icon {
  color: var(--brand-primary);
}

.conv-info {
  flex: 1;
  min-width: 0;
}

.conv-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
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

.delete-btn {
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
}

.conv-item:hover .delete-btn,
.conv-item.active .delete-btn {
  opacity: 1;
}

.delete-btn:hover:not(:disabled) {
  background: var(--danger-soft);
  color: var(--danger);
}

.delete-btn:disabled {
  cursor: not-allowed;
}
</style>

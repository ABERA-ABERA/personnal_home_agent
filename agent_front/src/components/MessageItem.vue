<script setup lang="ts">
import { computed } from 'vue'
import { marked } from 'marked'
import { AIMessage, type BaseMessage } from '@langchain/core/messages'
import type { AssembledToolCall } from '@langchain/vue'
import { Bot, User } from 'lucide-vue-next'
import ToolCallCard from './ToolCallCard.vue'

marked.setOptions({
  breaks: true,
  gfm: true,
})

const props = defineProps<{
  message: BaseMessage
  toolCalls: AssembledToolCall[]
  isStreamingLast: boolean
}>()

const role = computed(() => props.message.getType())

const isHuman = computed(() => role.value === 'human')
const isTool = computed(() => role.value === 'tool')
const isAi = computed(() => role.value === 'ai')

const textContent = computed(() => {
  const content = props.message.content
  if (typeof content === 'string') return content
  if (Array.isArray(content)) {
    return content
      .map((block) => {
        if (typeof block === 'string') return block
        if (block && typeof block === 'object' && 'type' in block && block.type === 'text') {
          return typeof (block as { text?: unknown }).text === 'string'
            ? (block as { text: string }).text
            : ''
        }
        return ''
      })
      .join('')
  }
  return ''
})

const renderedHtml = computed(() => {
  if (!textContent.value) return ''
  return marked.parse(textContent.value) as string
})

const matchedToolCalls = computed(() => {
  if (!isAi.value) return []
  const aiMsg = props.message as AIMessage
  const msgToolCallIds = new Set<string>()

  if (Array.isArray(aiMsg.tool_calls)) {
    for (const tc of aiMsg.tool_calls) {
      if (tc.id) msgToolCallIds.add(tc.id)
    }
  }
  if (Array.isArray(aiMsg.content)) {
    for (const block of aiMsg.content) {
      if (
        block &&
        typeof block === 'object' &&
        'type' in block &&
        block.type === 'tool_call' &&
        'id' in block &&
        typeof block.id === 'string'
      ) {
        msgToolCallIds.add(block.id)
      }
    }
  }

  if (msgToolCallIds.size === 0) return []
  return props.toolCalls.filter((tc) => msgToolCallIds.has(tc.callId))
})
</script>

<template>
  <!-- ToolMessage rows are folded into their parent AIMessage's ToolCallCard -->
  <div v-if="!isTool" class="message-row" :class="{ 'is-human': isHuman, 'is-ai': isAi }">
    <div v-if="isAi" class="avatar ai-avatar" title="AIMessage">
      <Bot :size="16" />
    </div>

    <div class="message-body" :class="{ 'human-body': isHuman, 'ai-body': isAi }">
      <div class="message-meta">
        <span class="role-label">{{ isHuman ? 'You' : 'LangChain Agent' }}</span>
        <span class="msg-type-pill">{{ message.constructor?.name || role }}</span>
      </div>

      <div v-if="isHuman" class="human-bubble">
        {{ textContent }}
      </div>

      <div v-else class="ai-content">
        <div v-if="matchedToolCalls.length > 0" class="tool-calls-stack">
          <ToolCallCard
            v-for="tc in matchedToolCalls"
            :key="tc.callId"
            :tool-call="tc"
          />
        </div>

        <div v-if="textContent" class="lc-markdown" v-html="renderedHtml" />

        <div v-if="isStreamingLast && !textContent && matchedToolCalls.length === 0" class="thinking-row">
          <span>正在思考并等待模型流式返回</span>
          <span class="streaming-cursor" />
        </div>
        <span v-else-if="isStreamingLast && textContent" class="streaming-cursor-inline">
          <span class="streaming-cursor" />
        </span>
      </div>
    </div>

    <div v-if="isHuman" class="avatar human-avatar" title="HumanMessage">
      <User :size="16" />
    </div>
  </div>
</template>

<style scoped>
.message-row {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 6px 0;
}

.message-row.is-human {
  justify-content: flex-end;
}

.avatar {
  width: 32px;
  height: 32px;
  border-radius: 9px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  margin-top: 18px;
}

.ai-avatar {
  background: #0f172a;
  color: #ffffff;
}

.human-avatar {
  background: #dbeafe;
  color: #1d4ed8;
}

.message-body {
  display: flex;
  flex-direction: column;
  gap: 5px;
  max-width: min(760px, 85%);
  min-width: 0;
}

.human-body {
  align-items: flex-end;
}

.ai-body {
  align-items: flex-start;
  flex: 1;
}

.message-meta {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 11.5px;
  color: var(--text-muted);
}

.role-label {
  font-weight: 600;
  color: var(--text-secondary);
}

.msg-type-pill {
  font-family: var(--font-mono);
  font-size: 10.5px;
  padding: 1px 6px;
  border-radius: 5px;
  background: var(--bg-muted);
  border: 1px solid var(--border-subtle);
  color: var(--text-muted);
}

.human-bubble {
  background: #1c64f2;
  color: #ffffff;
  padding: 10px 14px;
  border-radius: 14px 14px 4px 14px;
  font-size: 14.5px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}

.ai-content {
  width: 100%;
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  border-radius: 4px 14px 14px 14px;
  padding: 12px 15px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
}

.tool-calls-stack {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 10px;
}

.tool-calls-stack:last-child {
  margin-bottom: 0;
}

.thinking-row {
  display: inline-flex;
  align-items: center;
  font-size: 13.5px;
  color: var(--text-muted);
}

.streaming-cursor-inline {
  display: inline-block;
  margin-top: 2px;
}
</style>

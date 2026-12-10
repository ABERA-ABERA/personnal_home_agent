<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { marked } from 'marked'
import { AIMessage, type BaseMessage } from '@langchain/core/messages'
import type { AssembledToolCall } from '@langchain/vue'
import {
  Bot,
  Check,
  Coins,
  Copy,
  Cpu,
  Database,
  Download,
  ImageOff,
  Maximize2,
  Pin,
  PinOff,
  RotateCcw,
  Trash2,
  User,
  X,
  Zap,
} from 'lucide-vue-next'
import ToolCallCard from './ToolCallCard.vue'
import {
  formatMessagePrice,
  type ConversationMessageMeta,
  type MessageUsage,
} from '../types/message'

marked.setOptions({
  breaks: true,
  gfm: true,
})

const props = defineProps<{
  message: BaseMessage
  toolCalls: AssembledToolCall[]
  isStreamingLast: boolean
  meta?: ConversationMessageMeta
  userLabel?: string
}>()

const emit = defineEmits<{
  togglePin: [messageId: string]
  toggleDelete: [messageId: string]
}>()

const copied = ref(false)
const showSchemaInspector = ref(false)
const failedImageKeys = ref<Record<string, boolean>>({})
const previewImage = ref<{ src: string; alt: string; mimeType?: string } | null>(null)

const langChainType = computed(() => props.message.getType())
const isHuman = computed(() => langChainType.value === 'human')
const isTool = computed(() => langChainType.value === 'tool')
const isAi = computed(() => langChainType.value === 'ai')

const messageId = computed(() => props.message.id ?? '')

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

interface ImageContentData {
  [key: string]: unknown
  type: 'image' | 'image_url'
  id?: string
  url?: string
  base64?: string
  data?: string
  mime_type?: string
  mimeType?: string
  image_url?: string | { url?: string }
  file_id?: string
}

type AiSegment =
  | { kind: 'text'; key: string; html: string }
  | {
      kind: 'image'
      key: string
      block: ImageContentData
      src: string | null
      mimeType?: string
      sourceLabel: string
      fileId?: string
    }

const imageBlocks = computed<ImageContentData[]>(() => {
  const content = props.message.content
  if (!Array.isArray(content)) return []
  return content.filter((block): block is ImageContentData => {
    if (typeof block !== 'object' || block === null || !('type' in block)) return false
    return block.type === 'image' || block.type === 'image_url'
  })
})

function imageSource(block: ImageContentData): string | null {
  const imageUrl =
    typeof block.image_url === 'string'
      ? block.image_url
      : block.image_url?.url
  if (block.url || imageUrl) return block.url ?? imageUrl ?? null
  const rawBase64 = typeof block.base64 === 'string' ? block.base64 : block.data
  if (rawBase64) {
    if (rawBase64.startsWith('data:')) return rawBase64
    const rawMime = block.mime_type ?? block.mimeType
    const mimeType = rawMime?.startsWith('image/') ? rawMime : 'image/png'
    return `data:${mimeType};base64,${rawBase64}`
  }
  return null
}

function resolveMimeType(block: ImageContentData): string | undefined {
  const raw = block.mime_type ?? block.mimeType
  if (typeof raw === 'string' && raw.startsWith('image/')) return raw
  const src = imageSource(block)
  if (src?.startsWith('data:image/')) {
    return src.slice(5).split(';')[0]
  }
  return undefined
}

function resolveSourceLabel(block: ImageContentData): string {
  const mime = resolveMimeType(block)
  if (mime) return mime
  if (block.url || block.image_url) return 'URL'
  if (block.base64 || block.data) return 'Base64'
  return 'Image'
}

function downloadFilename(mimeType: string | undefined, idx: number): string {
  const ext = mimeType?.split('/')[1]?.split('+')[0] || 'png'
  return `agent-image-${idx + 1}.${ext}`
}

function markImageError(key: string): void {
  failedImageKeys.value[key] = true
}

function openPreview(src: string | null, alt: string, mimeType?: string): void {
  if (!src) return
  previewImage.value = { src, alt, mimeType }
}

function handleEscapeKey(e: KeyboardEvent): void {
  if (e.key === 'Escape' && previewImage.value) {
    previewImage.value = null
  }
}

onMounted(() => {
  window.addEventListener('keydown', handleEscapeKey)
})

onUnmounted(() => {
  window.removeEventListener('keydown', handleEscapeKey)
})

const resolvedMeta = computed<ConversationMessageMeta>(() => {
  const kwMeta = props.message.additional_kwargs?.conversation_message as
    | Partial<ConversationMessageMeta>
    | undefined
  const aiUsage = isAi.value
    ? ((props.message as AIMessage).usage_metadata as MessageUsage | undefined)
    : undefined

  const base: Partial<ConversationMessageMeta> = props.meta ?? {}
  return {
    id: base.id ?? kwMeta?.id ?? (messageId.value || 'pending'),
    user_id: base.user_id ?? kwMeta?.user_id ?? null,
    role: base.role ?? kwMeta?.role ?? (isHuman.value ? 0 : 1),
    thread_id: base.thread_id ?? kwMeta?.thread_id ?? '',
    session_seq: base.session_seq ?? kwMeta?.session_seq ?? 0,
    price: base.price !== undefined ? base.price : (kwMeta?.price ?? null),
    usage: base.usage ?? kwMeta?.usage ?? aiUsage ?? null,
    cache_hit: base.cache_hit !== undefined ? base.cache_hit : (kwMeta?.cache_hit ?? null),
    is_pinned: base.is_pinned ?? kwMeta?.is_pinned ?? false,
    is_deleted: base.is_deleted ?? kwMeta?.is_deleted ?? false,
    created_at: base.created_at ?? kwMeta?.created_at ?? '',
  }
})

const aiContentSegments = computed<AiSegment[]>(() => {
  const content = props.message.content
  if (typeof content === 'string') {
    return content ? [{ kind: 'text', key: 'text-0', html: marked.parse(content) as string }] : []
  }
  if (!Array.isArray(content)) return []

  const segments: AiSegment[] = []
  let textBuffer = ''
  let textIdx = 0

  const flushText = () => {
    if (!textBuffer) return
    segments.push({
      kind: 'text',
      key: `text-${textIdx++}`,
      html: marked.parse(textBuffer) as string,
    })
    textBuffer = ''
  }

  content.forEach((rawBlock, idx) => {
    if (typeof rawBlock === 'string') {
      textBuffer += rawBlock
      return
    }
    if (!rawBlock || typeof rawBlock !== 'object' || !('type' in rawBlock)) return
    if (rawBlock.type === 'text') {
      const text = typeof (rawBlock as { text?: unknown }).text === 'string'
        ? (rawBlock as { text: string }).text
        : ''
      textBuffer += text
      return
    }
    if (rawBlock.type === 'image' || rawBlock.type === 'image_url') {
      flushText()
      const imgBlock = rawBlock as ImageContentData
      const key = `img-${imgBlock.id ?? idx}`
      segments.push({
        kind: 'image',
        key,
        block: imgBlock,
        src: imageSource(imgBlock),
        mimeType: resolveMimeType(imgBlock),
        sourceLabel: resolveSourceLabel(imgBlock),
        fileId: typeof imgBlock.file_id === 'string' ? imgBlock.file_id : undefined,
      })
    }
  })

  flushText()
  return segments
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

const formattedTime = computed(() => {
  if (!resolvedMeta.value.created_at) return ''
  const date = new Date(resolvedMeta.value.created_at)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleTimeString('zh-CN', { hour12: false })
})

const formattedPrice = computed(() => formatMessagePrice(resolvedMeta.value.price))

const usageSummary = computed(() => {
  const u = resolvedMeta.value.usage
  if (!u) return null
  const input = typeof u.input_tokens === 'number' ? u.input_tokens : null
  const output = typeof u.output_tokens === 'number' ? u.output_tokens : null
  const total =
    typeof u.total_tokens === 'number'
      ? u.total_tokens
      : input !== null || output !== null
        ? (input ?? 0) + (output ?? 0)
        : null
  if (input === null && output === null && total === null) return null
  return { input, output, total }
})

const cacheStatus = computed(() => {
  const hit = resolvedMeta.value.cache_hit
  if (hit === true) return { label: '缓存命中', cls: 'cache-hit' }
  if (hit === false) return { label: '未命中缓存', cls: 'cache-miss' }
  return null
})

const hasTelemetry = computed(
  () => Boolean(usageSummary.value || formattedPrice.value !== null || cacheStatus.value),
)

const schemaRows = computed(() => [
  { col: 'id', type: 'UUID', val: resolvedMeta.value.id },
  { col: 'user_id', type: 'UUID', val: resolvedMeta.value.user_id ?? 'NULL' },
  {
    col: 'role',
    type: 'SMALLINT',
    val: `${resolvedMeta.value.role} (${resolvedMeta.value.role === 0 ? '用户' : 'Agent'})`,
  },
  { col: 'thread_id', type: 'VARCHAR(255)', val: resolvedMeta.value.thread_id || 'NULL' },
  { col: 'session_seq', type: 'BIGINT', val: String(resolvedMeta.value.session_seq || '—') },
  { col: 'price', type: 'NUMERIC(18,8)', val: formattedPrice.value ?? 'NULL' },
  {
    col: 'usage',
    type: 'JSONB',
    val: resolvedMeta.value.usage ? JSON.stringify(resolvedMeta.value.usage) : 'NULL',
  },
  {
    col: 'cache_hit',
    type: 'BOOLEAN',
    val:
      resolvedMeta.value.cache_hit === null
        ? 'NULL'
        : String(resolvedMeta.value.cache_hit),
  },
  { col: 'is_pinned', type: 'BOOLEAN', val: String(resolvedMeta.value.is_pinned) },
  { col: 'is_deleted', type: 'BOOLEAN', val: String(resolvedMeta.value.is_deleted) },
  { col: 'created_at', type: 'TIMESTAMPTZ', val: resolvedMeta.value.created_at || 'NULL' },
])

async function handleCopy(): Promise<void> {
  if (!textContent.value) return
  try {
    await navigator.clipboard.writeText(textContent.value)
    copied.value = true
    setTimeout(() => {
      copied.value = false
    }, 1500)
  } catch {
    // ignore clipboard errors
  }
}
</script>

<template>
  <!-- ToolMessage rows are folded into their parent AIMessage's ToolCallCard -->
  <div
    v-if="!isTool"
    class="message-row"
    :class="{
      'is-human': isHuman,
      'is-ai': isAi,
      'is-pinned': resolvedMeta.is_pinned,
      'is-deleted': resolvedMeta.is_deleted,
    }"
  >
    <div v-if="isAi" class="avatar ai-avatar" title="Agent (role = 1)">
      <Bot :size="16" />
    </div>

    <div class="message-body" :class="{ 'human-body': isHuman, 'ai-body': isAi }">
      <div class="message-meta-bar">
        <div class="meta-left">
          <span class="role-label">
            {{ isHuman ? (userLabel || '用户') : 'LangChain Agent' }}
          </span>
          <span class="role-code-pill">role={{ resolvedMeta.role }}</span>
          <span v-if="resolvedMeta.session_seq > 0" class="seq-pill" title="ConversationMessage.session_seq">
            #{{ resolvedMeta.session_seq }}
          </span>
          <span v-if="formattedTime" class="time-text" :title="resolvedMeta.created_at">
            {{ formattedTime }}
          </span>
          <span v-if="resolvedMeta.is_pinned" class="pinned-badge">
            <Pin :size="11" />
            置顶
          </span>
          <span v-if="resolvedMeta.is_deleted" class="deleted-badge">
            已软删除
          </span>
        </div>

        <div class="meta-actions">
          <button
            v-if="textContent"
            type="button"
            class="msg-action-btn"
            :title="copied ? '已复制' : '复制消息内容'"
            @click="handleCopy"
          >
            <Check v-if="copied" :size="13" />
            <Copy v-else :size="13" />
          </button>

          <button
            v-if="messageId"
            type="button"
            class="msg-action-btn"
            :class="{ active: resolvedMeta.is_pinned }"
            :title="resolvedMeta.is_pinned ? '取消置顶 (is_pinned=false)' : '置顶消息 (is_pinned=true)'"
            @click="emit('togglePin', messageId)"
          >
            <PinOff v-if="resolvedMeta.is_pinned" :size="13" />
            <Pin v-else :size="13" />
          </button>

          <button
            type="button"
            class="msg-action-btn"
            :class="{ active: showSchemaInspector }"
            title="查看 ConversationMessage 表字段"
            @click="showSchemaInspector = !showSchemaInspector"
          >
            <Database :size="13" />
          </button>

          <button
            v-if="messageId"
            type="button"
            class="msg-action-btn danger-action"
            :title="resolvedMeta.is_deleted ? '恢复消息 (is_deleted=false)' : '软删除消息 (is_deleted=true)'"
            @click="emit('toggleDelete', messageId)"
          >
            <RotateCcw v-if="resolvedMeta.is_deleted" :size="13" />
            <Trash2 v-else :size="13" />
          </button>
        </div>
      </div>

      <div v-if="isHuman" class="human-bubble">
        <span v-if="textContent">{{ textContent }}</span>
        <div v-if="imageBlocks.length" class="message-images">
          <template v-for="(block, index) in imageBlocks" :key="block.id ?? index">
            <img
              v-if="imageSource(block) && !failedImageKeys[`human-${block.id ?? index}`]"
              class="message-image clickable"
              :src="imageSource(block) ?? undefined"
              alt="消息图片"
              loading="lazy"
              @click="openPreview(imageSource(block), '消息图片', resolveMimeType(block))"
              @error="markImageError(`human-${block.id ?? index}`)"
            />
            <span v-else class="image-unavailable">
              <ImageOff :size="13" />
              图片文件{{ block.file_id ? ` (${block.file_id})` : '' }}暂不可预览
            </span>
          </template>
        </div>
      </div>

      <div v-else class="ai-content">
        <div v-if="matchedToolCalls.length > 0" class="tool-calls-stack">
          <ToolCallCard
            v-for="tc in matchedToolCalls"
            :key="tc.callId"
            :tool-call="tc"
          />
        </div>

        <template v-for="(seg, segIdx) in aiContentSegments" :key="seg.key">
          <div v-if="seg.kind === 'text'" class="lc-markdown" v-html="seg.html" />
          <div v-else class="message-image-card">
            <img
              v-if="seg.src && !failedImageKeys[seg.key]"
              class="message-image clickable"
              :src="seg.src"
              alt="Agent 返回的图片"
              loading="lazy"
              @click="openPreview(seg.src, 'Agent 返回的图片', seg.mimeType)"
              @error="markImageError(seg.key)"
            />
            <div v-else class="image-unavailable-box">
              <ImageOff :size="15" />
              <span>
                图片{{ seg.fileId ? ` (${seg.fileId})` : '' }}加载失败或暂不可预览
              </span>
            </div>

            <div class="image-card-footer">
              <span class="image-meta-badge">{{ seg.sourceLabel }}</span>
              <div v-if="seg.src && !failedImageKeys[seg.key]" class="image-card-actions">
                <button
                  type="button"
                  class="image-action-btn"
                  title="查看大图"
                  @click="openPreview(seg.src, 'Agent 返回的图片', seg.mimeType)"
                >
                  <Maximize2 :size="12" />
                  <span>查看大图</span>
                </button>
                <a
                  class="image-action-btn"
                  :href="seg.src"
                  :download="downloadFilename(seg.mimeType, segIdx)"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  <Download :size="12" />
                  <span>下载</span>
                </a>
              </div>
            </div>
          </div>
        </template>

        <div
          v-if="isStreamingLast && aiContentSegments.length === 0 && matchedToolCalls.length === 0"
          class="thinking-row"
        >
          <span>正在思考并等待模型流式返回</span>
          <span class="streaming-cursor" />
        </div>
        <span v-else-if="isStreamingLast && aiContentSegments.length > 0" class="streaming-cursor-inline">
          <span class="streaming-cursor" />
        </span>

        <!-- ConversationMessage telemetry footer for AI messages -->
        <div v-if="hasTelemetry && !isStreamingLast" class="telemetry-bar">
          <span v-if="usageSummary" class="telemetry-pill" title="ConversationMessage.usage">
            <Cpu :size="12" />
            <span>
              Tokens: {{ usageSummary.total?.toLocaleString() ?? '—' }}
              <template v-if="usageSummary.input !== null || usageSummary.output !== null">
                (入 {{ usageSummary.input ?? 0 }} / 出 {{ usageSummary.output ?? 0 }})
              </template>
            </span>
          </span>

          <span v-if="formattedPrice !== null" class="telemetry-pill price-pill" title="ConversationMessage.price">
            <Coins :size="12" />
            <span>费用: {{ formattedPrice }}</span>
          </span>

          <span
            v-if="cacheStatus"
            class="telemetry-pill"
            :class="cacheStatus.cls"
            title="ConversationMessage.cache_hit"
          >
            <Zap :size="12" />
            <span>{{ cacheStatus.label }}</span>
          </span>
        </div>
      </div>

      <!-- Expandable ConversationMessage row inspector -->
      <div v-if="showSchemaInspector" class="schema-card">
        <div class="schema-card-title">
          <Database :size="12" />
          <span>public."ConversationMessage" 字段视图</span>
        </div>
        <div class="schema-grid">
          <div v-for="row in schemaRows" :key="row.col" class="schema-row">
            <span class="schema-col">{{ row.col }}</span>
            <span class="schema-type">{{ row.type }}</span>
            <code class="schema-val">{{ row.val }}</code>
          </div>
        </div>
      </div>
    </div>

    <div v-if="isHuman" class="avatar human-avatar" title="用户 (role = 0)">
      <User :size="16" />
    </div>

    <Teleport to="body">
      <div
        v-if="previewImage"
        class="lightbox-backdrop"
        @click="previewImage = null"
      >
        <div class="lightbox-dialog" @click.stop>
          <button
            type="button"
            class="lightbox-close"
            title="关闭预览 (Esc)"
            @click="previewImage = null"
          >
            <X :size="18" />
          </button>
          <img
            class="lightbox-img"
            :src="previewImage.src"
            :alt="previewImage.alt"
          />
        </div>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.message-row {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 8px 10px;
  border-radius: 14px;
  transition: background-color 0.15s ease;
}

.message-row:hover {
  background: rgba(15, 23, 42, 0.02);
}

.message-row.is-pinned {
  background: rgba(254, 243, 199, 0.35);
}

.message-row.is-deleted {
  opacity: 0.62;
}

.message-row.is-human {
  justify-content: flex-end;
}

.avatar {
  width: 34px;
  height: 34px;
  border-radius: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  margin-top: 22px;
  box-shadow: 0 2px 6px rgba(15, 23, 42, 0.08);
}

.ai-avatar {
  background: linear-gradient(135deg, #0f172a, #1e293b);
  color: #ffffff;
}

.human-avatar {
  background: linear-gradient(135deg, #dbeafe, #bfdbfe);
  color: #1d4ed8;
}

.message-body {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-width: min(780px, 86%);
  min-width: 0;
}

.human-body {
  align-items: flex-end;
}

.ai-body {
  align-items: flex-start;
  flex: 1;
}

.message-meta-bar {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  font-size: 11.5px;
  color: var(--text-muted);
}

.human-body .message-meta-bar {
  flex-direction: row-reverse;
}

.meta-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.role-label {
  font-weight: 600;
  color: var(--text-secondary);
}

.role-code-pill,
.seq-pill {
  font-family: var(--font-mono);
  font-size: 10.5px;
  padding: 1px 6px;
  border-radius: 5px;
  background: var(--bg-muted);
  border: 1px solid var(--border-subtle);
  color: var(--text-muted);
}

.seq-pill {
  color: var(--brand-primary);
  background: var(--brand-soft);
  border-color: #bfdbfe;
  font-weight: 600;
}

.time-text {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-muted);
}

.pinned-badge {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 1px 6px;
  border-radius: 999px;
  background: #fef3c7;
  border: 1px solid #fcd34d;
  color: #b45309;
  font-size: 10.5px;
  font-weight: 600;
}

.deleted-badge {
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--danger-soft);
  border: 1px solid #fecaca;
  color: var(--danger);
  font-size: 10.5px;
  font-weight: 600;
}

.meta-actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  opacity: 0.45;
  transition: opacity 0.15s ease;
}

.message-row:hover .meta-actions,
.meta-actions:focus-within {
  opacity: 1;
}

.msg-action-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  border-radius: 6px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
  transition: all 0.15s ease;
}

.msg-action-btn:hover {
  background: var(--bg-surface);
  border-color: var(--border-subtle);
  color: var(--text-primary);
}

.msg-action-btn.active {
  background: var(--brand-soft);
  border-color: #bfdbfe;
  color: var(--brand-primary);
  opacity: 1;
}

.msg-action-btn.danger-action:hover {
  background: var(--danger-soft);
  border-color: #fecaca;
  color: var(--danger);
}

.human-bubble {
  background: linear-gradient(135deg, #1c64f2, #2563eb);
  color: #ffffff;
  padding: 11px 15px;
  border-radius: 16px 16px 4px 16px;
  font-size: 14.5px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
  box-shadow: 0 2px 8px rgba(28, 100, 242, 0.18);
}

.message-images {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  margin-top: 8px;
}

.message-image-card {
  margin: 10px 0;
  border: 1px solid var(--border-subtle);
  border-radius: 12px;
  background: var(--bg-app);
  padding: 8px;
  display: inline-flex;
  flex-direction: column;
  gap: 8px;
  max-width: min(100%, 560px);
}

.message-image {
  display: block;
  max-width: min(100%, 544px);
  max-height: 460px;
  object-fit: contain;
  border-radius: 8px;
  background: #ffffff;
}

.message-image.clickable {
  cursor: zoom-in;
}

.image-card-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.image-meta-badge {
  font-family: var(--font-mono);
  font-size: 10.5px;
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  color: var(--text-muted);
}

.image-card-actions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.image-action-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  border-radius: 6px;
  border: 1px solid var(--border-subtle);
  background: var(--bg-surface);
  color: var(--text-secondary);
  font-size: 11px;
  text-decoration: none;
  cursor: pointer;
}

.image-action-btn:hover {
  background: var(--bg-muted);
  color: var(--text-primary);
}

.image-unavailable,
.image-unavailable-box {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--text-muted);
  padding: 6px 8px;
}

.lightbox-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1000;
  background: rgba(15, 23, 42, 0.78);
  backdrop-filter: blur(4px);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
}

.lightbox-dialog {
  position: relative;
  max-width: 92vw;
  max-height: 90vh;
}

.lightbox-close {
  position: absolute;
  top: -14px;
  right: -14px;
  width: 32px;
  height: 32px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.25);
  background: #0f172a;
  color: #ffffff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}

.lightbox-img {
  display: block;
  max-width: 90vw;
  max-height: 86vh;
  border-radius: 12px;
  background: #ffffff;
  box-shadow: 0 20px 50px rgba(0, 0, 0, 0.45);
}

.message-row.is-deleted .human-bubble {
  text-decoration: line-through;
}

.ai-content {
  width: 100%;
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  border-radius: 4px 16px 16px 16px;
  padding: 13px 16px;
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
}

.message-row.is-pinned .ai-content {
  border-color: #fcd34d;
}

.message-row.is-deleted .ai-content {
  border-style: dashed;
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

.telemetry-bar {
  margin-top: 10px;
  padding-top: 9px;
  border-top: 1px dashed var(--border-subtle);
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.telemetry-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--bg-app);
  border: 1px solid var(--border-subtle);
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-secondary);
}

.price-pill {
  color: #b45309;
  background: #fffbeb;
  border-color: #fde68a;
}

.telemetry-pill.cache-hit {
  color: var(--success);
  background: var(--success-soft);
  border-color: #bbf7d0;
}

.telemetry-pill.cache-miss {
  color: var(--text-muted);
  background: var(--bg-muted);
}

.schema-card {
  width: 100%;
  background: #0f172a;
  color: #e2e8f0;
  border: 1px solid #1e293b;
  border-radius: 10px;
  padding: 10px 12px;
  font-size: 11.5px;
}

.schema-card-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
  color: #93c5fd;
  margin-bottom: 8px;
  font-family: var(--font-mono);
}

.schema-grid {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.schema-row {
  display: grid;
  grid-template-columns: 105px 100px minmax(0, 1fr);
  gap: 8px;
  align-items: baseline;
  padding: 2px 0;
  border-bottom: 1px solid rgba(51, 65, 85, 0.45);
}

.schema-row:last-child {
  border-bottom: none;
}

.schema-col {
  font-family: var(--font-mono);
  color: #f8fafc;
  font-weight: 600;
}

.schema-type {
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: #94a3b8;
}

.schema-val {
  font-family: var(--font-mono);
  color: #86efac;
  word-break: break-all;
}
</style>

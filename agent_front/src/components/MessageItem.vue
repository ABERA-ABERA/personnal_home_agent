<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { marked } from 'marked'
import { AIMessage, type BaseMessage } from '@langchain/core/messages'
import type { AssembledToolCall } from '@langchain/vue'
import {
  Check,
  Coins,
  Copy,
  Cpu,
  Download,
  ImageOff,
  Maximize2,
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

const copied = ref(false)
const failedImageKeys = ref<Record<string, boolean>>({})
const previewImage = ref<{ src: string; alt: string; mimeType?: string } | null>(null)

const langChainType = computed(() => props.message.getType())
const isHuman = computed(() => langChainType.value === 'human')
const isTool = computed(() => langChainType.value === 'tool')
const isAi = computed(() => langChainType.value === 'ai')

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
  if (block.url || block.image_url) return '图片链接'
  if (block.base64 || block.data) return '图片'
  return '图片'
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

const resolvedMeta = computed<Partial<ConversationMessageMeta>>(() => {
  const kwMeta = props.message.additional_kwargs?.conversation_message as
    | Partial<ConversationMessageMeta>
    | undefined
  const aiUsage = isAi.value
    ? ((props.message as AIMessage).usage_metadata as MessageUsage | undefined)
    : undefined

  const base: Partial<ConversationMessageMeta> = props.meta ?? {}
  return {
    price: base.price !== undefined ? base.price : (kwMeta?.price ?? null),
    usage: base.usage ?? kwMeta?.usage ?? aiUsage ?? null,
    cache_hit: base.cache_hit !== undefined ? base.cache_hit : (kwMeta?.cache_hit ?? null),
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
  return date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false })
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
    }"
  >
    <div v-if="isAi" class="ai-mark" title="Personal Agent" aria-hidden="true">
      <svg viewBox="0 0 24 24" width="15" height="15" fill="none">
        <path
          d="M12 2.5v5.2m0 8.6v5.2M2.5 12h5.2m8.6 0h5.2M5.28 5.28l3.68 3.68m6.08 6.08 3.68 3.68M18.72 5.28l-3.68 3.68M8.96 15.04l-3.68 3.68"
          stroke="currentColor"
          stroke-width="2.2"
          stroke-linecap="round"
        />
      </svg>
    </div>

    <div class="message-body" :class="{ 'human-body': isHuman, 'ai-body': isAi }">
      <div v-if="isHuman" class="human-wrap">
        <div class="human-bubble">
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
                图片暂不可预览
              </span>
            </template>
          </div>
        </div>
        <div class="human-actions">
          <span v-if="formattedTime" class="meta-time">{{ formattedTime }}</span>
          <button
            v-if="textContent"
            type="button"
            class="msg-action-btn"
            :title="copied ? '已复制' : '复制'"
            @click="handleCopy"
          >
            <Check v-if="copied" :size="13" />
            <Copy v-else :size="13" />
          </button>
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
              alt="Agent 生成的图片"
              loading="lazy"
              @click="openPreview(seg.src, 'Agent 生成的图片', seg.mimeType)"
              @error="markImageError(seg.key)"
            />
            <div v-else class="image-unavailable-box">
              <ImageOff :size="15" />
              <span>图片暂不可预览</span>
            </div>

            <div class="image-card-footer">
              <span class="image-meta-badge">{{ seg.sourceLabel }}</span>
              <div v-if="seg.src && !failedImageKeys[seg.key]" class="image-card-actions">
                <button
                  type="button"
                  class="image-action-btn"
                  title="查看大图"
                  @click="openPreview(seg.src, 'Agent 生成的图片', seg.mimeType)"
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
          <span>正在思考</span>
          <span class="streaming-cursor" />
        </div>
        <span v-else-if="isStreamingLast && aiContentSegments.length > 0" class="streaming-cursor-inline">
          <span class="streaming-cursor" />
        </span>

        <div v-if="!isStreamingLast" class="ai-footer">
          <div class="ai-footer-actions">
            <button
              v-if="textContent"
              type="button"
              class="msg-action-btn"
              :title="copied ? '已复制' : '复制回复'"
              @click="handleCopy"
            >
              <Check v-if="copied" :size="13" />
              <Copy v-else :size="13" />
              <span class="copy-label">{{ copied ? '已复制' : '复制' }}</span>
            </button>
            <span v-if="formattedTime" class="meta-time">{{ formattedTime }}</span>
          </div>

          <div
            v-if="usageSummary || formattedPrice !== null || cacheStatus"
            class="telemetry-bar"
          >
            <span v-if="usageSummary" class="telemetry-pill">
              <Cpu :size="11" />
              <span>{{ usageSummary.total?.toLocaleString() ?? '—' }} tokens</span>
            </span>
            <span v-if="formattedPrice !== null" class="telemetry-pill">
              <Coins :size="11" />
              <span>¥{{ formattedPrice }}</span>
            </span>
            <span v-if="cacheStatus" class="telemetry-pill" :class="cacheStatus.cls">
              <Zap :size="11" />
              <span>{{ cacheStatus.label }}</span>
            </span>
          </div>
        </div>
      </div>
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
  gap: 14px;
  padding: 6px 0;
}

.message-row.is-human {
  justify-content: flex-end;
}

.ai-mark {
  width: 28px;
  height: 28px;
  border-radius: 999px;
  background: var(--brand-soft);
  border: 1px solid var(--brand-border);
  color: var(--brand-primary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  margin-top: 2px;
}

.message-body {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.human-body {
  align-items: flex-end;
  max-width: min(640px, 84%);
}

.ai-body {
  align-items: flex-start;
  flex: 1;
}

.human-wrap {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 4px;
}

.human-bubble {
  background: var(--bg-muted);
  color: var(--text-primary);
  padding: 11px 16px;
  border-radius: 18px;
  font-size: 14.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.human-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0 4px;
  opacity: 0;
  transition: opacity 0.15s ease;
}

.message-row.is-human:hover .human-actions,
.human-actions:focus-within {
  opacity: 1;
}

.meta-time {
  font-size: 11px;
  color: var(--text-muted);
}

.msg-action-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 7px;
  border-radius: 7px;
  border: none;
  background: transparent;
  color: var(--text-muted);
  font-size: 11.5px;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease;
}

.msg-action-btn:hover {
  background: var(--bg-muted);
  color: var(--text-primary);
}

.ai-content {
  width: 100%;
  padding: 2px 0;
}

.tool-calls-stack {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 12px;
}

.tool-calls-stack:last-child {
  margin-bottom: 0;
}

.thinking-row {
  display: inline-flex;
  align-items: center;
  font-size: 14px;
  color: var(--text-muted);
}

.streaming-cursor-inline {
  display: inline-block;
  margin-top: 2px;
}

.ai-footer {
  margin-top: 8px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.ai-footer-actions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  opacity: 0;
  transition: opacity 0.15s ease;
}

.message-row.is-ai:hover .ai-footer-actions,
.ai-footer-actions:focus-within {
  opacity: 1;
}

.telemetry-bar {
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
  background: var(--bg-muted);
  color: var(--text-muted);
  font-size: 11px;
}

.telemetry-pill.cache-hit {
  color: var(--success);
  background: var(--success-soft);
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
  border-radius: 14px;
  background: var(--bg-surface);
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
  border-radius: 9px;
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
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--bg-muted);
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
  border-radius: 7px;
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
  background: rgba(20, 20, 19, 0.78);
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
  background: var(--code-bg);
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
  border-radius: 14px;
  background: #ffffff;
  box-shadow: 0 20px 50px rgba(0, 0, 0, 0.45);
}
</style>

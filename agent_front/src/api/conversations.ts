import type { ContentBlock } from '@langchain/protocol'
import { parseFastApiError } from '../composables/useAuth'
import type {
  ConversationMessageRecord,
  ConversationSessionRecord,
} from '../types/conversation'

export interface HttpApiError extends Error {
  status: number
}

function createApiError(message: string, status: number): HttpApiError {
  const error = new Error(message) as HttpApiError
  error.status = status
  return error
}

export function normalizeImageBlockRecord(
  candidate: Record<string, unknown>,
): ContentBlock | null {
  if (candidate.type !== 'image' && candidate.type !== 'image_url') {
    return null
  }
  const normalized: Record<string, unknown> = { ...candidate, type: 'image' }
  if (typeof normalized.base64 !== 'string' && typeof candidate.data === 'string') {
    normalized.base64 = candidate.data
  }
  if (typeof normalized.mime_type !== 'string' && typeof candidate.mimeType === 'string') {
    normalized.mime_type = candidate.mimeType
  }
  if (typeof normalized.url !== 'string' && candidate.image_url) {
    if (typeof candidate.image_url === 'string') {
      normalized.url = candidate.image_url
    } else if (
      typeof candidate.image_url === 'object' &&
      typeof (candidate.image_url as { url?: unknown }).url === 'string'
    ) {
      normalized.url = (candidate.image_url as { url: string }).url
    }
  }
  return normalized as ContentBlock
}

/**
 * Decodes persisted `ConversationMessage.content`:
 * - JSON `{"version": 1, "type": "multimodal", "blocks": [...]}` -> `ContentBlock[]`
 * - Otherwise plain string
 */
export function parseStoredMessageContent(rawContent: string): string | ContentBlock[] {
  const trimmed = rawContent.trim()
  if (trimmed.startsWith('{')) {
    try {
      const parsed = JSON.parse(trimmed) as {
        type?: unknown
        blocks?: unknown
      }
      if (
        parsed &&
        typeof parsed === 'object' &&
        parsed.type === 'multimodal' &&
        Array.isArray(parsed.blocks)
      ) {
        const blocks: ContentBlock[] = []
        for (const item of parsed.blocks) {
          if (!item || typeof item !== 'object') continue
          const record = item as Record<string, unknown>
          if (record.type === 'text') {
            blocks.push({
              type: 'text',
              text: typeof record.text === 'string' ? record.text : '',
            })
            continue
          }
          const img = normalizeImageBlockRecord(record)
          if (img) {
            blocks.push(img)
            continue
          }
          blocks.push(record as ContentBlock)
        }
        if (blocks.length > 0) {
          return blocks
        }
      }
    } catch {
      // Plain text content that starts with '{' falls through cleanly.
    }
  }
  return rawContent
}

export async function fetchConversations(token: string): Promise<ConversationSessionRecord[]> {
  const response = await fetch('/conversations', {
    method: 'GET',
    headers: {
      Authorization: `Bearer ${token}`,
    },
  })
  if (!response.ok) {
    const detail = await parseFastApiError(response, '加载会话列表失败')
    throw createApiError(detail, response.status)
  }
  const data = (await response.json()) as unknown
  if (!Array.isArray(data)) {
    throw createApiError('会话列表接口返回格式无效', 500)
  }
  return data as ConversationSessionRecord[]
}

export async function fetchConversationMessages(
  sessionId: string,
  token: string,
): Promise<ConversationMessageRecord[]> {
  const response = await fetch(`/conversations/${encodeURIComponent(sessionId)}/messages`, {
    method: 'GET',
    headers: {
      Authorization: `Bearer ${token}`,
    },
  })
  if (!response.ok) {
    const detail = await parseFastApiError(response, '加载会话消息失败')
    throw createApiError(detail, response.status)
  }
  const data = (await response.json()) as unknown
  if (!Array.isArray(data)) {
    throw createApiError('会话消息接口返回格式无效', 500)
  }
  return data as ConversationMessageRecord[]
}

export async function setConversationPinned(
  sessionId: string,
  isPinned: boolean,
  token: string,
): Promise<void> {
  const response = await fetch(`/conversations/${encodeURIComponent(sessionId)}/pin`, {
    method: 'PATCH',
    headers: {
      Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ is_pinned: Boolean(isPinned) }),
  })
  if (!response.ok) {
    const detail = await parseFastApiError(response, isPinned ? '置顶会话失败' : '取消置顶失败')
    throw createApiError(detail, response.status)
  }
}

export async function deleteConversation(sessionId: string, token: string): Promise<void> {
  const response = await fetch(`/conversations/${encodeURIComponent(sessionId)}`, {
    method: 'DELETE',
    headers: {
      Authorization: `Bearer ${token}`,
    },
  })
  if (!response.ok) {
    const detail = await parseFastApiError(response, '删除会话失败')
    throw createApiError(detail, response.status)
  }
}

export async function renameConversation(
  sessionId: string,
  title: string,
  token: string,
): Promise<void> {
  const trimmed = title.replace(/\0/g, '').trim()
  if (!trimmed) {
    throw createApiError('会话名称不能为空', 422)
  }
  const response = await fetch(`/conversations/${encodeURIComponent(sessionId)}/title`, {
    method: 'PATCH',
    headers: {
      Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ title: trimmed }),
  })
  if (!response.ok) {
    const detail = await parseFastApiError(response, '修改会话名称失败')
    throw createApiError(detail, response.status)
  }
}

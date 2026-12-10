export interface MessageUsage {
  input_tokens?: number
  output_tokens?: number
  total_tokens?: number
  input_token_details?: Record<string, number>
  output_token_details?: Record<string, number>
  [key: string]: unknown
}

/**
 * Mirrors `public."ConversationMessage"` in PostgreSQL / `Domain/Entity/ConversationMessage.py`.
 */
export interface ConversationMessageMeta {
  id: string
  user_id: string | null
  role: 0 | 1
  thread_id: string
  session_seq: number
  price: string | number | null
  usage: MessageUsage | null
  cache_hit: boolean | null
  is_pinned: boolean
  is_deleted: boolean
  created_at: string
}

export interface ConversationSessionVO {
  session_id: string
  title: string
  created_at: string
  updated_at: string
}

export interface ConversationMessageVO extends ConversationMessageMeta {
  content: string
}

export interface IncomingMessageMetaPatch {
  id?: string
  message_id?: string
  user_id?: string | null
  role?: 0 | 1
  thread_id?: string
  session_seq?: number
  human_session_seq?: number
  price?: string | number | null
  usage?: MessageUsage | null
  cache_hit?: boolean | null
  is_pinned?: boolean
  is_deleted?: boolean
  created_at?: string
}

export function formatMessagePrice(price: string | number | null | undefined): string | null {
  if (price === null || price === undefined || price === '') return null
  const num = typeof price === 'number' ? price : Number(price)
  if (!Number.isFinite(num)) return String(price)
  if (num === 0) return '0'
  return num.toFixed(8).replace(/\.?0+$/, '')
}

export function parseNumericPrice(price: string | number | null | undefined): number {
  if (price === null || price === undefined || price === '') return 0
  const num = typeof price === 'number' ? price : Number(price)
  return Number.isFinite(num) ? num : 0
}

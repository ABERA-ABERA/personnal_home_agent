import type { ConversationMessageMeta } from './message'

export interface ConversationSessionRecord {
  session_id: string
  title: string
  created_at: string
  updated_at: string
}

export interface ConversationMessageRecord extends ConversationMessageMeta {
  content: string
}

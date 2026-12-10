import { computed, ref } from 'vue'
import type {
  AuthSession,
  AuthUser,
  JwtClaims,
  LoginPayload,
  RegisterPayload,
  TokenResponse,
} from '../types/auth'

const SESSION_STORAGE_KEY = 'agent_front_auth_session_v2'

export function decodeJwtClaims(token: string): JwtClaims | null {
  try {
    const parts = token.split('.')
    if (parts.length !== 3) return null
    const base64 = parts[1].replace(/-/g, '+').replace(/_/g, '/')
    const padded = base64.padEnd(base64.length + ((4 - (base64.length % 4)) % 4), '=')
    const binary = atob(padded)
    const bytes = Uint8Array.from(binary, (c) => c.charCodeAt(0))
    const json = new TextDecoder('utf-8').decode(bytes)
    const parsed = JSON.parse(json) as Partial<JwtClaims>
    if (typeof parsed.sub !== 'string' || typeof parsed.exp !== 'number') return null
    return parsed as JwtClaims
  } catch {
    return null
  }
}

export async function parseFastApiError(response: Response, fallback: string): Promise<string> {
  try {
    const text = await response.text()
    if (!text) return `${fallback} (HTTP ${response.status})`
    const parsed = JSON.parse(text) as {
      detail?: string | Array<{ loc?: Array<string | number>; msg?: string }>
    }
    if (typeof parsed.detail === 'string' && parsed.detail.trim()) {
      return parsed.detail
    }
    if (Array.isArray(parsed.detail) && parsed.detail.length > 0) {
      return parsed.detail
        .map((item) => {
          const field = item.loc ? item.loc[item.loc.length - 1] : ''
          return field ? `${field}: ${item.msg ?? '格式无效'}` : (item.msg ?? '请求参数无效')
        })
        .join('；')
    }
    return text
  } catch {
    return `${fallback} (HTTP ${response.status})`
  }
}

function loadSession(): AuthSession | null {
  try {
    const raw = localStorage.getItem(SESSION_STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as AuthSession
    if (parsed && typeof parsed.token === 'string' && parsed.token && parsed.user?.id) {
      if (typeof parsed.expiresAt === 'number' && parsed.expiresAt <= Date.now()) {
        localStorage.removeItem(SESSION_STORAGE_KEY)
        return null
      }
      return parsed
    }
  } catch {
    // ignore storage errors
  }
  return null
}

function saveSession(session: AuthSession | null): void {
  try {
    if (session) {
      localStorage.setItem(SESSION_STORAGE_KEY, JSON.stringify(session))
    } else {
      localStorage.removeItem(SESSION_STORAGE_KEY)
    }
  } catch {
    // ignore storage errors
  }
}

const sessionRef = ref<AuthSession | null>(loadSession())
const authNoticeRef = ref<string | null>(null)

export function useAuth() {
  const session = computed(() => sessionRef.value)
  const currentUser = computed(() => sessionRef.value?.user ?? null)
  const token = computed(() => sessionRef.value?.token ?? null)
  const authNotice = computed(() => authNoticeRef.value)
  const isAuthenticated = computed(() => {
    const s = sessionRef.value
    if (!s?.token) return false
    if (s.expiresAt && s.expiresAt <= Date.now()) return false
    return true
  })

  function clearAuthNotice(): void {
    authNoticeRef.value = null
  }

  async function fetchUserProfile(userId: string, accessToken: string): Promise<AuthUser> {
    const response = await fetch(`/users/${encodeURIComponent(userId)}`, {
      method: 'GET',
      headers: {
        Authorization: `Bearer ${accessToken}`,
      },
    })
    if (!response.ok) {
      const detail = await parseFastApiError(response, '获取用户信息失败')
      const err = new Error(detail) as Error & { status?: number }
      err.status = response.status
      throw err
    }
    return (await response.json()) as AuthUser
  }

  async function login(payload: LoginPayload): Promise<AuthSession> {
    const username = payload.username.trim()
    const password = payload.password
    if (!username || !password) {
      throw new Error('请输入手机号或邮箱以及密码')
    }

    const body = new URLSearchParams()
    body.set('username', username)
    body.set('password', password)

    const response = await fetch('/users/login', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded',
      },
      body: body.toString(),
    })

    if (!response.ok) {
      const detail = await parseFastApiError(response, '登录失败')
      throw new Error(detail)
    }

    const tokenData = (await response.json()) as TokenResponse
    if (!tokenData.access_token) {
      throw new Error('登录响应缺少 access_token')
    }

    const claims = decodeJwtClaims(tokenData.access_token)
    if (!claims?.sub) {
      throw new Error('无法解析返回的 JWT Token 载荷')
    }

    let user: AuthUser
    try {
      user = await fetchUserProfile(claims.sub, tokenData.access_token)
    } catch {
      user = {
        id: claims.sub,
        nickname: claims.username || username,
        phone: null,
        email: null,
        avatar_url: null,
        is_banned: false,
        created_at: new Date().toISOString(),
        last_login_at: new Date().toISOString(),
      }
    }

    const nextSession: AuthSession = {
      token: tokenData.access_token,
      tokenType: tokenData.token_type || 'bearer',
      user,
      expiresAt: claims.exp * 1000,
      loggedInAt: Date.now(),
    }

    sessionRef.value = nextSession
    authNoticeRef.value = null
    saveSession(nextSession)
    return nextSession
  }

  async function register(payload: RegisterPayload): Promise<AuthSession> {
    const nickname = payload.nickname.trim()
    const phone = payload.phone?.trim() || null
    const email = payload.email?.trim() || null
    const avatarUrl = payload.avatar_url?.trim() || null
    const password = payload.password

    if (!nickname) {
      throw new Error('请输入用户昵称')
    }
    if (!phone && !email) {
      throw new Error('手机号和邮箱至少填写一项（用于后续登录）')
    }
    if (email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      throw new Error('请输入有效的邮箱地址')
    }
    if (!password) {
      throw new Error('请输入登录密码')
    }

    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
    }
    if (sessionRef.value?.token) {
      headers.Authorization = `Bearer ${sessionRef.value.token}`
    }

    const response = await fetch('/users/', {
      method: 'POST',
      headers,
      body: JSON.stringify({
        nickname,
        password,
        phone,
        email,
        avatar_url: avatarUrl,
      }),
    })

    if (!response.ok) {
      if (response.status === 401) {
        throw new Error(
          '后端注册接口 POST /users/ 当前启用了 CurrentUser 鉴权（返回 401），需在后端放开注册接口鉴权或先登录后创建用户',
        )
      }
      const detail = await parseFastApiError(response, '注册失败')
      throw new Error(detail)
    }

    const loginAccount = phone || email || ''
    return login({
      username: loginAccount,
      password,
    })
  }

  async function validateSession(): Promise<boolean> {
    const current = sessionRef.value
    if (!current) return false

    if (current.expiresAt && current.expiresAt <= Date.now()) {
      logout('登录令牌已过期，请重新登录')
      return false
    }

    try {
      const freshUser = await fetchUserProfile(current.user.id, current.token)
      const updated: AuthSession = {
        ...current,
        user: freshUser,
      }
      sessionRef.value = updated
      saveSession(updated)
      return true
    } catch (err) {
      const status = (err as { status?: number }).status
      if (status === 401 || status === 403) {
        logout(err instanceof Error ? err.message : '登录状态已失效，请重新登录')
        return false
      }
      // Keep local session if backend is temporarily unreachable (network error)
      return true
    }
  }

  function updateToken(nextToken: string): void {
    const trimmed = nextToken.trim()
    if (!sessionRef.value || !trimmed) return
    const claims = decodeJwtClaims(trimmed)
    const updated: AuthSession = {
      ...sessionRef.value,
      token: trimmed,
      expiresAt: claims?.exp ? claims.exp * 1000 : sessionRef.value.expiresAt,
    }
    sessionRef.value = updated
    saveSession(updated)
  }

  function logout(notice?: string): void {
    sessionRef.value = null
    authNoticeRef.value = notice ?? null
    saveSession(null)
  }

  return {
    session,
    currentUser,
    token,
    authNotice,
    isAuthenticated,
    clearAuthNotice,
    login,
    register,
    validateSession,
    updateToken,
    logout,
  }
}

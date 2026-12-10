export interface AuthUser {
  id: string
  nickname: string
  phone: string | null
  email: string | null
  avatar_url: string | null
  is_banned: boolean
  created_at: string
  last_login_at: string | null
}

export interface JwtClaims {
  sub: string
  username?: string
  exp: number
  jti: string
}

export interface TokenResponse {
  access_token: string
  token_type: string
}

export interface AuthSession {
  token: string
  tokenType: string
  user: AuthUser
  expiresAt: number
  loggedInAt: number
}

export interface LoginPayload {
  username: string
  password: string
}

export interface RegisterPayload {
  nickname: string
  password: string
  phone?: string
  email?: string
  avatar_url?: string
}

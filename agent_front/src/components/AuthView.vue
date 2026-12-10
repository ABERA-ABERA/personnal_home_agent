<script setup lang="ts">
import { ref } from 'vue'
import {
  AlertCircle,
  Image,
  KeyRound,
  Loader2,
  Lock,
  Mail,
  Phone,
  Sparkles,
  User,
} from 'lucide-vue-next'
import { useAuth } from '../composables/useAuth'

const { login, register, authNotice, clearAuthNotice } = useAuth()

const mode = ref<'login' | 'register'>('login')
const submitting = ref(false)
const errorMessage = ref<string | null>(null)

// Login form state (OAuth2PasswordRequestForm username = phone or email)
const loginUsername = ref('')
const loginPassword = ref('')

// Register form state (UserCreateDTO)
const regNickname = ref('')
const regPhone = ref('')
const regEmail = ref('')
const regAvatarUrl = ref('')
const regPassword = ref('')
const regConfirmPassword = ref('')

function switchMode(nextMode: 'login' | 'register'): void {
  mode.value = nextMode
  errorMessage.value = null
  clearAuthNotice()
}

async function handleLoginSubmit(): Promise<void> {
  if (submitting.value) return
  errorMessage.value = null
  clearAuthNotice()
  submitting.value = true
  try {
    await login({
      username: loginUsername.value,
      password: loginPassword.value,
    })
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : String(err)
  } finally {
    submitting.value = false
  }
}

async function handleRegisterSubmit(): Promise<void> {
  if (submitting.value) return
  errorMessage.value = null
  clearAuthNotice()

  if (regPassword.value !== regConfirmPassword.value) {
    errorMessage.value = '两次输入的密码不一致'
    return
  }

  submitting.value = true
  try {
    await register({
      nickname: regNickname.value,
      phone: regPhone.value,
      email: regEmail.value,
      avatar_url: regAvatarUrl.value,
      password: regPassword.value,
    })
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : String(err)
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="auth-page">
    <div class="auth-backdrop" />

    <div class="auth-card">
      <div class="auth-brand">
        <div class="auth-logo">
          <Sparkles :size="20" />
        </div>
        <div>
          <h1 class="auth-title">LangChain Vue · Agent Stream</h1>
          <p class="auth-subtitle">使用手机号或邮箱登录，开启多会话记忆与流式交互</p>
        </div>
      </div>

      <div class="auth-notice-bar">
        <KeyRound :size="14" />
        <span>
          已对接后端鉴权：<code>POST /users/login</code> 签发 JWT 并写入 Redis，所有请求自动携带
          <code>Authorization: Bearer &lt;token&gt;</code>
        </span>
      </div>

      <div class="auth-tabs">
        <button
          type="button"
          class="auth-tab"
          :class="{ active: mode === 'login' }"
          @click="switchMode('login')"
        >
          账号登录
        </button>
        <button
          type="button"
          class="auth-tab"
          :class="{ active: mode === 'register' }"
          @click="switchMode('register')"
        >
          注册新账号
        </button>
      </div>

      <div v-if="errorMessage || authNotice" class="auth-error">
        <AlertCircle :size="15" />
        <span>{{ errorMessage || authNotice }}</span>
      </div>

      <form v-if="mode === 'login'" class="auth-form" @submit.prevent="handleLoginSubmit">
        <label class="field">
          <span class="field-label">手机号或邮箱</span>
          <div class="input-wrap">
            <User :size="15" class="input-icon" />
            <input
              v-model="loginUsername"
              type="text"
              autocomplete="username"
              placeholder="输入注册时的手机号或邮箱"
              :disabled="submitting"
            />
          </div>
        </label>

        <label class="field">
          <span class="field-label">密码</span>
          <div class="input-wrap">
            <Lock :size="15" class="input-icon" />
            <input
              v-model="loginPassword"
              type="password"
              autocomplete="current-password"
              placeholder="输入登录密码"
              :disabled="submitting"
            />
          </div>
        </label>

        <button type="submit" class="primary-btn" :disabled="submitting">
          <Loader2 v-if="submitting" :size="16" class="spin" />
          <span>{{ submitting ? '验证登录中...' : '登录并进入工作台' }}</span>
        </button>
      </form>

      <form v-else class="auth-form" @submit.prevent="handleRegisterSubmit">
        <label class="field">
          <span class="field-label">昵称 *</span>
          <div class="input-wrap">
            <User :size="15" class="input-icon" />
            <input
              v-model="regNickname"
              type="text"
              autocomplete="nickname"
              placeholder="用户昵称（必填）"
              :disabled="submitting"
            />
          </div>
        </label>

        <div class="field-grid">
          <label class="field">
            <span class="field-label">手机号（二选一）</span>
            <div class="input-wrap">
              <Phone :size="15" class="input-icon" />
              <input
                v-model="regPhone"
                type="tel"
                autocomplete="tel"
                placeholder="13800138000"
                :disabled="submitting"
              />
            </div>
          </label>

          <label class="field">
            <span class="field-label">邮箱（二选一）</span>
            <div class="input-wrap">
              <Mail :size="15" class="input-icon" />
              <input
                v-model="regEmail"
                type="email"
                autocomplete="email"
                placeholder="alice@example.com"
                :disabled="submitting"
              />
            </div>
          </label>
        </div>

        <label class="field">
          <span class="field-label">头像地址（可选）</span>
          <div class="input-wrap">
            <Image :size="15" class="input-icon" />
            <input
              v-model="regAvatarUrl"
              type="url"
              placeholder="https://example.com/avatar.png"
              :disabled="submitting"
            />
          </div>
        </label>

        <div class="field-grid">
          <label class="field">
            <span class="field-label">密码 *</span>
            <div class="input-wrap">
              <Lock :size="15" class="input-icon" />
              <input
                v-model="regPassword"
                type="password"
                autocomplete="new-password"
                placeholder="输入密码"
                :disabled="submitting"
              />
            </div>
          </label>

          <label class="field">
            <span class="field-label">确认密码 *</span>
            <div class="input-wrap">
              <Lock :size="15" class="input-icon" />
              <input
                v-model="regConfirmPassword"
                type="password"
                autocomplete="new-password"
                placeholder="再次输入密码"
                :disabled="submitting"
              />
            </div>
          </label>
        </div>

        <button type="submit" class="primary-btn" :disabled="submitting">
          <Loader2 v-if="submitting" :size="16" class="spin" />
          <span>{{ submitting ? '注册中...' : '创建账号并登录' }}</span>
        </button>
      </form>
    </div>
  </div>
</template>

<style scoped>
.auth-page {
  position: relative;
  min-height: 100vh;
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: linear-gradient(135deg, #f8fafc 0%, #eff6ff 55%, #f1f5f9 100%);
  overflow: hidden;
}

.auth-backdrop {
  position: absolute;
  inset: 0;
  background-image: radial-gradient(rgba(28, 100, 242, 0.08) 1px, transparent 1px);
  background-size: 24px 24px;
  pointer-events: none;
}

.auth-card {
  position: relative;
  width: 100%;
  max-width: 470px;
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  border-radius: 18px;
  padding: 28px;
  box-shadow: 0 18px 40px rgba(15, 23, 42, 0.08);
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.auth-brand {
  display: flex;
  align-items: center;
  gap: 12px;
}

.auth-logo {
  width: 42px;
  height: 42px;
  border-radius: 12px;
  background: linear-gradient(135deg, #0f172a, #1c64f2);
  color: #ffffff;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.auth-title {
  margin: 0;
  font-size: 17px;
  font-weight: 700;
  color: var(--text-primary);
}

.auth-subtitle {
  margin: 3px 0 0;
  font-size: 12.5px;
  color: var(--text-muted);
}

.auth-notice-bar {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 9px 12px;
  border-radius: 10px;
  background: var(--brand-soft);
  border: 1px solid #bfdbfe;
  color: #1e40af;
  font-size: 12px;
  line-height: 1.5;
}

.auth-notice-bar svg {
  flex-shrink: 0;
  margin-top: 2px;
}

.auth-notice-bar code {
  font-family: var(--font-mono);
  font-size: 11px;
  background: rgba(255, 255, 255, 0.7);
  padding: 1px 4px;
  border-radius: 4px;
}

.auth-tabs {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
  padding: 4px;
  border-radius: 10px;
  background: var(--bg-muted);
}

.auth-tab {
  padding: 8px 12px;
  border-radius: 7px;
  border: none;
  background: transparent;
  color: var(--text-secondary);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s ease;
}

.auth-tab.active {
  background: var(--bg-surface);
  color: var(--text-primary);
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
}

.auth-error {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 9px 12px;
  border-radius: 9px;
  background: var(--danger-soft);
  border: 1px solid #fecaca;
  color: var(--danger);
  font-size: 12.5px;
  line-height: 1.5;
}

.auth-error svg {
  flex-shrink: 0;
  margin-top: 2px;
}

.auth-form {
  display: flex;
  flex-direction: column;
  gap: 13px;
}

.field-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.field-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
}

.input-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 11px;
  height: 38px;
  border-radius: 9px;
  border: 1px solid var(--border-strong);
  background: var(--bg-surface);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.input-wrap:focus-within {
  border-color: var(--brand-primary);
  box-shadow: 0 0 0 3px rgba(28, 100, 242, 0.12);
}

.input-icon {
  color: var(--text-muted);
  flex-shrink: 0;
}

.input-wrap input {
  flex: 1;
  min-width: 0;
  border: none;
  outline: none;
  background: transparent;
  font-size: 13.5px;
  color: var(--text-primary);
}

.primary-btn {
  margin-top: 4px;
  height: 40px;
  border-radius: 10px;
  border: none;
  background: var(--brand-primary);
  color: #ffffff;
  font-size: 13.5px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  cursor: pointer;
  transition: background-color 0.15s ease;
}

.primary-btn:hover:not(:disabled) {
  background: #1d4ed8;
}

.primary-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

@media (max-width: 520px) {
  .field-grid {
    grid-template-columns: 1fr;
  }
}
</style>

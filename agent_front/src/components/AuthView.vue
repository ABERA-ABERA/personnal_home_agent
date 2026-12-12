<script setup lang="ts">
import { ref } from 'vue'
import {
  AlertCircle,
  Image,
  Loader2,
  Lock,
  Mail,
  Phone,
  User,
} from 'lucide-vue-next'
import { useAuth } from '../composables/useAuth'

const { login, register, authNotice, clearAuthNotice } = useAuth()

const mode = ref<'login' | 'register'>('login')
const submitting = ref(false)
const errorMessage = ref<string | null>(null)

const loginUsername = ref('')
const loginPassword = ref('')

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
    <div class="auth-card">
      <div class="auth-brand">
        <div class="auth-logo" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="22" height="22" fill="none">
            <path
              d="M12 2.5v5.2m0 8.6v5.2M2.5 12h5.2m8.6 0h5.2M5.28 5.28l3.68 3.68m6.08 6.08 3.68 3.68M18.72 5.28l-3.68 3.68M8.96 15.04l-3.68 3.68"
              stroke="currentColor"
              stroke-width="2.1"
              stroke-linecap="round"
            />
          </svg>
        </div>
        <div>
          <h1 class="auth-title">Personal Agent</h1>
          <p class="auth-subtitle">登录或创建账号，开始你的个人智能对话</p>
        </div>
      </div>

      <div class="auth-tabs">
        <button
          type="button"
          class="auth-tab"
          :class="{ active: mode === 'login' }"
          @click="switchMode('login')"
        >
          登录
        </button>
        <button
          type="button"
          class="auth-tab"
          :class="{ active: mode === 'register' }"
          @click="switchMode('register')"
        >
          注册账号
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
          <span>{{ submitting ? '登录中...' : '继续' }}</span>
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
              placeholder="怎么称呼你"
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
          <span>{{ submitting ? '注册中...' : '创建账号并进入' }}</span>
        </button>
      </form>
    </div>
  </div>
</template>

<style scoped>
.auth-page {
  min-height: 100vh;
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: var(--bg-app);
}

.auth-card {
  width: 100%;
  max-width: 440px;
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  border-radius: 20px;
  padding: 32px 30px;
  box-shadow: 0 10px 34px rgba(20, 20, 19, 0.06);
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.auth-brand {
  display: flex;
  align-items: center;
  gap: 13px;
}

.auth-logo {
  width: 42px;
  height: 42px;
  border-radius: 12px;
  background: var(--brand-soft);
  border: 1px solid var(--brand-border);
  color: var(--brand-primary);
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.auth-title {
  margin: 0;
  font-family: var(--font-serif);
  font-size: 21px;
  font-weight: 600;
  color: var(--text-primary);
  letter-spacing: -0.01em;
}

.auth-subtitle {
  margin: 3px 0 0;
  font-size: 13px;
  color: var(--text-muted);
}

.auth-tabs {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 4px;
  padding: 4px;
  border-radius: 12px;
  background: var(--bg-muted);
}

.auth-tab {
  padding: 8px 12px;
  border-radius: 9px;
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
  box-shadow: 0 1px 3px rgba(20, 20, 19, 0.08);
}

.auth-error {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--danger-soft);
  border: 1px solid #f2ccc8;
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
  gap: 14px;
}

.field-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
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
  padding: 0 12px;
  height: 40px;
  border-radius: 11px;
  border: 1px solid var(--border-strong);
  background: var(--bg-surface);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.input-wrap:focus-within {
  border-color: var(--brand-primary);
  box-shadow: 0 0 0 3px rgba(217, 119, 87, 0.16);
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
  height: 42px;
  border-radius: 11px;
  border: none;
  background: var(--brand-primary);
  color: #ffffff;
  font-size: 14px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  cursor: pointer;
  transition: background-color 0.15s ease;
}

.primary-btn:hover:not(:disabled) {
  background: var(--brand-hover);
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

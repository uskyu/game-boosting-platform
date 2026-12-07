<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import AuthShell from '@/components/auth/AuthShell.vue'
import { useAuthStore } from '@/stores/auth'
import {
  isStrongPassword,
  isValidEmail,
  safeInternalRedirect,
  WECHAT_PASSWORD_MISMATCH_TEXT,
  WECHAT_PASSWORD_RULE_TEXT,
  wechatErrorText,
} from '@/utils/wechat'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

const pending = ref(null)
const loadingPending = ref(true)
const pendingError = ref('')
const pendingExpired = ref(false)

const email = ref('')
const username = ref('')
const password = ref('')
const confirmPassword = ref('')
const showPassword = ref(false)
const submitting = ref(false)
const submitError = ref('')
const emailTaken = ref(false)
const retryingPending = ref(false)

const avatarText = computed(() => (pending.value?.nickname || '微').slice(0, 1).toUpperCase())

const emailValid = computed(() => isValidEmail(email.value))
const usernameValid = computed(() => username.value.trim().length >= 2)

const passwordError = computed(() => {
  if (password.value && !isStrongPassword(password.value)) {
    return WECHAT_PASSWORD_RULE_TEXT
  }
  if (confirmPassword.value && password.value !== confirmPassword.value) {
    return WECHAT_PASSWORD_MISMATCH_TEXT
  }
  return ''
})

const isFormValid = computed(() => (
  emailValid.value
  && usernameValid.value
  && isStrongPassword(password.value)
  && password.value === confirmPassword.value
))

function looksLikeEmailTaken(result) {
  const code = String(result.code || '').toLowerCase()
  // 409 也可能是「该微信已绑定账号」，不能一律当成邮箱占用。
  if (/email/.test(code) && /(exist|registered|taken|conflict)/.test(code)) return true
  const message = result.error || ''
  return /邮箱.*(已注册|已被注册|已存在|已被使用|被占用)/.test(message)
    || /email.*(already|exists|registered|taken)/i.test(message)
}

async function loadPending() {
  loadingPending.value = true
  pendingError.value = ''
  pendingExpired.value = false
  retryingPending.value = true
  try {
    const result = await authStore.fetchWechatPending()
    if (result.success) {
      pending.value = result
      if (!username.value.trim()) {
        // users.username 上限 50；微信昵称可能更长，先截断再让用户确认。
        username.value = (result.nickname || '').slice(0, 50)
      }
      return
    }
    pending.value = null
    pendingExpired.value = result.code === 'wechat_pending_expired'
    pendingError.value = wechatErrorText(result.code, result.error)
  } finally {
    loadingPending.value = false
    retryingPending.value = false
  }
}

function togglePassword() {
  showPassword.value = !showPassword.value
}

async function handleRegister() {
  if (submitting.value) return
  if (!isFormValid.value) {
    submitError.value = passwordError.value || '请填写有效的邮箱、用户名和密码。'
    return
  }

  submitError.value = ''
  emailTaken.value = false
  submitting.value = true
  try {
    const result = await authStore.wechatRegister({
      email: email.value.trim(),
      username: username.value.trim(),
      password: password.value,
    })
    if (result.success) {
      router.push(safeInternalRedirect(route.query.redirect, '/'))
      return
    }
    submitError.value = wechatErrorText(result.code, result.error)
    emailTaken.value = looksLikeEmailTaken(result)
    if (result.code === 'wechat_pending_expired') {
      pendingExpired.value = true
    }
  } finally {
    submitting.value = false
  }
}

onMounted(loadPending)
</script>

<template>
  <AuthShell
    eyebrow="WECHAT REGISTER"
    title="微信身份已确认，补齐平台账号。"
    description="扫码只完成微信身份验证，填写邮箱和密码后才会创建平台账号。"
  >
    <div class="space-y-6">
      <div class="space-y-1.5">
        <p class="eyebrow">微信注册</p>
        <h2 class="mt-2 text-2xl font-semibold text-ink-1">完善账号信息</h2>
        <p class="text-sm text-ink-2">微信仅用于身份验证和后续登录，不会自动创建账号。</p>
      </div>

      <div v-if="loadingPending" class="flex items-center gap-3 rounded-tile bg-surface-2 px-4 py-5 text-sm text-ink-2">
        <svg class="h-5 w-5 animate-spin" fill="none" viewBox="0 0 24 24" aria-hidden="true">
          <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
          <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
        </svg>
        正在验证微信身份...
      </div>

      <div v-else-if="pendingExpired" class="space-y-4">
        <div class="message-error">
          微信授权已过期，请重新扫码注册。
        </div>
        <router-link to="/register" class="btn-primary w-full py-3">重新扫码注册</router-link>
        <router-link to="/login" class="btn-secondary w-full py-3">已有账号？去登录</router-link>
      </div>

      <div v-else-if="pendingError || !pending" class="space-y-4">
        <div class="message-error">{{ pendingError || '未能获取微信身份，请重新扫码。' }}</div>
        <button type="button" class="btn-secondary w-full py-3" :disabled="retryingPending" @click="loadPending">
          {{ retryingPending ? '重试中...' : '重试' }}
        </button>
        <router-link to="/register" class="btn-primary w-full py-3">重新扫码注册</router-link>
        <router-link to="/login" class="text-center text-sm text-primary">已有账号？去登录</router-link>
      </div>

      <template v-else>
        <div class="flex items-center gap-3 rounded-tile border border-line-1 bg-surface-2 p-4">
          <img
            v-if="pending.avatar_url"
            :src="pending.avatar_url"
            alt="微信头像"
            class="h-12 w-12 rounded-full object-cover"
          />
          <div v-else class="flex h-12 w-12 items-center justify-center rounded-full bg-primary-soft text-lg font-semibold text-primary">
            {{ avatarText }}
          </div>
          <div class="min-w-0">
            <p class="text-xs font-medium uppercase tracking-[0.12em] text-ink-3">微信身份已验证</p>
            <p class="mt-1 truncate text-sm font-semibold text-ink-1">{{ pending.nickname || '微信用户' }}</p>
          </div>
          <span class="ml-auto shrink-0 rounded-full bg-success-soft px-2.5 py-0.5 text-xs font-medium text-success">已验证</span>
        </div>

        <div v-if="submitError" class="message-error">{{ submitError }}</div>

        <form class="space-y-5" @submit.prevent="handleRegister">
          <div>
            <label for="wechat-register-email" class="label">邮箱</label>
            <input
              id="wechat-register-email"
              v-model="email"
              type="email"
              class="input"
              :class="{ 'input-error': email && !emailValid }"
              placeholder="请输入常用邮箱"
              autocomplete="email"
              maxlength="255"
              required
            />
          </div>

          <div>
            <label for="wechat-register-username" class="label">用户名</label>
            <input
              id="wechat-register-username"
              v-model="username"
              type="text"
              class="input"
              placeholder="请输入平台昵称"
              autocomplete="username"
              maxlength="50"
              required
            />
            <p v-if="!usernameValid" class="helper-text !text-danger">用户名至少需要 2 个字符。</p>
            <p v-else class="helper-text">已按微信昵称预填，可修改。</p>
          </div>

          <div>
            <div class="mb-1.5 flex items-center justify-between">
              <label for="wechat-register-password" class="label !mb-0">密码</label>
              <button type="button" class="text-xs uppercase tracking-[0.12em] text-ink-2 transition-colors hover:text-ink-1" @click="togglePassword">
                {{ showPassword ? '隐藏' : '显示' }}
              </button>
            </div>
            <input
              id="wechat-register-password"
              v-model="password"
              :type="showPassword ? 'text' : 'password'"
              class="input"
              :class="{ 'input-error': password && !isStrongPassword(password) }"
              placeholder="至少 8 位，含大写字母和数字"
              autocomplete="new-password"
              required
            />
          </div>

          <div>
            <label for="wechat-register-confirm-password" class="label">确认密码</label>
            <input
              id="wechat-register-confirm-password"
              v-model="confirmPassword"
              :type="showPassword ? 'text' : 'password'"
              class="input"
              :class="{ 'input-error': confirmPassword && password !== confirmPassword }"
              placeholder="再输入一次密码"
              autocomplete="new-password"
              required
            />
            <p v-if="passwordError" class="helper-text !text-danger">{{ passwordError }}</p>
          </div>

          <button type="submit" class="btn-primary w-full py-3" :disabled="submitting || !isFormValid">
            <svg v-if="submitting" class="h-5 w-5 animate-spin" fill="none" viewBox="0 0 24 24" aria-hidden="true">
              <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
              <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
            </svg>
            {{ submitting ? '创建中...' : '创建账号' }}
          </button>
        </form>

        <div v-if="emailTaken" class="message-info text-sm">
          该邮箱已有平台账号。
          <router-link to="/login" class="font-medium text-primary underline underline-offset-2">
            已有账号？去登录后绑定微信
          </router-link>
        </div>

        <div class="cyber-divider"></div>
        <router-link to="/login" class="btn-secondary w-full py-3">已有账号？去登录</router-link>
      </template>
    </div>
  </AuthShell>
</template>

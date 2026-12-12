<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import WechatQrModal from '@/components/WechatQrModal.vue'
import { useAuthStore } from '@/stores/auth'
import { useSiteStore } from '@/stores/site'
import { loginNoticeForReason, normalizeLogoutReason } from '@/utils/authReason'
import { shouldRedirectWechatOnMobile, wechatErrorText } from '@/utils/wechat'

const router = useRouter()
const route = useRoute()
const authStore = useAuthStore()
const siteStore = useSiteStore()

const copy = {
  subtitle: '\u767b\u5f55\u540e\u7ee7\u7eed\u4f60\u7684\u9700\u6c42\u3001\u8ba2\u5355\u548c\u5bf9\u8bdd\u3002',
  signIn: '\u767b\u5f55',
  pleaseEnterBoth: '\u8bf7\u586b\u5199\u90ae\u7bb1\u548c\u5bc6\u7801\u3002',
  email: '\u90ae\u7bb1',
  password: '\u5bc6\u7801',
  hide: '\u9690\u85cf',
  show: '\u663e\u793a',
  emailPlaceholder: '\u8bf7\u8f93\u5165\u5e38\u7528\u90ae\u7bb1',
  passwordPlaceholder: '\u8bf7\u8f93\u5165\u5bc6\u7801',
  entering: '\u8fdb\u5165\u4e2d...',
  enterPlatform: '\u8fdb\u5165\u5e73\u53f0',
  createAccount: '\u521b\u5efa\u8d26\u53f7',
  backHome: '\u8fd4\u56de\u9996\u9875',
}

// 品牌信息与 App 顶栏同源：站点名和 Logo 都来自公开站点设置。
const siteName = computed(() => siteStore.settings.site_name || '游戏服务平台')
const siteLogo = computed(() => siteStore.settings.site_logo_url || '')

const email = ref('')
const password = ref('')
const showPassword = ref(false)
const errorMessage = ref('')

// 微信扫码入口：状态由公开接口确认，后台总开关关闭时不显示任何新入口。
const wechatEnabled = ref(false)
const wechatConfigured = ref(false)
const wechatAuthorizeLoading = ref(false)
const wechatConfig = ref(null)
const showWechatQr = ref(false)

const isLoading = computed(() => authStore.loading)
const isFormValid = computed(() => email.value.trim() !== '' && password.value.trim() !== '')

// 被服务端踢下线时解释为什么突然回到登录页。原因可能是设备超限、改密码、
// 管理员重置、账号停用、刷新令牌自然过期或普通会话失效，统一由
// utils/authReason 映射文案；路由 query 与 store 任一携带已知原因都生效。
const sessionNotice = computed(() => {
  const queryReason = normalizeLogoutReason(route.query.reason)
  if (queryReason) return loginNoticeForReason(queryReason)
  return loginNoticeForReason(authStore.lastLogoutReason)
})

// 微信回调失败（state 失效、服务暂不可用、账号停用等）会带
// wechat_error 回到登录页；这里必须给出原因，不能静默停在表单上。
const wechatQueryNotice = computed(() => {
  const code = route.query.wechat_error
  if (typeof code !== 'string' || !code) return ''
  return wechatErrorText(code)
})

async function handleLogin() {
  if (!isFormValid.value) {
    errorMessage.value = copy.pleaseEnterBoth
    return
  }

  errorMessage.value = ''

  const result = await authStore.login(email.value, password.value)
  if (result.success) {
    // 重新登录成功后清掉失效提示，避免下次再进登录页时重复显示
    authStore.clearLogoutReason()
    const redirect = route.query.redirect || '/'
    router.push(redirect)
    return
  }

  errorMessage.value = result.error
}

function togglePassword() {
  showPassword.value = !showPassword.value
}

async function handleWechatLogin() {
  if (wechatAuthorizeLoading.value) return
  if (!wechatConfigured.value) {
    errorMessage.value = '微信登录尚未配置，请联系管理员或使用邮箱登录。'
    return
  }

  errorMessage.value = ''
  wechatAuthorizeLoading.value = true
  try {
    const redirect = typeof route.query.redirect === 'string' && route.query.redirect
      ? route.query.redirect
      : '/'
    const result = await authStore.wechatAuthorize({ mode: 'login', redirect })
    if (!result.success) {
      errorMessage.value = result.error
      return
    }
    if (!result.data?.authorize_url) {
      errorMessage.value = '微信登录暂不可用，请稍后重试。'
      return
    }
    if (shouldRedirectWechatOnMobile()) {
      window.location.href = result.data.authorize_url
      return
    }
    wechatConfig.value = result.data
    showWechatQr.value = true
  } finally {
    wechatAuthorizeLoading.value = false
  }
}

onMounted(() => {
  // 状态查询不阻塞邮箱登录表单；失败时保持入口隐藏。
  authStore.fetchWechatStatus().then((result) => {
    if (!result.success) return
    wechatEnabled.value = result.enabled
    wechatConfigured.value = result.configured
  })
})
</script>

<template>
  <div class="login-stage bg-page">
    <section class="login-card surface-card animate-fade-up" :aria-label="copy.signIn">
      <header class="login-brand">
        <img
          v-if="siteLogo"
          :src="siteLogo"
          alt=""
          class="brand-mark login-brand__mark object-cover"
        />
        <span v-else class="brand-mark login-brand__mark" aria-hidden="true">◆</span>
        <h1 class="login-brand__name">{{ siteName }}</h1>
        <p class="login-brand__subtitle">{{ copy.subtitle }}</p>
      </header>

      <div v-if="sessionNotice || wechatQueryNotice || errorMessage" class="login-alerts">
        <div v-if="sessionNotice" class="message-info" role="status">
          {{ sessionNotice }}
        </div>
        <div v-if="wechatQueryNotice" class="message-error" role="alert">
          {{ wechatQueryNotice }}
        </div>
        <div v-if="errorMessage" class="message-error" role="alert">
          {{ errorMessage }}
        </div>
      </div>

      <form class="login-form" :aria-label="copy.signIn" @submit.prevent="handleLogin">
        <div>
          <label for="email" class="label">{{ copy.email }}</label>
          <input
            id="email"
            v-model="email"
            type="email"
            class="input"
            :class="{ 'input-error': errorMessage && !email }"
            :placeholder="copy.emailPlaceholder"
            autocomplete="email"
            required
          />
        </div>

        <div>
          <div class="login-password-head">
            <label for="password" class="label !mb-0">{{ copy.password }}</label>
            <button
              type="button"
              class="login-reveal"
              :aria-label="showPassword ? copy.hide : copy.show"
              :aria-pressed="showPassword"
              @click="togglePassword"
            >
              <svg
                class="h-[18px] w-[18px]"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="1.8"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12Z" />
                <circle cx="12" cy="12" r="3" />
                <path v-if="showPassword" d="m4 20 16-16" />
              </svg>
              <span>{{ showPassword ? copy.hide : copy.show }}</span>
            </button>
          </div>
          <input
            id="password"
            v-model="password"
            :type="showPassword ? 'text' : 'password'"
            class="input"
            :class="{ 'input-error': errorMessage && !password }"
            :placeholder="copy.passwordPlaceholder"
            autocomplete="current-password"
            required
          />
        </div>

        <button
          type="submit"
          :disabled="isLoading || !isFormValid"
          class="btn-primary w-full"
        >
          <svg
            v-if="isLoading"
            class="h-5 w-5 animate-spin"
            fill="none"
            viewBox="0 0 24 24"
            aria-hidden="true"
          >
            <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
            <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
          </svg>
          {{ isLoading ? copy.entering : copy.enterPlatform }}
        </button>
      </form>

      <div v-if="wechatEnabled" class="login-alt">
        <div class="cyber-divider"></div>
        <button
          type="button"
          class="btn-secondary w-full"
          :disabled="wechatAuthorizeLoading || !wechatConfigured"
          @click="handleWechatLogin"
        >
          <svg
            class="h-[18px] w-[18px]"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.8"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="M9.5 4.5C5.9 4.5 3 6.8 3 9.7c0 1.7.9 3.1 2.4 4.1l-.6 2 2.2-1.1c.8.2 1.6.3 2.5.3" />
            <path d="M24 14.2c0-2.6-2.6-4.7-5.8-4.7s-5.8 2.1-5.8 4.7 2.6 4.7 5.8 4.7c.7 0 1.4-.1 2.1-.3l1.9 1-.5-1.8c1.4-.9 2.3-2.1 2.3-3.6Z" />
            <path d="M7.4 8.6h.01M11.6 8.6h.01M15.6 13.4h.01M18.9 13.4h.01" />
          </svg>
          {{ wechatAuthorizeLoading ? '正在获取二维码...' : '微信扫码登录' }}
        </button>
        <p v-if="!wechatConfigured" class="text-center text-xs text-ink-3">
          微信登录尚未配置，请联系管理员。
        </p>
      </div>

      <div class="login-foot">
        <router-link
          :to="{ name: 'register', query: route.query.redirect ? { redirect: route.query.redirect } : {} }"
          class="login-foot__link login-foot__link--primary"
        >
          {{ copy.createAccount }}
        </router-link>
        <router-link to="/" class="login-foot__link">
          {{ copy.backHome }}
        </router-link>
      </div>
    </section>

    <WechatQrModal
      :visible="showWechatQr"
      :config="wechatConfig"
      title="微信扫码登录"
      @close="showWechatQr = false"
    />
  </div>
</template>

<style scoped>
/* 单卡片聚焦式登录：整页只留一个视觉主体，其余交给留白与排版层级。 */
.login-stage {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: calc(100svh - 65px); /* 桌面顶栏 64px + 1px 分隔线 */
  padding: 2.5rem 1.5rem;
}

/* 唯一品牌时刻：极轻的主色径向光，亮暗主题都由 --primary-soft 自动调校。 */
.login-stage::before {
  content: '';
  position: absolute;
  inset: 0;
  pointer-events: none;
  background: radial-gradient(58% 44% at 50% 0%, var(--primary-soft), transparent 72%);
  opacity: 0.7;
}

.login-card {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  gap: 1.5rem;
  width: 100%;
  max-width: 420px;
  padding: 2rem 1.75rem;
}

.login-brand {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
}

.login-brand__mark {
  margin-bottom: 0.875rem;
}

.login-brand__name {
  font-size: 1.25rem;
  font-weight: 600;
  line-height: 1.25;
  color: var(--text-1);
  overflow-wrap: anywhere;
}

.login-brand__subtitle {
  margin-top: 0.375rem;
  font-size: 13px;
  line-height: 1.5;
  color: var(--text-2);
}

.login-alerts {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}

.login-form {
  display: flex;
  flex-direction: column;
  gap: 1.25rem;
}

.login-password-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  min-height: 28px;
  margin-bottom: 0.375rem;
}

.login-reveal {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.375rem;
  min-height: 32px;
  padding: 0 0.25rem;
  border: 0;
  border-radius: 6px;
  background: transparent;
  font-size: 12px;
  font-weight: 500;
  color: var(--text-2);
  transition: color 150ms var(--ease-smooth);
}

.login-reveal:hover {
  color: var(--text-1);
}

.login-reveal:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}

.login-alt {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}

.login-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  padding-top: 1rem;
  border-top: 1px solid var(--line-1);
}

.login-foot__link {
  display: inline-flex;
  align-items: center;
  min-height: 44px;
  padding: 0 0.25rem;
  border-radius: 6px;
  font-size: 13px;
  font-weight: 500;
  color: var(--text-2);
  transition: color 150ms var(--ease-smooth);
}

.login-foot__link:hover {
  color: var(--text-1);
}

.login-foot__link--primary {
  color: var(--primary);
}

.login-foot__link--primary:hover {
  color: var(--primary);
  text-decoration: underline;
  text-underline-offset: 3px;
}

.login-foot__link:focus-visible,
.login-reveal:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}

@media (max-width: 767px) {
  .login-stage {
    min-height: calc(100svh - 57px); /* 移动顶栏 56px + 1px 分隔线 */
    padding: 1.5rem 1rem;
  }

  .login-card {
    padding: 1.5rem 1.25rem;
  }

  /* 触控目标 ≥ 44px（DESIGN.md §5 / §7） */
  .login-reveal {
    min-height: 44px;
  }
}
</style>

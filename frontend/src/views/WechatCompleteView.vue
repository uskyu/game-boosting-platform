<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { useAuthStore } from '@/stores/auth'
import { safeInternalRedirect, wechatErrorText } from '@/utils/wechat'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

const status = ref('loading')
const errorMessage = ref('')
const retrying = ref(false)
const mode = computed(() => (route.query.mode === 'bind' ? 'bind' : 'login'))

function successTarget() {
  const fallback = mode.value === 'bind' ? '/profile?wechat=bound' : '/'
  const redirect = safeInternalRedirect(route.query.redirect, fallback)

  if (mode.value === 'bind') {
    const [path, query] = redirect.split('?')
    if (path === '/profile' || path === '/profile/') {
      if (!query) return '/profile?wechat=bound'
      if (!/(^|&)wechat=/.test(query)) return `${redirect}&wechat=bound`
    }
  }
  return redirect
}

async function complete() {
  if (retrying.value) return
  retrying.value = true
  status.value = 'loading'
  errorMessage.value = ''
  try {
    const result = await authStore.wechatExchange()
    if (result.success) {
      status.value = 'success'
      router.replace(successTarget())
      return
    }
    status.value = 'error'
    errorMessage.value = wechatErrorText(result.code, result.error)
  } finally {
    retrying.value = false
  }
}

onMounted(complete)
</script>

<template>
  <div class="page-shell flex min-h-[60vh] items-center justify-center py-10">
    <section class="surface-card w-full max-w-lg p-6 text-center sm:p-8">
      <template v-if="status === 'loading'">
        <svg class="mx-auto h-9 w-9 animate-spin text-primary" fill="none" viewBox="0 0 24 24" aria-hidden="true">
          <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
          <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
        </svg>
        <h1 class="mt-5 text-2xl font-semibold text-ink-1">正在确认微信授权</h1>
        <p class="mt-2 text-sm text-ink-2">请稍候，页面会自动完成登录或绑定。</p>
      </template>

      <template v-else-if="status === 'success'">
        <p class="eyebrow">微信授权</p>
        <h1 class="mt-2 text-2xl font-semibold text-ink-1">微信操作已完成</h1>
        <p class="mt-2 text-sm text-ink-2">页面正在跳转…</p>
        <div class="mt-6">
          <router-link :to="successTarget()" class="btn-primary w-full py-3">继续</router-link>
        </div>
      </template>

      <template v-else-if="status === 'error'">
        <p class="eyebrow">微信授权</p>
        <h1 class="mt-2 text-2xl font-semibold text-ink-1">未能完成微信操作</h1>
        <div class="message-error mt-5">{{ errorMessage || '微信授权失败，请重新发起。' }}</div>
        <div class="mt-6 grid gap-3 sm:grid-cols-2">
          <button type="button" class="btn-primary w-full py-3" :disabled="retrying" @click="complete">
            {{ retrying ? '重试中...' : '重试' }}
          </button>
          <router-link v-if="mode === 'bind'" to="/profile" class="btn-secondary w-full py-3">返回个人中心</router-link>
          <router-link v-else to="/login" class="btn-secondary w-full py-3">返回登录</router-link>
          <router-link to="/" class="btn-ghost w-full py-3">返回首页</router-link>
        </div>
      </template>
    </section>
  </div>
</template>

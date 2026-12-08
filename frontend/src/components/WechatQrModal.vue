<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'

const props = defineProps({
  visible: { type: Boolean, default: false },
  config: {
    type: Object,
    default: null,
  },
  title: { type: String, default: '微信扫码登录' },
})

const emit = defineEmits(['close'])

const WX_LOGIN_SCRIPT_URL = 'https://res.wx.qq.com/connect/zh_CN/htmledition/js/wxLogin.js'
const LOAD_TIMEOUT_MS = 8000

let scriptPromise = null
let instanceSeq = 0

const containerId = ref(`wechat-qr-container-${++instanceSeq}-${Date.now()}`)
const containerEl = ref(null)
const loadState = ref('idle')
let loadTimer = null
let listening = false
// 官方 WxLogin 会在 options 上挂 onCleanup/onQRcodeReady；保留 options 才能在
// 关闭弹窗时移除它注册的 window.message 监听，并等二维码真正 ready 再判定成功。
let wxOptions = null

const fallbackUrl = computed(() => props.config?.authorize_url || '')

function loadWxLoginScript() {
  if (typeof window === 'undefined' || typeof document === 'undefined') {
    return Promise.reject(new Error('WxLogin requires a browser'))
  }
  if (typeof window.WxLogin === 'function') {
    return Promise.resolve()
  }
  if (scriptPromise) return scriptPromise

  scriptPromise = new Promise((resolve, reject) => {
    const script = document.createElement('script')
    script.src = WX_LOGIN_SCRIPT_URL
    script.async = true
    script.dataset.wechatWxLogin = '1'
    script.onload = () => {
      if (typeof window.WxLogin === 'function') {
        resolve()
      } else {
        scriptPromise = null
        reject(new Error('WxLogin unavailable'))
      }
    }
    script.onerror = () => {
      // 失败后清掉缓存的 rejected Promise，关闭再打开弹窗时可以重新尝试加载。
      scriptPromise = null
      reject(new Error('WxLogin script failed to load'))
    }
    document.head.appendChild(script)
  })
  return scriptPromise
}

function clearContainer() {
  if (loadTimer) {
    clearTimeout(loadTimer)
    loadTimer = null
  }
  if (wxOptions?.onCleanup) {
    try {
      wxOptions.onCleanup()
    } catch {
      // 官方 SDK 的清理函数不应阻断弹窗关闭
    }
  }
  wxOptions = null
  if (containerEl.value) {
    containerEl.value.innerHTML = ''
  }
}

function mountWxLogin() {
  clearContainer()
  if (!props.visible || !props.config || !containerEl.value) return

  try {
    // 官方 wxLogin.js 会在 id 对应的容器内注入扫码 iframe。
    // 官方 SDK 直接把它拼进 qrconnect query，因此 redirect_uri 必须在这里
    // 做 URL 编码；否则以后回调 URI 带 query 时会被截断。
    wxOptions = {
      self_redirect: false,
      id: containerId.value,
      appid: props.config.appid,
      scope: props.config.scope || 'snsapi_login',
      redirect_uri: encodeURIComponent(props.config.redirect_uri),
      state: props.config.state,
      style: 'black',
      stylelite: 1,
      onQRcodeReady: () => {
        // 二维码真正 ready 才撤掉 loading 和超时兜底；iframe 被拦截时会走 fallback。
        if (!props.visible) return
        if (loadTimer) {
          clearTimeout(loadTimer)
          loadTimer = null
        }
        loadState.value = 'ready'
      },
    }
    new window.WxLogin(wxOptions)
  } catch {
    if (loadTimer) {
      clearTimeout(loadTimer)
      loadTimer = null
    }
    loadState.value = 'fallback'
  }
}

async function initQr() {
  clearContainer()
  if (!props.visible) return
  if (!props.config?.appid || !props.config?.redirect_uri) {
    loadState.value = 'fallback'
    return
  }

  loadState.value = 'loading'
  loadTimer = setTimeout(() => {
    if (loadState.value === 'loading') {
      loadState.value = 'fallback'
      loadTimer = null
    }
  }, LOAD_TIMEOUT_MS)

  try {
    await loadWxLoginScript()
    if (!props.visible) return
    await nextTick()
    mountWxLogin()
  } catch {
    if (loadTimer) {
      clearTimeout(loadTimer)
      loadTimer = null
    }
    if (props.visible) loadState.value = 'fallback'
  }
}

function close() {
  emit('close')
}

function handleKeydown(event) {
  if (event.key === 'Escape' && props.visible) close()
}

watch(
  [() => props.visible, () => props.config],
  ([visible]) => {
    if (visible) {
      if (!listening) {
        document.addEventListener('keydown', handleKeydown)
        listening = true
      }
      document.body.style.overflow = 'hidden'
      initQr()
    } else {
      if (listening) {
        document.removeEventListener('keydown', handleKeydown)
        listening = false
      }
      document.body.style.overflow = ''
      loadState.value = 'idle'
      clearContainer()
    }
  },
  { deep: true },
)

onBeforeUnmount(() => {
  document.removeEventListener('keydown', handleKeydown)
  document.body.style.overflow = ''
  clearContainer()
})
</script>

<template>
  <Teleport to="body">
    <div v-if="visible" class="modal-scrim" role="presentation" @click.self="close">
      <section
        class="modal-card !max-w-[380px] !p-4 sm:!p-5"
        role="dialog"
        aria-modal="true"
        aria-labelledby="wechat-qr-title"
      >
        <div class="flex items-start justify-between gap-3">
          <div class="min-w-0">
            <p class="eyebrow">微信</p>
            <h2 id="wechat-qr-title" class="mt-1 text-lg font-semibold leading-tight text-ink-1 sm:text-xl">{{ title }}</h2>
          </div>
          <button
            type="button"
            class="btn-ghost !h-11 !w-11 shrink-0 !p-0"
            aria-label="关闭微信扫码"
            @click="close"
          >
            <svg viewBox="0 0 24 24" class="mx-auto h-5 w-5" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
              <path d="M6 6l12 12M18 6L6 18" stroke-linecap="round" />
            </svg>
          </button>
        </div>

        <p class="mt-1.5 text-xs leading-5 text-ink-2 sm:text-sm">请使用微信扫一扫</p>

        <!-- 官方 WxLogin iframe 固定 300×400，但 stylelite=1 时二维码只占顶部
             约 210px，下方全是空白。这里把 iframe 可视高度裁到 220px，
             只去掉空白，不缩放二维码，不影响扫码清晰度。 -->
        <div
          class="relative mx-auto mt-3 flex w-[300px] max-w-full justify-center overflow-hidden rounded-tile border border-line-1 bg-surface-2 sm:mt-4"
          :class="loadState === 'loading' ? 'min-h-[220px]' : ''"
        >
          <div
            v-show="loadState !== 'fallback'"
            :id="containerId"
            ref="containerEl"
            class="w-[300px] shrink-0 [&>iframe]:mx-auto [&>iframe]:block [&>iframe]:h-[220px]"
          ></div>

          <div v-if="loadState === 'loading'" class="absolute inset-0 flex items-center justify-center gap-2.5 px-4 text-xs text-ink-2 sm:text-sm">
            <svg class="h-5 w-5 animate-spin" fill="none" viewBox="0 0 24 24" aria-hidden="true">
              <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
              <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
            </svg>
            二维码加载中...
          </div>

          <div v-else-if="loadState === 'fallback'" class="w-full space-y-3 p-4 text-center">
            <p class="text-xs leading-5 text-ink-2 sm:text-sm">
              微信二维码加载失败或被网络拦截，请改用下方按钮打开微信扫码页。
            </p>
            <a
              v-if="fallbackUrl"
              :href="fallbackUrl"
              class="btn-secondary min-h-[44px] w-full"
              rel="noopener noreferrer"
            >
              打开微信扫码页
            </a>
            <p v-else class="text-xs text-ink-3 sm:text-sm">微信登录暂不可用，请稍后再试。</p>
          </div>
        </div>
      </section>
    </div>
  </Teleport>
</template>

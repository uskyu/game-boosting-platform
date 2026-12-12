<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import AppNavIcon from '@/components/AppNavIcon.vue'
import AnnouncementModal from '@/components/AnnouncementModal.vue'
import AppUpdateBanner from '@/components/AppUpdateBanner.vue'
import ChatUnreadBadge from '@/components/chat/ChatUnreadBadge.vue'
import ThemeToggle from '@/components/ThemeToggle.vue'
import { useAuthStore } from '@/stores/auth'
import { useAnnouncementsStore } from '@/stores/announcements'
import { useAppUpdateStore } from '@/stores/appUpdate'
import { useChatStore } from '@/stores/chat'
import { useNotificationsStore } from '@/stores/notifications'
import { useSettingsStore } from '@/stores/settings'
import { useSiteStore } from '@/stores/site'
import { useToastsStore } from '@/stores/toasts'
import api from '@/utils/api'
import { normalizeLogoutReason } from '@/utils/authReason'
import { resetNewOrderChimeState } from '@/utils/newOrderChime'
import { getUserRoleMeta } from '@/utils/order'
import { restorePushSubscription, unsubscribeFromPush } from '@/services/push'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const announcementsStore = useAnnouncementsStore()
const chatStore = useChatStore()
const notificationsStore = useNotificationsStore()
const settingsStore = useSettingsStore()
const siteStore = useSiteStore()
const toastsStore = useToastsStore()
const appUpdateStore = useAppUpdateStore()

// 点击网页内推送 toast：跳转目标页（如聊天会话）并消失
function handleToastClick(toast) {
  toastsStore.dismissToast(toast.id)
  if (toast.to) {
    router.push(toast.to)
  }
}

// 主题初始化：同步 localStorage / 系统偏好到 html.dark（index.html 已先行防闪烁）
settingsStore.initTheme()

let unreadPollingTimer = null

// WebSocket is the primary notification channel.  Poll only while it is
// disconnected, as a slow-network reconciliation fallback.
// 注意：这条轮询同时是"有新单时的声音"和"大厅立即刷新"（newOrderNotificationVersion）
// 的唯一来源，WS 一断就会走它。拉成 60 秒会让桌面/手机都出现"有提示音但不出单"，
// 老板实测反馈。
// 2026-09-27：5s→2s。手机端 WS 被系统冻结/杀掉后大部分时间走这条兜底，5s 就是
// 老板实测的「起码五秒」；2s 把最坏延迟压到 2s。成本是每用户 0.5 QPS 的轻量分页
// （列表 slim+noload，单次 ~30ms），大厅兜底同步收到 2s。
const NOTIF_POLL_INTERVAL = 2_000
// WS 显示 connected 时也每 30 秒做一次通知对账：WebSocket 可能半开（服务端
// 已写通知但客户端没收到），不能只信 socketStatus；否则用户会看到大厅新单，
// 却没有来单语音。断线态仍按 2 秒轮询，恢复连接/回前台再立即补一次。
const NOTIF_CONNECTED_RECONCILE_INTERVAL = 30_000
let notifPollTimer = null
let knownNotifIds = null
// 最近一次成功对账 / 最近一次尝试的时间：连接态节流用成功时间，失败不会
// 把 30 秒窗口续期；重连/回前台可以 force 排队补跑一次。
let lastNotifReconcileAt = 0
let lastNotifAttemptAt = 0
let notifReconcileQueued = false
// 在飞保护：弱网下上一轮没回来就不开新一轮，避免请求堆积。
// 请求本身有硬超时，故这个锁会由 finally 可靠释放。
let notifPolling = false
const NOTIF_REQUEST_TIMEOUT = 10_000
// 前台恢复时刷新 /auth/me 的节流时间戳：visibilitychange + focus 会连续触发，
// 15 秒内只刷一次，避免重复请求（也不会反过来触发任何可见性事件，无循环）。
let lastMeRefreshAt = 0
// 认证代次和请求序号共同阻止旧账号的轮询响应落到新账号状态上。
let authGeneration = 0
let notifRequestSeq = 0

function isCurrentNotifRequest(generation, requestToken, authContext) {
  return authStore.isCurrentSession(authContext)
    && generation === authGeneration
    && requestToken === notifRequestSeq
}

async function pollOrderNotifications({ baseline = false, generation = authGeneration, force = false } = {}) {
  const authContext = authStore.getSessionContext()
  if (notifPolling) {
    // 重连/回前台撞上在飞轮询时不能直接丢：置位后由 finally 补跑一次。
    if (force) notifReconcileQueued = true
    return
  }
  if (
    !authStore.isCurrentSession(authContext)
    || generation !== authGeneration
    || document.visibilityState !== 'visible'
  ) {
    return
  }
  const requestToken = ++notifRequestSeq
  notifPolling = true
  lastNotifAttemptAt = Date.now()
  let items = []
  try {
    const response = await api.get('/notifications', {
      params: { page: 1, page_size: 10 },
      timeout: NOTIF_REQUEST_TIMEOUT,
    })
    if (!isCurrentNotifRequest(generation, requestToken, authContext)) {
      return
    }
    items = response.data?.items || []
  } catch {
    return
  } finally {
    if (requestToken === notifRequestSeq) {
      notifPolling = false
    }
    if (notifReconcileQueued && requestToken === notifRequestSeq) {
      notifReconcileQueued = false
      if (authStore.isAuthenticated && generation === authGeneration) {
        queueMicrotask(() => {
          pollOrderNotifications({ generation, force: true }).catch(() => {})
        })
      }
    }
  }
  if (!isCurrentNotifRequest(generation, requestToken, authContext)) {
    return
  }
  // 只有真正拿到并校验过的响应才算成功对账；失败不会续期 30 秒窗口。
  lastNotifReconcileAt = Date.now()
  if (knownNotifIds === null) {
    knownNotifIds = new Set(items.map((n) => Number(n.id)))
    return
  }
  const newItems = items.filter((n) => !knownNotifIds.has(Number(n.id)))
  newItems.forEach((n) => knownNotifIds.add(Number(n.id)))
  // 只保留最近 200 个 ID，避免 Set 无限增长
  if (knownNotifIds.size > 200) {
    const ids = [...knownNotifIds].slice(-200)
    knownNotifIds = new Set(ids)
  }
  if (baseline || newItems.length === 0 || !isCurrentNotifRequest(generation, requestToken, authContext)) {
    return
  }
  newItems.forEach((notification) => {
    if (!isCurrentNotifRequest(generation, requestToken, authContext)) return
    notificationsStore.handleRealtimeNotification(notification)
    notificationsStore.announceOrderNotification(notification, {
      isCurrent: () => isCurrentNotifRequest(generation, requestToken, authContext),
    })
  })
  try {
    await notificationsStore.fetchUnreadCount({
      isCurrent: () => isCurrentNotifRequest(generation, requestToken, authContext),
    })
  } catch {
    // 角标刷新失败不影响列表
  }
}

function stopNotifPolling() {
  if (notifPollTimer) {
    window.clearInterval(notifPollTimer)
    notifPollTimer = null
  }
  notifRequestSeq += 1
  notifPolling = false
  notifReconcileQueued = false
  lastNotifReconcileAt = 0
  lastNotifAttemptAt = 0
}

async function startNotifPolling(generation = authGeneration) {
  stopNotifPolling()
  await pollOrderNotifications({ baseline: true, generation })
  if (!authStore.isAuthenticated || generation !== authGeneration) return
  notifPollTimer = window.setInterval(() => {
    const connected = chatStore.socketStatus === 'connected'
    // 失败也按尝试时间节流，避免连接态把 30 秒窗口续期；成功则按成功时间。
    const lastReconcile = Math.max(lastNotifReconcileAt, lastNotifAttemptAt)
    if (connected && Date.now() - lastReconcile < NOTIF_CONNECTED_RECONCILE_INTERVAL) {
      return
    }
    pollOrderNotifications({ generation }).catch(() => {})
  }, NOTIF_POLL_INTERVAL)
}

const copy = {
  brandTitle: '游戏服务平台',
  hall: '大厅',
  games: '游戏',
  wallet: '钱包',
  messages: '消息',
  ops: '运营',
  mine: '我的',
  myOrders: '我的订单',
  serviceMarket: '陪玩市场',
  boosterDesk: '接单工作台',
  searchOrders: '搜索需求 / 标签',
  profile: '个人中心',
  logout: '退出登录',
  login: '登录',
  signup: '立即注册',
  footerLine: '大厅看单接单，专区挑游戏，钱包管收支。',
  advancedSearch: '高级搜索',
}

const isAuthenticated = computed(() => authStore.isAuthenticated)
const isAdmin = computed(() => authStore.isAdmin)
const user = computed(() => authStore.user)
const roleMeta = computed(() => getUserRoleMeta(isAdmin.value ? 'ADMIN' : 'BOOSTER'))
const unreadTotal = computed(() => Number(chatStore.unreadTotal || 0))
const notifUnread = computed(() => Number(notificationsStore.unreadCount || 0))
const messageBadge = computed(() => unreadTotal.value)
const avatarText = computed(() => user.value?.username?.slice(0, 1)?.toUpperCase() || '我')

// 顶栏用户菜单：把「角色徽标 / 用户名 / 设置 / 退出」四块收进一个下拉，
// 避免右端一排独立胶囊把中间导航挤窄（老板 2026-12-11 反馈顶栏拥挤）。
const userMenuOpen = ref(false)
const userMenuRef = ref(null)

function onUserMenuLogout() {
  userMenuOpen.value = false
  handleLogout()
}

// 点击菜单外部或按 Esc 关闭：不做全局 click 监听的重活，只挂在 window 捕获阶段，
// 且菜单未展开时立即返回（绝大部分时间零开销）。
function handleUserMenuOutside(event) {
  if (!userMenuOpen.value) return
  const root = userMenuRef.value
  if (root && root.contains(event.target)) return
  userMenuOpen.value = false
}

function handleUserMenuEscape(event) {
  if (event.key === 'Escape' && userMenuOpen.value) {
    userMenuOpen.value = false
  }
}

onMounted(() => {
  window.addEventListener('mousedown', handleUserMenuOutside, true)
  window.addEventListener('keydown', handleUserMenuEscape)
})

onBeforeUnmount(() => {
  window.removeEventListener('mousedown', handleUserMenuOutside, true)
  window.removeEventListener('keydown', handleUserMenuEscape)
})

// 切页面后菜单必须收起，否则菜单会跨页悬空
watch(() => route.fullPath, () => {
  userMenuOpen.value = false
})
const siteName = computed(() => siteStore.settings.site_name || '游戏服务平台')
const siteLogo = computed(() => siteStore.settings.site_logo_url || '')
// 页脚最底部自定义 HTML（备案号）：仅管理员可编辑，后端保存时已拦截脚本类内容
const siteFooterHtml = computed(() => (siteStore.settings.footer_html || '').trim())
watch([siteName, () => siteStore.settings.favicon_url], ([name, favicon]) => {
  document.title = name
  const link = document.querySelector('link[rel="icon"]')
  if (link && favicon) link.href = favicon
}, { immediate: true })
siteStore.fetchSettings()

// 沉浸式页面（登录/注册/聊天详情）不显示底部 Tab，其余页面固定 5 Tab
const immersiveRoutes = ['login', 'register', 'chat-detail']
const showTabBar = computed(() => !immersiveRoutes.includes(route.name))

// 桌面顶栏主导航（IA v2）：大厅 · 游戏 · 钱包 · 消息 · 运营(仅管理员)
// 桌面顶部导航：与移动端底部 Tab 同款五项（大厅 · 订单 · 钱包 · 消息 · 我的），管理员追加运营
const primaryNavItems = computed(() => [
  {
    key: 'hall',
    label: copy.hall,
    icon: 'hall',
    show: true,
    active: ['home', 'order-detail'].includes(route.name),
    action: () => router.push({ name: 'home' }),
    badge: 0,
  },
  {
    key: 'orders',
    label: copy.myOrders,
    icon: 'orders',
    show: true,
    active: ['orders', 'order-create'].includes(route.name),
    action: () => router.push({ name: 'orders' }),
    badge: 0,
  },
  {
    key: 'wallet',
    label: copy.wallet,
    icon: 'wallet',
    show: isAuthenticated.value,
    active: route.name === 'wallet',
    action: () => router.push({ name: 'wallet' }),
    badge: 0,
  },
  {
    key: 'messages',
    label: copy.messages,
    icon: 'messages',
    show: isAuthenticated.value,
    active: ['message-center', 'chat-detail'].includes(route.name),
    action: () => router.push({ name: 'message-center' }),
    badge: messageBadge.value,
  },
  {
    key: 'profile',
    label: '我的',
    icon: 'profile',
    show: isAuthenticated.value,
    active: ['profile', 'settings'].includes(route.name),
    action: () => router.push({ name: 'profile' }),
    badge: 0,
  },
  {
    key: 'admin',
    label: copy.ops,
    icon: 'admin',
    show: isAuthenticated.value && isAdmin.value,
    active: route.name === 'admin',
    action: () => router.push({ name: 'admin' }),
    badge: 0,
  },
].filter((item) => item.show))

// 移动端底部 Tab（< md 固定 5 个）：大厅 · 订单 · 钱包 · 消息 · 我的
const mobileTabItems = computed(() => [
  {
    key: 'hall',
    label: copy.hall,
    to: { name: 'home' },
    active: ['home', 'order-detail'].includes(route.name),
    badge: 0,
    icon: 'hall',
  },
  {
    key: 'orders',
    label: copy.myOrders,
    to: { name: 'orders' },
    active: ['orders', 'order-create'].includes(route.name),
    badge: 0,
    icon: 'orders',
  },
  {
    key: 'wallet',
    label: copy.wallet,
    to: { name: 'wallet' },
    active: route.name === 'wallet',
    badge: 0,
    icon: 'wallet',
  },
  {
    key: 'messages',
    label: copy.messages,
    to: { name: 'message-center' },
    active: ['message-center', 'chat-detail'].includes(route.name),
    badge: messageBadge.value,
    icon: 'messages',
  },
  {
    key: 'mine',
    label: copy.mine,
    to: { name: 'profile' },
    active: ['profile', 'settings'].includes(route.name),
    badge: 0,
    icon: 'profile',
  },
])

const hideFooter = computed(() => ['login', 'register', 'message-center', 'chat-detail', 'settings'].includes(route.name))

function stopUnreadPolling() {
  if (unreadPollingTimer) {
    window.clearInterval(unreadPollingTimer)
    unreadPollingTimer = null
  }
}

// 联系管理员（原 /support AI 客服页已下线）：直达管理员会话。
// 布局组件没有页内消息区，失败/在飞状态用 toast + 按钮禁用态反馈。
const adminContactLoading = ref(false)

async function handleContactAdmin() {
  if (adminContactLoading.value) {
    return
  }
  adminContactLoading.value = true
  try {
    const result = await chatStore.startAdminConversation()
    if (result.success && result.data) {
      router.push({ name: 'chat-detail', params: { id: result.data.id } })
    } else if (result.success) {
      toastsStore.pushToast({ title: '会话已创建', body: '请到消息中心查看' })
    } else {
      toastsStore.pushToast({ title: '联系管理员失败', body: result.error || '请稍后重试' })
    }
  } catch (err) {
    toastsStore.pushToast({ title: '联系管理员失败', body: err?.message || '请稍后重试' })
  } finally {
    adminContactLoading.value = false
  }
}

function openSearch() {
  router.push({ name: 'search', query: { type: 'all' } })
}

function startUnreadPolling() {
  stopUnreadPolling()

  unreadPollingTimer = window.setInterval(() => {
    if (authStore.isAuthenticated && chatStore.socketStatus !== 'connected') {
      chatStore.fetchUnreadSummary()
    }
  }, 45000)
}

async function syncChatLifecycle(isLoggedIn) {
  const generation = ++authGeneration
  stopUnreadPolling()
  stopNotifPolling()
  knownNotifIds = null
  chatStore.disconnectWebSocket({ clearState: true })
  notificationsStore.resetState()
  announcementsStore.resetState()
  toastsStore.resetState()
  resetNewOrderChimeState()
  if (isLoggedIn) {
    const authContext = authStore.getSessionContext()
    // 四个初始化请求互不依赖，并行发出，弱网下省 3 个串行往返
    await Promise.allSettled([
      restorePushSubscription({ isCurrent: () => authStore.isCurrentSession(authContext) && generation === authGeneration }),
      settingsStore.fetchPreferences({ authStore }),
      chatStore.fetchUnreadSummary(),
      notificationsStore.fetchUnreadCount({
        isCurrent: () => authStore.isAuthenticated && generation === authGeneration,
      }),
      announcementsStore.fetchActive(),
    ])
    if (!authStore.isAuthenticated || generation !== authGeneration) return
    chatStore.connectWebSocket()
    startUnreadPolling()
    startNotifPolling(generation)
    return
  }
}

async function handleLogout() {
  authGeneration += 1
  notifRequestSeq += 1
  stopUnreadPolling()
  stopNotifPolling()
  knownNotifIds = null
  chatStore.disconnectWebSocket({ clearState: true })
  await unsubscribeFromPush().catch(() => {})
  authStore.logout()
  router.push({ name: 'login' })
}

// 服务端主动作废会话（改密码/被管理员重置密码后，其他设备收到 WS 4001，
// 或旧令牌在 HTTP 侧 401）：统一跳登录页并说明原因，避免用户莫名其妙
// 被弹回登录界面、以为是自己点错了什么。
watch(
  () => chatStore.sessionInvalidatedAt,
  (value, previous) => {
    if (!value || value === previous) return
    if (router.currentRoute.value.name === 'login') return
    // 保留全部已知原因（device-limit / password-changed / password-reset /
    // account-disabled / session-expired / session-invalidated），登录页据此
    // 显示准确文案；没有可识别原因时才退回 session-expired。
    const reason = normalizeLogoutReason(authStore.lastLogoutReason) || 'session-expired'
    router.push({
      name: 'login',
      query: { reason },
    })
  }
)

watch(
  [isAuthenticated, () => authStore.sessionGeneration],
  async ([isLoggedIn]) => {
    await syncChatLifecycle(isLoggedIn)
  },
  { immediate: true }
)

function handleAppVisibility() {
  // 微信回调页由 exchange/register 自己换票，旧令牌的 /auth/me 不能在这里
  // 抢先返回 401 把新会话清掉。
  if (route.meta.skipAuthBootstrap) return
  if (document.visibilityState !== 'visible' || !authStore.isAuthenticated) return
  // 恢复前台时同时检查 WS 活性：仍 OPEN 但 pong 超时的半开连接会被替换；
  // healthy 连接保持不动，focus/visibility 双事件不会创建重复 socket。
  chatStore.recoverWebSocketIfStale()
  // 后台可能刚调整了发单权限/发单封禁/全站管控：长驻标签页里的 user 快照
  // 会过期，这里按节流刷新一次 /auth/me，让按钮与服务端权限保持一致。
  if (Date.now() - lastMeRefreshAt > 15_000) {
    lastMeRefreshAt = Date.now()
    authStore.fetchCurrentUser().catch(() => {})
  }
  // 移动浏览器从后台恢复时，页面冻结期间可能错过通知，立即做一次对账。
  const generation = authGeneration
  pollOrderNotifications({ generation, force: true }).catch(() => {})
  notificationsStore.fetchUnreadCount({
    isCurrent: () => authStore.isAuthenticated && generation === authGeneration,
  }).catch(() => {})
}

onMounted(() => {
  // 兜底自愈：公共页/深链冷加载时路由守卫不一定触发会话恢复，这里补一次
  // initialize（内部有并发去重，与守卫的 fetchCurrentUser 互不冲突）。
  // 修复"带着有效登录凭证打开站点却停在未登录态"。
  // 微信回调页除外：旧令牌 /auth/me 的 401 会清掉 exchange 刚写入的新令牌。
  if (!authStore.isAuthenticated && !route.meta.skipAuthBootstrap) {
    authStore.initialize().catch(() => {})
  }
  document.addEventListener('visibilitychange', handleAppVisibility)
  window.addEventListener('focus', handleAppVisibility)
  window.addEventListener('online', handleNetworkOnline)
  // 长驻页面（微信 XWEB 等）不会主动刷新 index.html：定期比对服务器入口，
  // 发版后提示用户刷新，避免旧前端继续按旧规则发单。
  appUpdateStore.start()
})

function handleNetworkOnline() {
  if (!authStore.isAuthenticated) return
  chatStore.recoverWebSocketIfStale()
}

watch(
  () => chatStore.socketStatus,
  async (status) => {
    if (isAuthenticated.value && status === 'connected') {
      // 半开/断线期间服务端已写库但 WS 没送达的通知，重连后立即补拉一次；
      // 若撞上在飞轮询，force 会排队到 finally 后补跑，不会被吞掉。
      lastNotifReconcileAt = 0
      lastNotifAttemptAt = 0
      pollOrderNotifications({ generation: authGeneration, force: true }).catch(() => {})
      await chatStore.fetchUnreadSummary()
    }
  }
)

onBeforeUnmount(() => {
  authGeneration += 1
  notifRequestSeq += 1
  stopUnreadPolling()
  stopNotifPolling()
  document.removeEventListener('visibilitychange', handleAppVisibility)
  window.removeEventListener('focus', handleAppVisibility)
  window.removeEventListener('online', handleNetworkOnline)
  appUpdateStore.stop()
  chatStore.disconnectWebSocket()
})
</script>

<template>
  <!-- main-with-tabbar 挂在包住 main+footer 的外层：移动端固定 Tab 栏不再盖住页脚内容 -->
  <div class="min-h-screen" :class="{ 'main-with-tabbar': showTabBar }">
    <nav class="app-header">
      <!-- 桌面顶栏 -->
      <div class="shell-container hidden min-h-16 items-center justify-between gap-4 py-3 md:flex">
        <button type="button" class="brand-lockup shrink-0 text-left" @click="router.push({ name: 'home' })">
          <img v-if="siteLogo" :src="siteLogo" class="brand-mark !h-9 !w-9 object-cover" alt="" /><span v-else class="brand-mark !h-9 !w-9 !text-sm" aria-hidden="true">◆</span>
          <!-- md–lg 只留 logo：品牌名在这一档会把顶栏挤到换行（820px 实测溢出），
               lg+ 空间足够再显示完整站名。 -->
          <p class="brand-lockup__title hidden whitespace-nowrap text-base text-ink-1 lg:block">{{ siteName }}</p>
        </button>

        <div class="flex min-w-0 items-center justify-center gap-0.5 lg:gap-1">
          <button
            v-for="item in primaryNavItems"
            :key="item.key"
            type="button"
            :class="item.active ? 'app-nav-link app-nav-link-active' : 'app-nav-link'"
            @click="item.action"
          >
            <AppNavIcon :name="item.icon" />
            <span>{{ item.label }}</span>
            <ChatUnreadBadge v-if="item.badge" :count="item.badge" />
          </button>
        </div>

        <div class="flex items-center justify-end gap-1.5">
          <!-- 搜索：弱化为纯图标按钮，去掉占宽的「搜索需求 / 标签」文字卡片 -->
          <button
            type="button"
            class="app-icon-button"
            title="搜索需求 / 标签"
            aria-label="搜索需求 / 标签"
            @click="openSearch"
          >
            <svg class="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <circle cx="11" cy="11" r="7" />
              <path d="m20 20-3.5-3.5" />
            </svg>
          </button>

          <ThemeToggle />

          <!-- 用户区四块（角色徽标 / 用户名 / 设置 / 退出）合并为一个菜单，
               避免右端一排独立卡片把中间导航挤窄。 -->
          <div v-if="isAuthenticated" ref="userMenuRef" class="relative">
            <button
              type="button"
              class="user-menu__trigger"
              :aria-expanded="userMenuOpen ? 'true' : 'false'"
              aria-haspopup="menu"
              @click="userMenuOpen = !userMenuOpen"
            >
              <span class="user-menu__avatar">{{ avatarText }}</span>
              <span class="hidden max-w-[9rem] truncate text-sm font-semibold text-ink-1 xl:inline">{{ user?.username || copy.profile }}</span>
              <svg class="hidden h-4 w-4 text-ink-3 xl:block" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path :d="userMenuOpen ? 'm6 15 6-6 6 6' : 'm6 9 6 6 6-6'" />
              </svg>
            </button>

            <div v-if="userMenuOpen" class="user-menu__panel" role="menu">
              <div class="user-menu__head">
                <p class="truncate text-sm font-semibold text-ink-1">{{ user?.username || copy.profile }}</p>
                <span :class="[roleMeta.badgeClass, 'mt-1 inline-flex shrink-0 whitespace-nowrap']">{{ roleMeta.label }}</span>
              </div>
              <router-link to="/profile" class="user-menu__item" role="menuitem" @click="userMenuOpen = false">
                <span>个人中心</span>
              </router-link>
              <router-link to="/settings" class="user-menu__item" role="menuitem" @click="userMenuOpen = false">
                <span>设置</span>
              </router-link>
              <button type="button" class="user-menu__item user-menu__item--danger" role="menuitem" @click="onUserMenuLogout">
                {{ copy.logout }}
              </button>
            </div>
          </div>
          <template v-else>
            <router-link to="/login" class="btn-ghost !px-4">{{ copy.login }}</router-link>
            <router-link to="/register" class="btn-primary !px-4 hidden sm:inline-flex">{{ copy.signup }}</router-link>
          </template>
        </div>
      </div>

      <!-- 移动端顶栏：品牌 logo + 搜索 + 主题切换 + 用户头像 -->
      <div class="shell-container flex min-h-14 items-center justify-between gap-2 py-2 md:hidden">
        <button type="button" class="brand-lockup" @click="router.push({ name: 'home' })">
          <img v-if="siteLogo" :src="siteLogo" class="brand-mark !h-9 !w-9 object-cover" alt="" /><span v-else class="brand-mark !h-9 !w-9 !text-sm" aria-hidden="true">◆</span>
        </button>

        <div class="flex items-center gap-1">
          <button
            type="button"
            class="inline-flex h-11 w-11 items-center justify-center rounded-full text-ink-2 transition-colors duration-base hover:bg-surface-3 hover:text-ink-1"
            title="搜索"
            aria-label="搜索"
            @click="openSearch"
          >
            <svg class="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <circle cx="11" cy="11" r="7" />
              <path d="m20 20-3.5-3.5" />
            </svg>
          </button>

          <ThemeToggle />

          <router-link
            v-if="isAuthenticated"
            to="/profile"
            class="flex h-11 w-11 items-center justify-center rounded-full bg-primary-soft text-sm font-semibold text-primary"
            :title="user?.username || copy.profile"
            aria-label="个人中心"
          >
            {{ avatarText }}
          </router-link>
          <router-link
            v-else
            to="/login"
            class="btn-primary !px-4"
          >
            {{ copy.login }}
          </router-link>
        </div>
      </div>
    </nav>

    <!-- 不设 z-10：main 一旦形成堆叠上下文，页内弹窗 z-50 会被根级 z-40 的
         底部 Tab 栏盖住（按钮点不到）。保持 z-index auto 让弹窗全局置顶。 -->
    <main class="relative">
      <router-view v-slot="{ Component }">
        <transition name="page-fade" mode="out-in">
          <component :is="Component" />
        </transition>
      </router-view>

      <!-- 网页内新消息推送 toast：有新消息才弹，自动消失，可点 X 关；点击内容直达会话 -->
      <teleport to="body">
        <div class="pointer-events-none fixed left-1/2 top-4 z-[60] flex w-[calc(100vw-2rem)] max-w-sm -translate-x-1/2 flex-col gap-2">
          <transition-group name="page-fade">
            <div
              v-for="toast in toastsStore.toasts"
              :key="toast.id"
              class="pointer-events-auto flex w-full items-start gap-2 rounded-card border border-line-1 bg-surface px-4 py-3 shadow-lg"
            >
              <button
                type="button"
                class="flex min-w-0 flex-1 flex-col text-left"
                @click="handleToastClick(toast)"
              >
                <span class="truncate text-sm font-semibold text-ink-1">{{ toast.title }}</span>
                <span v-if="toast.body" class="mt-0.5 truncate text-xs text-ink-2">{{ toast.body }}</span>
              </button>
              <button
                type="button"
                class="shrink-0 rounded-full p-1 text-ink-3 transition-colors duration-base hover:bg-surface-3 hover:text-ink-1"
                aria-label="关闭提示"
                @click.stop="toastsStore.dismissToast(toast.id)"
              >
                <svg class="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true">
                  <path d="M6 6l12 12M18 6L6 18" />
                </svg>
              </button>
            </div>
          </transition-group>
        </div>
      </teleport>

      <AnnouncementModal
        v-if="isAuthenticated && announcementsStore.active"
        :announcement="announcementsStore.active"
        @close="announcementsStore.closeActive"
      />
    </main>

    <footer v-if="!hideFooter" class="mt-4 border-t border-line-1 bg-surface/60">
      <div class="shell-container flex flex-col gap-8 py-10 lg:flex-row lg:items-start lg:justify-between">
        <div class="max-w-sm space-y-3">
          <div class="brand-lockup">
            <img v-if="siteLogo" :src="siteLogo" class="brand-mark !h-8 !w-8 object-cover" alt="" /><span v-else class="brand-mark !h-8 !w-8 !text-xs" aria-hidden="true">◆</span>
            <p class="brand-lockup__title text-sm text-ink-1">{{ siteName }}</p>
          </div>
          <p class="text-sm leading-7 text-ink-3">{{ copy.footerLine }}</p>
        </div>

        <div class="grid gap-8 sm:grid-cols-2">
          <div class="space-y-3">
            <p class="text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-3">导航</p>
            <div class="flex flex-col items-start gap-2.5">
              <router-link to="/search?type=all" class="text-sm text-ink-2 transition-colors duration-base hover:text-primary">{{ copy.advancedSearch }}</router-link>
              <router-link v-if="isAuthenticated" to="/orders" class="text-sm text-ink-2 transition-colors duration-base hover:text-primary">{{ copy.myOrders }}</router-link>
              <router-link to="/games" class="text-sm text-ink-2 transition-colors duration-base hover:text-primary">{{ copy.games }}专区</router-link>
            </div>
          </div>
          <div class="space-y-3">
            <p class="text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-3">服务</p>
            <div class="flex flex-col items-start gap-2.5">
              <router-link v-if="isAuthenticated && !isAdmin" to="/services" class="text-sm text-ink-2 transition-colors duration-base hover:text-primary">{{ copy.boosterDesk }}</router-link>
              <button
                v-if="isAuthenticated"
                type="button"
                class="text-left text-sm text-ink-2 transition-colors duration-base hover:text-primary disabled:cursor-not-allowed disabled:opacity-60"
                :disabled="adminContactLoading"
                @click="handleContactAdmin"
              >
                {{ adminContactLoading ? '打开中...' : '联系管理员' }}
              </button>
            </div>
          </div>
        </div>
      </div>
      <!-- 页脚最底部自定义 HTML：默认显示 ICP 备案号（后台「站点管理」可编辑） -->
      <div v-if="siteFooterHtml" class="shell-container">
        <div class="footer-html border-t border-line-1 py-5 text-center text-xs leading-6 text-ink-3" v-html="siteFooterHtml"></div>
      </div>
    </footer>

    <!-- 移动端固定底部 Tab：< md 显示，5 个（大厅/订单/钱包/消息/我的） -->
    <nav v-if="showTabBar" class="app-tabbar" aria-label="移动端主导航">
      <router-link
        v-for="item in mobileTabItems"
        :key="item.key"
        :to="item.to"
        :class="item.active ? 'app-tabbar__item app-tabbar__item-active' : 'app-tabbar__item'"
      >
        <span class="relative">
          <AppNavIcon :name="item.icon" />
          <span v-if="item.badge" class="tabbar-badge">{{ item.badge > 99 ? '99+' : item.badge }}</span>
        </span>
        <span class="app-tabbar__label">{{ item.label }}</span>
      </router-link>
    </nav>

    <AppUpdateBanner />
  </div>
</template>

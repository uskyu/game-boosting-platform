/**
 * Vue Router configuration.
 */

import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { useSiteStore } from '@/stores/site'
import { isChunkLoadError } from '@/utils/appVersion'

const routes = [
  {
    // IA v2：/ = 订单大厅（产品心脏，路由名保持 home）
    path: '/',
    name: 'home',
    component: () => import('@/views/OrderHallView.vue'),
    meta: { title: '订单大厅' },
  },
  {
    // 旧访问路径兼容：/home 301 到 /
    path: '/home',
    redirect: { name: 'home' },
  },
  {
    path: '/login',
    name: 'login',
    component: () => import('@/views/LoginView.vue'),
    meta: { title: '登录', guest: true },
  },
  {
    path: '/register',
    name: 'register',
    component: () => import('@/views/RegisterView.vue'),
    meta: { title: '注册', guest: true },
  },
  {
    // 微信授权回调完成页：公开页面，不标记 guest，避免已登录用户被守卫
    // 提前重定向走，导致扫码绑定流程无法完成。
    path: '/wechat/register',
    name: 'wechat-register',
    component: () => import('@/views/WechatRegisterView.vue'),
    // 回调页自己负责 pending/register 换票，不能再让路由守卫先用旧令牌
    // 拉 /auth/me，否则旧会话 401 会把刚换到的新令牌清掉。
    meta: { title: '微信注册', skipAuthBootstrap: true },
  },
  {
    path: '/wechat/complete',
    name: 'wechat-complete',
    component: () => import('@/views/WechatCompleteView.vue'),
    meta: { title: '微信授权', skipAuthBootstrap: true },
  },
  {
    // “我的订单”入口（不在主导航，从用户区 /profile 进入）
    path: '/orders',
    name: 'orders',
    component: () => import('@/views/OrderList.vue'),
    meta: { title: '我的订单', requiresAuth: true },
  },
  {
    path: '/my-order-analytics',
    name: 'my-order-analytics',
    component: () => import('@/views/MyOrderAnalyticsView.vue'),
    meta: { title: '我的发单数据', requiresAuth: true },
  },
  {
    // 发单人黑名单（入口只对 canPublish 用户显示；后端同样按权限 403 兜底）
    path: '/blacklist',
    name: 'blacklist',
    component: () => import('@/views/BlacklistView.vue'),
    meta: { title: '黑名单', requiresAuth: true },
  },
  {
    // 游戏专区（次级页面，原首页内容权重收敛）
    path: '/games',
    name: 'games',
    component: () => import('@/views/GameCategoryView.vue'),
    meta: { title: '游戏专区' },
  },
  {
    path: '/games/:id',
    name: 'game-zone',
    component: () => import('@/views/GameZoneView.vue'),
    meta: { title: '游戏专区' },
    props: true,
  },
  {
    path: '/services',
    name: 'services',
    component: () => import('@/views/ServiceListView.vue'),
    meta: { title: '陪玩服务' },
  },
  {
    path: '/services/:id',
    name: 'service-detail',
    component: () => import('@/views/ServiceDetailView.vue'),
    meta: { title: '服务详情' },
    props: true,
  },
  {
    path: '/booster/:id',
    name: 'booster-profile',
    component: () => import('@/views/BoosterProfileView.vue'),
    meta: { title: '代练主页' },
    props: true,
  },
  {
    path: '/search',
    name: 'search',
    component: () => import('@/views/SearchResultView.vue'),
    meta: { title: '搜索结果' },
  },
  {
    // 发单权限自助申请 / 查询（无发单权限的用户也可访问）
    path: '/publish-permission',
    name: 'publish-permission',
    component: () => import('@/views/PublishPermissionView.vue'),
    meta: { title: '发单权限', requiresAuth: true },
  },
  {
    path: '/orders/create',
    name: 'order-create',
    component: () => import('@/views/OrderCreate.vue'),
    meta: { title: '发布订单', requiresAuth: true, requiresPublishPermission: true },
  },
  {
    path: '/orders/:id',
    name: 'order-detail',
    component: () => import('@/views/OrderDetail.vue'),
    meta: { title: '订单详情', requiresAuth: true },
    props: true,
  },
  {
    // 售后申请（我的派单卡片「售后」按钮进入）
    path: '/orders/:id/after-sale/apply',
    name: 'afterSaleApply',
    component: () => import('@/views/AfterSaleApplyView.vue'),
    meta: { title: '售后申请', requiresAuth: true },
    props: true,
  },
  {
    path: '/messages',
    name: 'message-center',
    component: () => import('@/views/MessageCenterView.vue'),
    meta: { title: '消息中心', requiresAuth: true },
  },
  {
    path: '/chat',
    name: 'chat-list',
    redirect: { name: 'message-center', query: { tab: 'chat' } },
  },
  {
    path: '/chat/:id',
    name: 'chat-detail',
    component: () => import('@/views/ChatDetailView.vue'),
    meta: { title: '聊天详情', requiresAuth: true },
    props: true,
  },
  {
    path: '/notifications',
    name: 'notifications',
    redirect: { name: 'message-center', query: { tab: 'notifications' } },
  },
  {
    path: '/settings',
    name: 'settings',
    component: () => import('@/views/SettingsView.vue'),
    meta: { title: '设置', requiresAuth: true },
  },
  {
    path: '/profile',
    name: 'profile',
    component: () => import('@/views/ProfileView.vue'),
    meta: { title: '个人中心', requiresAuth: true },
  },
  {
    path: '/wallet',
    name: 'wallet',
    component: () => import('@/views/WalletView.vue'),
    meta: { title: '我的钱包', requiresAuth: true },
  },
  {
    path: '/deposit',
    name: 'deposit',
    component: () => import('@/views/DepositView.vue'),
    meta: { title: '我的保证金', requiresAuth: true },
  },
  {
    path: '/admin',
    name: 'admin',
    component: () => import('@/views/AdminView.vue'),
    meta: { title: '管理台', requiresAuth: true, adminOnly: true },
  },
  {
    path: '/admin/dispatch/:id',
    name: 'admin-dispatch-detail',
    component: () => import('@/views/AdminDispatchDetail.vue'),
    meta: { title: '派单处理', requiresAuth: true, adminOnly: true },
    props: true,
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('@/views/NotFound.vue'),
    meta: { title: '页面不存在' },
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior(to, from, savedPosition) {
    if (savedPosition) {
      return savedPosition
    }

    if (to.hash) {
      return {
        el: to.hash,
        top: 96,
        behavior: 'smooth',
      }
    }

    return { top: 0 }
  },
})

router.beforeEach(async (to, from, next) => {
  const siteStore = useSiteStore()
  const authStore = useAuthStore()

  // 站点设置不阻塞导航：先用默认品牌渲染，后台取到后更新标题。
  // 弱网下串行等待它会推迟整个页面的首个绘制。
  const setDocTitle = () => {
    const brand = siteStore.settings.site_name || '游戏服务平台'
    document.title = `${to.meta.title || brand} - ${brand}`
  }
  setDocTitle()
  siteStore.fetchSettings().then(setDocTitle)

  // 记录本次导航内是否已经强制刷新过 /auth/me：冷加载分支刚拉过时，
  // 发单权限判定直接复用，避免同一导航重复请求。
  let userRefreshedForNavigation = false

  // 微信回调页由 wechatExchange/wechatRegister 自己换票；这里禁止用旧令牌
  // 发起 /auth/me，避免旧 sid 先返回 401 后把刚换到的新登录态清掉。
  if (!to.meta.skipAuthBootstrap) {
    if (!authStore.accessToken && authStore.refreshToken && !authStore.user) {
      // 冷加载时 access 已过期/丢失但 refresh 还在：先恢复会话再判断，
      // 否则带着有效凭证访问受保护页会被误踹到登录页（"不自动登录"）。
      await authStore.initialize()
      userRefreshedForNavigation = true
    } else if (authStore.accessToken && !authStore.user) {
      if (to.meta.adminOnly || to.meta.guest || to.meta.requiresPublishPermission) {
        // admin 判定 / 已登录访问登录页 / 发单权限判定需要准确身份，保持阻塞等待
        await authStore.fetchCurrentUser()
        userRefreshedForNavigation = true
      } else {
        // 普通页面不阻塞渲染：后台补全用户信息；会话失效由 401 拦截器兜底（刷新令牌或跳登录）
        authStore.fetchCurrentUser()
      }
    }
  }

  // 有 token 就放行，身份由后台请求补全；无 token 才立刻去登录
  if (to.meta.requiresAuth && !authStore.accessToken) {
    next({ name: 'login', query: { redirect: to.fullPath } })
    return
  }

  if (to.meta.adminOnly && !authStore.isAdmin) {
    next({ name: 'home' })
    return
  }

  if (to.meta.requiresPublishPermission) {
    // 发单权限必须以服务端最新快照为准：管理员可能刚切换全站管控/封禁某个用户，
    // 长驻会话里的 user 缓存会过期。进入发单页时总是刷新 /auth/me（冷加载分支
    // 刚拉过则复用），再检查 canPublish。
    if (!userRefreshedForNavigation) {
      await authStore.fetchCurrentUser()
    }
    // user 为空说明 /auth/me 没拿到有效身份（失败/未就绪），不能按默认放行；
    // 后端仍会兜底 403，但前端也不应把未验证会话放进发单页。
    if (!authStore.user || !authStore.canPublish) {
      next({ name: 'publish-permission', query: { redirect: to.fullPath } })
      return
    }
  }

  // 已登录用户也可能是微信绑定失败后被后端带到 /login?wechat_error=...：
  // 放行这一次，让登录页把失败原因显示出来，而不是静默跳回首页。
  if (to.meta.guest && authStore.isAuthenticated && !to.query.wechat_error) {
    next({ name: 'home' })
    return
  }

  next()
})

// 懒加载 chunk 404：旧 index.html 引用了已不存在的旧 chunk（发版后客户端仍
// 停留在旧页面）。页面已无法继续工作，直接强制重载一次拿到新入口；用
// sessionStorage 做 30 秒防抖，避免异常情况下反复刷新。
router.onError((error) => {
  if (!isChunkLoadError(error)) return
  try {
    const key = 'chunk_reload_at'
    const now = Date.now()
    const last = Number(window.sessionStorage.getItem(key) || 0)
    if (now - last < 30_000) return
    window.sessionStorage.setItem(key, String(now))
  } catch {
    // sessionStorage 不可用（隐私模式）时仍然刷新，但无法防抖
  }
  window.location.reload()
})

export default router

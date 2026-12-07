/**
 * Authentication store using Pinia.
 * Manages user authentication state, tokens, and auth operations.
 */

import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import api, { refreshAccessToken } from '@/utils/api'
import { normalizeLogoutReason, reasonFromError } from '@/utils/authReason'
import { beginSessionRotation, resetSessionRotation } from '@/utils/sessionRotation'

const DEVICE_ID_STORAGE_KEY = 'device_id'

// 同一浏览器的稳定设备标识：后端按它复用会话行、并把超限账号最早登录的
// 设备踢下线（WS close 4002）。没有 crypto.randomUUID（旧内核/非安全上下文）
// 时用 Math.random 拼一个 UUID v4 形态的字符串兜底。
function createDeviceId() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (char) => {
    const random = (Math.random() * 16) | 0
    const value = char === 'x' ? random : (random & 0x3) | 0x8
    return value.toString(16)
  })
}

function readOrCreateDeviceId() {
  try {
    const existing = localStorage.getItem(DEVICE_ID_STORAGE_KEY)
    if (existing) return existing
    const created = createDeviceId()
    localStorage.setItem(DEVICE_ID_STORAGE_KEY, created)
    return created
  } catch {
    // 隐私模式/存储被禁用：本次会话内仍保持同一 id，只是一个不持久的临时值
    return createDeviceId()
  }
}

export const useAuthStore = defineStore('auth', () => {
  // State
  const user = ref(null)
  const deviceId = ref(readOrCreateDeviceId())
  const accessToken = ref(localStorage.getItem('access_token') || null)
  const refreshToken = ref(localStorage.getItem('refresh_token') || null)
  const loading = ref(false)
  const error = ref(null)
  // Monotonic session generation invalidates in-flight requests when the
  // authenticated account changes or the current session is logged out.
  const sessionGeneration = ref(0)
  // 最近一次退出的原因（null = 用户主动登出）。被服务端踢下线时写入
  // device-limit / password-changed / password-reset / account-disabled /
  // session-expired / session-invalidated（映射见 utils/authReason.js），
  // 让登录页能解释"为什么突然回到这里"，而不是让用户一脸茫然地重新输入
  // 密码。持久化到 sessionStorage：被踢后整页刷新/重开标签页也能保留原因
  // （内存里的 ref 会随刷新丢失）。
  const readStoredLogoutReason = () => {
    try {
      return sessionStorage.getItem('logout_reason') || null
    } catch {
      return null
    }
  }
  const lastLogoutReason = ref(readStoredLogoutReason())

  // Getters
  const isAuthenticated = computed(() => !!accessToken.value && !!user.value)
  // 平台模型：管理员（老板）发单，其余注册用户一律视为打手，可抢单/交付/提现
  const isBooster = computed(() => !!user.value && user.value.role !== 'ADMIN')
  const isAdmin = computed(() => user.value?.role === 'ADMIN')
  const userRole = computed(() => user.value?.role || null)
  // 发单/接单权限：管理员不受限。发单以后端快照 can_publish_effective 为准
  // （全站开放/管理员/个人封禁的最终判定），旧响应没有该字段时回退到
  // publish_banned / can_publish 的默认放行逻辑，兼容旧接口和旧测试 fixture。
  const canPublish = computed(() => {
    if (isAdmin.value) return true
    if (user.value?.can_publish_effective === true) return true
    if (user.value?.can_publish_effective === false) return false
    if (user.value?.publish_banned === true) return false
    return user.value?.can_publish !== false
  })
  const canAccept = computed(() => isAdmin.value || user.value?.can_accept !== false)

  // Actions
  let authRequestSeq = 0

  function setTokens(access, refresh) {
    accessToken.value = access
    refreshToken.value = refresh
    localStorage.setItem('access_token', access)
    localStorage.setItem('refresh_token', refresh)
  }

  function clearTokens() {
    accessToken.value = null
    refreshToken.value = null
    localStorage.removeItem('access_token')
    localStorage.removeItem('refresh_token')
  }

  function setUser(userData) {
    const previousUserId = user.value?.id ?? null
    const nextUserId = userData?.id ?? null
    if (previousUserId !== nextUserId && (previousUserId !== null || nextUserId !== null)) {
      sessionGeneration.value += 1
    }
    user.value = userData
  }

  async function fetchCaptcha() {
    try {
      const response = await api.get('/auth/captcha')
      return { success: true, captchaId: response.data.captcha_id, image: response.data.image }
    } catch (err) {
      return { success: false, error: err.message }
    }
  }

  // 微信扫码相关请求独立于邮箱登录的 loading：登录/注册按钮的 loading 不能被
  // 状态查询、授权码换取等后台动作卡住。错误结构保留 detail.code，页面可据此
  // 区分「二维码过期」「邮箱已注册」等需要不同引导的情况。
  function wechatError(err) {
    return {
      success: false,
      error: err?.message || '请求失败',
      status: err?.status,
      code: err?.original?.response?.data?.detail?.code || null,
    }
  }

  async function fetchWechatStatus() {
    try {
      const response = await api.get('/auth/wechat/status', { withCredentials: true })
      return {
        success: true,
        enabled: response.data?.enabled === true,
        configured: response.data?.configured === true,
      }
    } catch (err) {
      return wechatError(err)
    }
  }

  async function wechatAuthorize({ mode, redirect, deviceId: providedDeviceId } = {}) {
    try {
      const response = await api.post(
        '/auth/wechat/authorize',
        {
          mode,
          device_id: providedDeviceId || deviceId.value,
          redirect: redirect || '/',
        },
        { withCredentials: true },
      )
      return { success: true, data: response.data }
    } catch (err) {
      return wechatError(err)
    }
  }

  async function wechatBindAuthorize(password, redirect = '/profile') {
    try {
      const response = await api.post(
        '/auth/wechat/bind/authorize',
        {
          current_password: password,
          device_id: deviceId.value,
          redirect,
        },
        { withCredentials: true },
      )
      return { success: true, data: response.data }
    } catch (err) {
      return wechatError(err)
    }
  }

  async function fetchWechatPending() {
    try {
      const response = await api.get('/auth/wechat/pending', {
        withCredentials: true,
        skipAuthRedirect: true,
      })
      const data = response.data || {}
      return {
        success: true,
        nickname: data.nickname || '',
        avatar_url: data.avatar_url || '',
        expires_in: data.expires_in,
      }
    } catch (err) {
      return wechatError(err)
    }
  }

  async function wechatRegister({ email, username, password }) {
    try {
      const response = await api.post(
        '/auth/wechat/register',
        {
          email,
          username,
          password,
          device_id: deviceId.value,
        },
        { withCredentials: true, skipAuthRedirect: true },
      )
      const { access_token, refresh_token, user: userData } = response.data || {}
      if (access_token && refresh_token) {
        setTokens(access_token, refresh_token)
      }
      if (userData) {
        setUser(userData)
      }
      clearLogoutReason()
      return { success: true }
    } catch (err) {
      return wechatError(err)
    }
  }

  async function wechatExchange() {
    try {
      const response = await api.post('/auth/wechat/exchange', undefined, {
        withCredentials: true,
        skipAuthRedirect: true,
      })
      const { access_token, refresh_token, user: userData } = response.data || {}
      if (access_token && refresh_token) {
        setTokens(access_token, refresh_token)
      }
      if (userData) {
        setUser(userData)
      }
      clearLogoutReason()
      return { success: true }
    } catch (err) {
      return wechatError(err)
    }
  }

  async function fetchWechatBinding() {
    try {
      const response = await api.get('/auth/wechat/binding')
      const data = response.data || {}
      return {
        success: true,
        bound: data.bound === true,
        nickname: data.nickname || '',
        avatar_url: data.avatar_url || '',
        bound_at: data.bound_at || null,
        last_login_at: data.last_login_at || null,
        enabled: data.enabled === true,
      }
    } catch (err) {
      return wechatError(err)
    }
  }

  async function wechatUnbind(password) {
    try {
      const response = await api.post('/auth/wechat/unbind', { current_password: password })
      return {
        success: true,
        message: response.data?.message || '已解除微信绑定',
      }
    } catch (err) {
      return wechatError(err)
    }
  }

  async function register(email, username, password, captchaId, captchaCode) {
    loading.value = true
    error.value = null
    
    try {
      // 注册验证码关闭时后端不要求这两个字段：只在拿到验证码时提交，
      // 避免把空串当成一次无效的验证码校验。
      const payload = {
        email,
        username,
        password,
        device_id: deviceId.value,
      }
      if (captchaId) payload.captcha_id = captchaId
      if (captchaCode) payload.captcha_code = captchaCode

      const response = await api.post('/auth/register', payload)
      
      const { access_token, refresh_token, user: userData } = response.data
      setTokens(access_token, refresh_token)
      setUser(userData)
      
      return { success: true }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message, status: err.status }
    } finally {
      loading.value = false
    }
  }

  async function login(email, password) {
    loading.value = true
    error.value = null
    
    try {
      const response = await api.post('/auth/login', {
        email,
        password,
        // 后端按 device_id 复用同一浏览器的会话，并据此执行同时在线设备上限
        device_id: deviceId.value,
      })
      
      const { access_token, refresh_token, user: userData } = response.data
      setTokens(access_token, refresh_token)
      setUser(userData)
      
      return { success: true }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message }
    } finally {
      loading.value = false
    }
  }

  // 并发去重：路由守卫、生命周期、initialize 可能同时请求 /auth/me。
  // 只有同一 token/session 的请求才共享，避免账号切换时复用旧 Promise。
  let meInFlight = null
  let meInFlightToken = null
  let meInFlightGeneration = null

  async function fetchCurrentUser() {
    if (!accessToken.value) {
      return { success: false }
    }
    const generation = sessionGeneration.value
    const token = accessToken.value
    if (meInFlight && meInFlightToken === token && meInFlightGeneration === generation) {
      return meInFlight
    }
    const requestSeq = ++authRequestSeq
    meInFlightToken = token
    meInFlightGeneration = generation
    meInFlight = (async () => {
      loading.value = true
      error.value = null
      try {
        const response = await api.get('/auth/me')
        // 注意：这里不能用 token 是否变化来判断 stale——401 拦截器刷新令牌是
        // 请求成功路径的常态（冷加载 access 过期时），刷新后 token 必然变化，
        // 但响应就是同一个账号的有效会话；把这种结果当 stale 丢弃会导致
        // "带着新令牌却永远未登录"。账号切换/登出由 sessionGeneration 覆盖。
        if (requestSeq !== authRequestSeq || generation !== sessionGeneration.value) {
          return { success: false, stale: true }
        }
        setUser(response.data)
        return { success: true }
      } catch (err) {
        // Token might be invalid, clear everything, but only for this session.
        if (requestSeq !== authRequestSeq || generation !== sessionGeneration.value) {
          return { success: false, stale: true, error: err.message }
        }
        if (err.status === 401) {
          // 拦截器可能刚按结构化 detail.code 写入精确原因（改密码/设备超限/
          // 管理员重置/停用/过期）；已有原因时不能再用无参 logout 清掉它。
          const reason = normalizeLogoutReason(lastLogoutReason.value)
            || reasonFromError(err)
          logout(reason)
        } else {
          error.value = err.message
        }
        return { success: false, error: err.message }
      } finally {
        if (requestSeq === authRequestSeq) {
          loading.value = false
          meInFlight = null
          meInFlightToken = null
          meInFlightGeneration = null
        }
      }
    })()
    return meInFlight
  }

  async function updateProfile(data) {
    loading.value = true
    error.value = null
    
    try {
      const response = await api.put('/auth/me', data)
      setUser(response.data)
      return { success: true }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message }
    } finally {
      loading.value = false
    }
  }

  // 改密码会作废旧令牌并返回新令牌。在这段"令牌正在轮换"的窗口里，其他
  // 在飞请求可能带着旧令牌拿到 401 —— 此时绝不能走刷新（旧 refresh 已被
  // 服务端版本号作废，刷新必失败 → 把操作者自己当成被盗号踢下线）。闸门
  // 让拦截器先等轮换完成，再用新令牌重放。
  async function changePassword(currentPassword, newPassword) {
    loading.value = true
    error.value = null
    const endRotation = beginSessionRotation()

    try {
      const response = await api.post(
        '/auth/change-password',
        {
          current_password: currentPassword,
          new_password: newPassword,
        },
        // 本请求自己不能等闸门，否则会等自己形成死锁
        { skipSessionRotationWait: true },
      )
      const { access_token, refresh_token, user: userData } = response.data
      if (access_token && refresh_token) {
        setTokens(access_token, refresh_token)
      }
      if (userData) {
        setUser(userData)
      }
      return { success: true }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message }
    } finally {
      endRotation()
      loading.value = false
    }
  }

  function logout(reason = null) {
    const normalizedReason = normalizeLogoutReason(reason)
    authRequestSeq += 1
    meInFlight = null
    meInFlightToken = null
    meInFlightGeneration = null
    sessionGeneration.value += 1
    resetSessionRotation()
    lastLogoutReason.value = normalizedReason
    try {
      if (normalizedReason) sessionStorage.setItem('logout_reason', normalizedReason)
      else sessionStorage.removeItem('logout_reason')
    } catch { /* 隐私模式下不可用，忽略 */ }
    clearTokens()
    user.value = null
    error.value = null
    // 注销会作废在飞的 fetchCurrentUser：其 finally 因序号不匹配跳过复位，
    // 这里必须兜底清掉 loading，否则登录页的按钮会被永久禁用（"一直点没反应"），
    // 只有整页刷新才能恢复。
    loading.value = false
  }

  function clearLogoutReason() {
    lastLogoutReason.value = null
    try {
      sessionStorage.removeItem('logout_reason')
    } catch { /* 隐私模式下不可用，忽略 */ }
  }

  function getSessionContext() {
    return { generation: sessionGeneration.value, userId: user.value?.id ?? null, token: accessToken.value }
  }

  function isCurrentSession(context, { requireAuthenticated = true } = {}) {
    if (!context || context.generation !== sessionGeneration.value || context.token !== accessToken.value) {
      return false
    }
    if (context.userId !== (user.value?.id ?? null)) {
      return false
    }
    return !requireAuthenticated || isAuthenticated.value
  }

  // Initialize - try to fetch user if token exists
  async function initialize() {
    if (accessToken.value) {
      await fetchCurrentUser()
      return
    }
    // 只有 refresh token（access 过期/丢失）也要恢复会话，否则带着有效
    // 登录凭证打开页面会停在未登录态。刷新失败再清空。
    if (refreshToken.value) {
      try {
        await refreshAccessToken({ refreshToken: refreshToken.value, setTokens })
        await fetchCurrentUser()
      } catch (error) {
        // 刷新失败：先按结构化的 detail.code 记下原因，再清令牌/用户。
        // 已有精确原因（例如并发 WS 4002 已写入 device-limit）时不覆盖。
        const reason = normalizeLogoutReason(lastLogoutReason.value)
          || reasonFromError(error)
        logout(reason)
      }
    }
  }

  return {
    // State
    user,
    deviceId,
    accessToken,
    refreshToken,
    loading,
    error,
    sessionGeneration,
    lastLogoutReason,
    // Getters
    isAuthenticated,
    isBooster,
    isAdmin,
    userRole,
    canPublish,
    canAccept,
    // Actions
    setTokens,
    clearTokens,
    setUser,
    fetchCaptcha,
    register,
    login,
    fetchWechatStatus,
    wechatAuthorize,
    wechatBindAuthorize,
    fetchWechatPending,
    wechatRegister,
    wechatExchange,
    fetchWechatBinding,
    wechatUnbind,
    fetchCurrentUser,
    updateProfile,
    changePassword,
    logout,
    clearLogoutReason,
    getSessionContext,
    isCurrentSession,
    initialize,
  }
})

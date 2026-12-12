/**
 * Axios HTTP client configuration with JWT interceptor.
 * Automatically injects authentication token into requests.
 */

import axios from 'axios'
import { useAuthStore } from '@/stores/auth'
import router from '@/router'
import { syncServerTime } from '@/utils/display'
import { getNextRetryDelayMs, shouldRetryRequest } from '@/utils/apiRetry'
import { normalizeLogoutReason, reasonFromError } from '@/utils/authReason'
import { pendingSessionRotation } from '@/utils/sessionRotation'

const rawApiBaseURL = import.meta.env.VITE_API_BASE_URL || '/api/v1'
const apiBaseURL = rawApiBaseURL.endsWith('/')
  ? rawApiBaseURL.slice(0, -1)
  : rawApiBaseURL

function apiPath(path) {
  return `${apiBaseURL}${path}`
}

// Create axios instance with base configuration
const api = axios.create({
  baseURL: apiBaseURL,
  timeout: 30000,
  headers: {
    'Content-Type': 'application/json',
  },
})

// Request interceptor - inject JWT token
api.interceptors.request.use(
  (config) => {
    const authStore = useAuthStore()
    const token = authStore.accessToken
    
    if (token) {
      config.headers.Authorization = `Bearer ${token}`
    }
    
    return config
  },
  (error) => {
    return Promise.reject(error)
  }
)

// ── Token refresh lock ──
// When multiple requests get 401 at the same time, only ONE refresh is
// issued.  The others wait for the same promise.
let refreshPromise = null

// 刷新请求必须带超时：裸 axios 默认 timeout=0（无限等），弱网/黑洞下一旦
// 挂起，所有等 401 恢复的请求都会被这个单飞锁一起卡死（审核弹窗"提交中
// ..."永不结束、必须刷新页面的根因之一）。15 秒拿不到就按会话失效处理。
export function refreshAccessToken(authStore) {
  if (!refreshPromise) {
    refreshPromise = axios
      .post(
        apiPath('/auth/refresh'),
        { refresh_token: authStore.refreshToken },
        { timeout: 15000 },
      )
      .then((res) => {
        const { access_token, refresh_token } = res.data
        authStore.setTokens(access_token, refresh_token)
        return access_token
      })
      .finally(() => {
        refreshPromise = null
      })
  }
  return refreshPromise
}

// ── Error message extraction ──
// 后端 422 验证失败返回 { detail, errors: [{field, message}] }，把 errors 的
// 具体原因合并成一句可读文案；其余错误沿用 detail。所有 store/页面统一受益。
function readableApiError(error) {
  const data = error.response?.data
  const messages = []

  if (Array.isArray(data?.errors)) {
    for (const item of data.errors) {
      if (typeof item === 'string') {
        messages.push(item)
      } else if (item?.message) {
        messages.push(item.message)
      }
    }
    if (messages.length > 0) return messages.join('；')
  }

  const detail = data?.detail
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    // 结构化错误（如 {code, message, ...}）：message 作为可读文案；
    // 完整结构保留在 rejected.original，供需要字段级处理的调用方取用。
    if (typeof detail.message === 'string' && detail.message) return detail.message
  }
  if (Array.isArray(detail)) {
    for (const item of detail) {
      if (typeof item === 'string') {
        messages.push(item)
      } else if (item?.msg) {
        messages.push(item.msg)
      }
    }
    if (messages.length > 0) return messages.join('；')
  }

  // 网络层失败（没收到任何响应）：把 axios 的英文原始报错（"timeout of
  // 10000ms exceeded" / "Network Error"）翻译成可操作的中文提示，
  // 避免用户对着一句英文不知道发生了什么。
  if (!data && error.message) {
    if (/timeout/i.test(error.message)) return '网络连接超时，请检查网络后重试'
    if (/network/i.test(error.message)) return '网络连接失败，请检查网络后重试'
  }

  return detail || error.message || '请求失败'
}

// 429 的 Retry-After：优先响应头（标准），其次后端结构化 detail（限流接口
// 统一在 detail.retry_after 里带秒数）。解析失败返回 null，调用方按默认退避。
function readRetryAfterSeconds(error) {
  const response = error.response
  if (!response) return null
  const raw = response.headers?.['retry-after']
    ?? response.headers?.['Retry-After']
    ?? response.data?.detail?.retry_after
  const seconds = Number(raw)
  return Number.isFinite(seconds) && seconds > 0 ? seconds : null
}

// Response interceptor - handle errors and token refresh
api.interceptors.response.use(
  // 每个响应的 Date 头用于校准服务器时钟（倒计时锚点），见 display.js
  (response) => {
    syncServerTime(response.headers?.date)
    return response
  },
  async (error) => {
    const originalRequest = error.config
    const authStore = useAuthStore()

    // 网络层失败（超时/连接被重置，没收到任何响应）且为幂等 GET：
    // 等待片刻后换一条新连接重试，把跨境链路偶发的连接黑洞对用户隐藏。
    // 只重试一次，且绝不覆盖写请求——见 utils/apiRetry.js。
    if (originalRequest && shouldRetryRequest(error, originalRequest._netRetryCount || 0)) {
      const delay = getNextRetryDelayMs(originalRequest._netRetryCount || 0)
      originalRequest._netRetryCount = (originalRequest._netRetryCount || 0) + 1
      await new Promise((resolve) => setTimeout(resolve, delay))
      return api(originalRequest)
    }

    // Handle 401 Unauthorized. 微信扫码流程的 pending/ticket 过期是页面业务
    // 状态（应回到扫码页重试），不能让全局拦截器当成登录态失效踢回登录页。
    //
    // 登录/注册接口自身的 401 = 邮箱或密码错误，是表单校验结果，不是登录态
    // 失效。之前没排除它，输错密码时登录页会同时弹出「登录状态已失效，请重
    // 新登录」和「邮箱或密码错误」两条互相矛盾的提示（2026-12-12 实测暴露）。
    const requestUrl = String(originalRequest?.url || '')
    const isAuthFormRequest = /\/auth\/(login|register)\b/.test(requestUrl)
    if (
      error.response?.status === 401
      && !originalRequest._retry
      && !originalRequest.skipAuthRedirect
      && !isAuthFormRequest
    ) {
      originalRequest._retry = true

      // 设备被挤下线：直接按 device-limit 登出，不再尝试 refresh
      //（refresh 也必然失败，且会多一次无意义请求）。
      if (error.response?.data?.detail?.code === 'device_limit') {
        authStore.logout('device-limit')
        router.push({ name: 'login', query: { redirect: router.currentRoute.value.fullPath, reason: 'device-limit' } })
        return Promise.reject(error)
      }

      // 改密码正在进行令牌轮换：此时带旧令牌回来的 401 属正常现象，不能
      // 走刷新（旧 refresh 已被服务端作废，刷新必失败会把自己踢下线）。
      // 等轮换完成，用新令牌重放原请求。改密码请求自身带 skipSessionRotationWait，
      // 否则它会等自己。
      if (!originalRequest.skipSessionRotationWait) {
        const rotation = pendingSessionRotation()
        if (rotation) {
          await rotation
          const rotatedToken = authStore.accessToken
          if (rotatedToken) {
            originalRequest.headers = originalRequest.headers || {}
            originalRequest.headers.Authorization = `Bearer ${rotatedToken}`
            return api(originalRequest)
          }
        }
      }

      if (authStore.refreshToken) {
        try {
          const newToken = await refreshAccessToken(authStore)
          originalRequest.headers.Authorization = `Bearer ${newToken}`
          return api(originalRequest)
        } catch (refreshError) {
          // 已由 WS 4002/其他并发 401 写入的精确原因优先，不能被并发请求
          // 改写成笼统的「登录过期」；没有既有原因时才按刷新失败的 detail
          // code 映射（session_expired / password_changed / admin_reset...）。
          const existingReason = normalizeLogoutReason(authStore.lastLogoutReason)
          const logoutReason = existingReason || reasonFromError(refreshError)
          authStore.logout(logoutReason)
          router.push({ name: 'login', query: { redirect: router.currentRoute.value.fullPath, reason: logoutReason } })
          return Promise.reject(error)
        }
      } else {
        const existingReason = normalizeLogoutReason(authStore.lastLogoutReason)
        const logoutReason = existingReason || reasonFromError(error)
        authStore.logout(logoutReason)
        router.push({ name: 'login', query: { redirect: router.currentRoute.value.fullPath, reason: logoutReason } })
      }
    }

    return Promise.reject({
      status: error.response?.status,
      message: readableApiError(error),
      errors: error.response?.data?.errors,
      // 429 退避用：大厅摘要/列表需要按 Retry-After 精确等待，不能立即重试
      retryAfter: readRetryAfterSeconds(error),
      original: error,
    })
  }
)

export default api

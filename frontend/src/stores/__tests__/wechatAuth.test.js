import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, disposePinia, setActivePinia } from 'pinia'

const apiGet = vi.fn()
const apiPost = vi.fn()

vi.mock('@/utils/api', () => ({
  default: {
    get: (...args) => apiGet(...args),
    post: (...args) => apiPost(...args),
    put: vi.fn(),
  },
  refreshAccessToken: vi.fn(),
}))

import { useAuthStore } from '@/stores/auth'

const storage = new Map()
globalThis.localStorage = {
  getItem: (key) => (storage.has(key) ? storage.get(key) : null),
  setItem: (key, value) => storage.set(key, String(value)),
  removeItem: (key) => storage.delete(key),
  clear: () => storage.clear(),
}

let pinia

function tokenResponse(overrides = {}) {
  return {
    data: {
      access_token: 'wechat-access',
      refresh_token: 'wechat-refresh',
      token_type: 'bearer',
      expires_in: 7200,
      user: { id: 7, email: 'wx@example.com', username: '微信用户', role: 'USER' },
      ...overrides,
    },
  }
}

beforeEach(() => {
  apiGet.mockReset()
  apiPost.mockReset()
  storage.clear()
  pinia = createPinia()
  setActivePinia(pinia)
})

afterEach(() => {
  disposePinia(pinia)
})

describe('auth store 微信扫码接口', () => {
  it('fetchWechatStatus 读取公开状态且不碰全局 loading', async () => {
    const store = useAuthStore()
    apiGet.mockResolvedValueOnce({ data: { enabled: true, configured: true } })

    const result = await store.fetchWechatStatus()

    expect(apiGet).toHaveBeenCalledWith('/auth/wechat/status', { withCredentials: true })
    expect(result).toEqual({ success: true, enabled: true, configured: true })
    expect(store.loading).toBe(false)
  })

  it('wechatAuthorize 提交 mode/redirect/device_id 并返回授权配置', async () => {
    const store = useAuthStore()
    apiPost.mockResolvedValueOnce({
      data: {
        authorize_url: 'https://open.weixin.qq.com/connect/qrconnect?appid=wx-public',
        state: 'state-1',
        expires_in: 300,
        appid: 'wx-public',
        redirect_uri: 'https://example.com/api/v1/auth/wechat/callback',
        scope: 'snsapi_login',
      },
    })

    const result = await store.wechatAuthorize({
      mode: 'login',
      redirect: '/orders',
      deviceId: 'device-from-page',
    })

    expect(apiPost).toHaveBeenCalledWith(
      '/auth/wechat/authorize',
      {
        mode: 'login',
        device_id: 'device-from-page',
        redirect: '/orders',
      },
      { withCredentials: true },
    )
    expect(result.success).toBe(true)
    expect(result.data.state).toBe('state-1')
    expect(store.loading).toBe(false)
  })

  it('wechatAuthorize 未显式传设备号时使用当前浏览器稳定 device_id', async () => {
    const store = useAuthStore()
    apiPost.mockResolvedValueOnce({ data: { authorize_url: '/wx' } })

    await store.wechatAuthorize({ mode: 'register', redirect: '/' })

    expect(apiPost.mock.calls[0][1]).toMatchObject({
      mode: 'register',
      redirect: '/',
      device_id: store.deviceId,
    })
  })

  it('wechatBindAuthorize 只提交当前密码和目标 redirect', async () => {
    const store = useAuthStore()
    apiPost.mockResolvedValueOnce({ data: { authorize_url: '/wx-bind' } })

    const result = await store.wechatBindAuthorize('CurrentPass1', '/profile')

    expect(apiPost).toHaveBeenCalledWith(
      '/auth/wechat/bind/authorize',
      {
        current_password: 'CurrentPass1',
        device_id: store.deviceId,
        redirect: '/profile',
      },
      { withCredentials: true },
    )
    expect(result.success).toBe(true)
    expect(store.loading).toBe(false)
  })

  it('fetchWechatPending 返回待注册微信身份与过期时间', async () => {
    const store = useAuthStore()
    apiGet.mockResolvedValueOnce({
      data: { nickname: '扫码用户', avatar_url: 'https://wx.qlogo.cn/avatar.png', expires_in: 600 },
    })

    const result = await store.fetchWechatPending()

    expect(apiGet).toHaveBeenCalledWith('/auth/wechat/pending', {
      withCredentials: true,
      skipAuthRedirect: true,
    })
    expect(result).toEqual({
      success: true,
      nickname: '扫码用户',
      avatar_url: 'https://wx.qlogo.cn/avatar.png',
      expires_in: 600,
    })
    expect(store.loading).toBe(false)
  })

  it('wechatRegister 携带 device_id 并保存令牌与用户', async () => {
    const store = useAuthStore()
    apiPost.mockResolvedValueOnce(tokenResponse())

    const result = await store.wechatRegister({
      email: 'wx@example.com',
      username: '微信用户',
      password: 'StrongPass1',
    })

    expect(apiPost).toHaveBeenCalledWith(
      '/auth/wechat/register',
      {
        email: 'wx@example.com',
        username: '微信用户',
        password: 'StrongPass1',
        device_id: store.deviceId,
      },
      { withCredentials: true, skipAuthRedirect: true },
    )
    expect(result).toEqual({ success: true })
    expect(store.accessToken).toBe('wechat-access')
    expect(store.user.username).toBe('微信用户')
    expect(localStorage.getItem('refresh_token')).toBe('wechat-refresh')
    expect(store.loading).toBe(false)
  })

  it('wechatExchange 用授权 cookie 换取令牌并写入会话', async () => {
    const store = useAuthStore()
    apiPost.mockResolvedValueOnce(tokenResponse({ user: { id: 9, username: '绑定用户', role: 'ADMIN' } }))

    const result = await store.wechatExchange()

    expect(apiPost).toHaveBeenCalledWith('/auth/wechat/exchange', undefined, {
      withCredentials: true,
      skipAuthRedirect: true,
    })
    expect(result).toEqual({ success: true })
    expect(store.accessToken).toBe('wechat-access')
    expect(store.user.role).toBe('ADMIN')
    expect(store.loading).toBe(false)
  })

  it('fetchWechatBinding 读取绑定状态并保留 enabled 标志', async () => {
    const store = useAuthStore()
    apiGet.mockResolvedValueOnce({
      data: {
        bound: true,
        nickname: '已绑定微信',
        avatar_url: 'https://wx.qlogo.cn/bound.png',
        bound_at: '2026-12-01T10:00:00',
        last_login_at: '2026-12-06T09:00:00',
        enabled: false,
      },
    })

    const result = await store.fetchWechatBinding()

    expect(apiGet).toHaveBeenCalledWith('/auth/wechat/binding')
    expect(result).toEqual({
      success: true,
      bound: true,
      nickname: '已绑定微信',
      avatar_url: 'https://wx.qlogo.cn/bound.png',
      bound_at: '2026-12-01T10:00:00',
      last_login_at: '2026-12-06T09:00:00',
      enabled: false,
    })
    expect(store.loading).toBe(false)
  })

  it('wechatUnbind 只提交当前密码并返回 message', async () => {
    const store = useAuthStore()
    apiPost.mockResolvedValueOnce({ data: { success: true, message: '已解除微信绑定' } })

    const result = await store.wechatUnbind('CurrentPass1')

    expect(apiPost).toHaveBeenCalledWith('/auth/wechat/unbind', { current_password: 'CurrentPass1' })
    expect(result).toEqual({ success: true, message: '已解除微信绑定' })
    expect(store.loading).toBe(false)
  })

  it('错误时返回结构化 code，供页面区分过期与邮箱占用', async () => {
    const store = useAuthStore()
    apiGet.mockRejectedValueOnce({
      status: 400,
      message: '微信授权已过期',
      original: { response: { data: { detail: { code: 'wechat_pending_expired' } } } },
    })

    const result = await store.fetchWechatPending()

    expect(result).toMatchObject({
      success: false,
      error: '微信授权已过期',
      status: 400,
      code: 'wechat_pending_expired',
    })
    expect(store.loading).toBe(false)
  })
})

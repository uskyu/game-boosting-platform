import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  isStrongPassword,
  isValidEmail,
  safeInternalRedirect,
  shouldRedirectWechatOnMobile,
  wechatErrorText,
} from '@/utils/wechat'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('微信注册表单校验规则', () => {
  it('要求至少 8 位且同时包含大写字母和数字', () => {
    expect(isStrongPassword('Abcdefg1')).toBe(true)
    expect(isStrongPassword('abcdefg1')).toBe(false)
    expect(isStrongPassword('ABCDEFG1')).toBe(true)
    expect(isStrongPassword('Abcdefgh')).toBe(false)
    expect(isStrongPassword('Ab1')).toBe(false)
    expect(isStrongPassword('')).toBe(false)
  })

  it('邮箱必须是常见 user@domain.tld 格式', () => {
    expect(isValidEmail('user@example.com')).toBe(true)
    expect(isValidEmail(' user@example.com ')).toBe(true)
    expect(isValidEmail('user@example')).toBe(false)
    expect(isValidEmail('user example.com')).toBe(false)
    expect(isValidEmail('')).toBe(false)
  })
})

describe('微信回调与移动端跳转', () => {
  it('只接受站内单斜杠 redirect', () => {
    expect(safeInternalRedirect('/orders')).toBe('/orders')
    expect(safeInternalRedirect('/profile?wechat=bound', '/')).toBe('/profile?wechat=bound')
    expect(safeInternalRedirect('//evil.example.com')).toBe('/')
    expect(safeInternalRedirect('https://evil.example.com')).toBe('/')
    expect(safeInternalRedirect('/\\evil')).toBe('/')
    expect(safeInternalRedirect('/%2f%2fevil.example.com')).toBe('/')
    expect(safeInternalRedirect('/%252f%252fevil.example.com')).toBe('/')
    expect(safeInternalRedirect(null, '/profile?wechat=bound')).toBe('/profile?wechat=bound')
  })

  it('小屏或移动 UA 使用整页跳转，桌面端保留弹窗', () => {
    vi.stubGlobal('window', { matchMedia: () => ({ matches: true }) })
    vi.stubGlobal('navigator', { userAgent: 'Mozilla/5.0 (Windows NT 10.0)' })
    expect(shouldRedirectWechatOnMobile()).toBe(true)

    vi.stubGlobal('window', { matchMedia: () => ({ matches: false, addEventListener: vi.fn() }) })
    vi.stubGlobal('navigator', { userAgent: 'Mozilla/5.0 (Windows NT 10.0) Chrome/120' })
    expect(shouldRedirectWechatOnMobile()).toBe(false)

    vi.stubGlobal('window', { innerWidth: 1280 })
    vi.stubGlobal('navigator', { userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)' })
    expect(shouldRedirectWechatOnMobile()).toBe(true)
  })

  it('把回调错误码翻译成可读中文，未知错误保留后端文案', () => {
    expect(wechatErrorText('wechat_already_bound')).toContain('该微信已绑定其他账号')
    expect(wechatErrorText('account_already_bound')).toContain('当前账号已绑定微信')
    expect(wechatErrorText('account_disabled')).toContain('账号已停用')
    expect(wechatErrorText('state_invalid')).toContain('授权已过期')
    expect(wechatErrorText('wechat_unavailable')).toContain('暂不可用')
    expect(wechatErrorText('disabled')).toContain('未开启')
    expect(wechatErrorText('unknown', '后端自定义错误')).toBe('后端自定义错误')
  })
})

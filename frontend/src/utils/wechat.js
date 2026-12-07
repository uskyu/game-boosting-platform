/**
 * 微信扫码相关的前端共享工具。
 * 这里只处理公开的页面跳转与文案；AppID/Secret 等配置全部由后端下发。
 */

const WECHAT_ERROR_TEXT = {
  wechat_already_bound: '该微信已绑定其他账号，请先解除原账号的微信绑定，或更换微信重试。',
  account_already_bound: '当前账号已绑定微信，请勿重复绑定。',
  account_disabled: '账号已停用，无法使用微信登录或绑定。',
  state_invalid: '微信授权已过期或状态无效，请重新发起扫码。',
  code_invalid: '微信授权已失效，请重新扫码。',
  wechat_unavailable: '微信登录暂不可用，请稍后重试或使用邮箱登录。',
  wechat_not_configured: '微信登录尚未配置，请联系管理员。',
  disabled: '微信登录功能未开启。',
  wechat_pending_expired: '微信授权已过期，请重新扫码。',
  wechat_ticket_expired: '微信登录凭证已失效，请重新扫码。',
  wechat_binding_conflict: '微信绑定冲突，请刷新后重试。',
}

export const WECHAT_PASSWORD_RULE_TEXT = '密码至少 8 位，须包含大写字母和数字。'
export const WECHAT_PASSWORD_MISMATCH_TEXT = '两次输入的密码不一致。'

export function isStrongPassword(value) {
  return String(value || '').length >= 8
    && /[A-Z]/.test(String(value || ''))
    && /\d/.test(String(value || ''))
}

export function isValidEmail(value) {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(String(value || '').trim())
}

export function wechatErrorText(code, fallback = '') {
  if (code && WECHAT_ERROR_TEXT[code]) return WECHAT_ERROR_TEXT[code]
  return fallback || '微信操作失败，请稍后重试。'
}

/**
 * 小屏或移动端直接整页跳转到微信授权页，避免在手机上塞一个 iframe 弹窗。
 * 微信内置浏览器同样按移动端处理，不承诺一键登录。
 */
export function shouldRedirectWechatOnMobile() {
  if (typeof window === 'undefined') return false
  try {
    if (typeof window.matchMedia === 'function' && window.matchMedia('(max-width: 640px)').matches) {
      return true
    }
  } catch {
    // 老内核可能没有 matchMedia；继续按 UA 判断
  }
  const ua = typeof navigator !== 'undefined' ? navigator.userAgent || '' : ''
  return /Android|iPhone|iPad|iPod|Mobile|Windows Phone|HarmonyOS/i.test(ua)
}

/**
 * 只接受站内单斜杠路径，防止回调 redirect 被拿来做开放跳转。
 */
export function safeInternalRedirect(value, fallback = '/') {
  if (typeof value !== 'string') return fallback
  const target = value.trim()
  if (!target.startsWith('/') || target.startsWith('//') || target.includes('\\')) return fallback
  const lowered = target.toLowerCase()
  if (lowered.includes('%2f') || lowered.includes('%5c')) return fallback
  try {
    const decoded = decodeURIComponent(target)
    if (
      !decoded.startsWith('/')
      || decoded.startsWith('//')
      || decoded.includes('\\')
      || decoded.includes('://')
      || /[\u0000-\u001f\u007f]/.test(decoded)
      || decoded.toLowerCase().includes('%2f')
      || decoded.toLowerCase().includes('%5c')
    ) {
      return fallback
    }
  } catch {
    return fallback
  }
  return target
}

import { readFileSync } from 'node:fs'

import { compileScript, parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

function read(relativePath) {
  return readFileSync(new URL(relativePath, import.meta.url), 'utf8')
}

function compileView(source, filename) {
  const { descriptor, errors } = parse(source, { filename })
  expect(errors).toEqual([])
  expect(() => compileScript(descriptor, { id: filename })).not.toThrow()
}

function slice(source, startMarker, endMarker) {
  const start = source.indexOf(startMarker)
  expect(start, `missing start marker: ${startMarker}`).toBeGreaterThan(-1)
  const end = source.indexOf(endMarker, start + startMarker.length)
  expect(end, `missing end marker: ${endMarker}`).toBeGreaterThan(start)
  return source.slice(start, end)
}

const adminSettingsSource = read('../../components/admin/AdminSiteSettings.vue')
const appSource = read('../../App.vue')
const siteStoreSource = read('../../stores/site.js')
const loginSource = read('../LoginView.vue')
const registerSource = read('../RegisterView.vue')
const wechatRegisterSource = read('../WechatRegisterView.vue')
const wechatCompleteSource = read('../WechatCompleteView.vue')
const profileSource = read('../ProfileView.vue')
const qrModalSource = read('../../components/WechatQrModal.vue')
const passwordModalSource = read('../../components/PasswordConfirmModal.vue')
const routerSource = read('../../router/index.js')

describe('微信扫码 UI 契约', () => {
  it('compiles every new or changed SFC', () => {
    compileView(adminSettingsSource, 'AdminSiteSettings.vue')
    compileView(loginSource, 'LoginView.vue')
    compileView(registerSource, 'RegisterView.vue')
    compileView(wechatRegisterSource, 'WechatRegisterView.vue')
    compileView(wechatCompleteSource, 'WechatCompleteView.vue')
    compileView(profileSource, 'ProfileView.vue')
    compileView(qrModalSource, 'WechatQrModal.vue')
    compileView(passwordModalSource, 'PasswordConfirmModal.vue')
  })

  it('adds wechat_auth_enabled to site defaults, admin sync and explicit save payload', () => {
    expect(siteStoreSource).toMatch(/wechat_auth_enabled:\s*false/)
    expect(adminSettingsSource).toMatch(/wechat_auth_enabled:\s*false/)
    expect(adminSettingsSource).toMatch(
      /form\.wechat_auth_enabled = store\.settings\.wechat_auth_enabled === true/,
    )

    const saveBlock = slice(adminSettingsSource, 'const r = await store.updateSettings({', 'function addReplacement')
    expect(saveBlock).toMatch(/wechat_auth_enabled: form\.wechat_auth_enabled,/)

    expect(adminSettingsSource).toMatch(/微信扫码登录/)
    expect(adminSettingsSource).toContain(
      '开启后登录页显示扫码登录/注册、个人中心可绑定；关闭后隐藏入口但保留已有绑定；需服务器配置 AppID/Secret；后台开关不录入 Secret。',
    )
    expect(adminSettingsSource).toMatch(
      /总开关只控制前台入口；已绑定的用户仍可查看绑定状态并解除绑定/,
    )
  })

  it('shows the login WeChat entry only from fetched status and uses QR on desktop/mobile redirect', () => {
    expect(loginSource).toMatch(/import WechatQrModal from '@\/components\/WechatQrModal\.vue'/)
    expect(loginSource).toMatch(/authStore\.fetchWechatStatus\(\)/)
    expect(loginSource).toMatch(/v-if="wechatEnabled"/)
    expect(loginSource).toMatch(/微信扫码登录/)
    expect(loginSource).toMatch(
      /const redirect = typeof route\.query\.redirect === 'string' && route\.query\.redirect[\s\S]{0,80}: '\/'/,
    )
    expect(loginSource).toMatch(/authStore\.wechatAuthorize\(\{ mode: 'login', redirect \}\)/)
    expect(loginSource).toMatch(/shouldRedirectWechatOnMobile\(\)/)
    expect(loginSource).toMatch(/window\.location\.href = result\.data\.authorize_url/)
    expect(loginSource).toMatch(/<WechatQrModal[\s\S]{0,180}title="微信扫码登录"/)
  })

  it('shows the register WeChat entry with mode=register and the shared QR/modal flow', () => {
    expect(registerSource).toMatch(/import WechatQrModal from '@\/components\/WechatQrModal\.vue'/)
    expect(registerSource).toMatch(/authStore\.fetchWechatStatus\(\)/)
    expect(registerSource).toMatch(/v-if="wechatEnabled"/)
    expect(registerSource).toMatch(/微信扫码注册/)
    expect(registerSource).toMatch(
      /authStore\.wechatAuthorize\(\{[\s\S]{0,80}mode: 'register',[\s\S]{0,80}redirect: safeInternalRedirect\(route\.query\.redirect, '\/'\)/,
    )
    expect(registerSource).toMatch(/shouldRedirectWechatOnMobile\(\)/)
    expect(registerSource).toMatch(/window\.location\.href = result\.data\.authorize_url/)
    expect(registerSource).toMatch(/<WechatQrModal[\s\S]{0,180}title="微信扫码注册"/)
  })

  it('registers both public callback pages without guest meta', () => {
    const registerRoute = slice(routerSource, "path: '/wechat/register'", "path: '/wechat/complete'")
    const completeRoute = slice(routerSource, "path: '/wechat/complete'", "path: '/orders'")
    expect(registerRoute).toMatch(/name: 'wechat-register'/)
    expect(completeRoute).toMatch(/name: 'wechat-complete'/)
    expect(registerRoute).not.toMatch(/guest:\s*true/)
    expect(completeRoute).not.toMatch(/guest:\s*true/)
    expect(registerRoute).toMatch(/meta: \{ title: '微信注册', skipAuthBootstrap: true \}/)
    expect(completeRoute).toMatch(/meta: \{ title: '微信授权', skipAuthBootstrap: true \}/)
    // 已登录用户带 wechat_error 返回登录页时必须放行，否则绑定失败原因被 guest 守卫吞掉。
    expect(routerSource).toMatch(/to\.meta\.guest && authStore\.isAuthenticated && !to\.query\.wechat_error/)
    // App 冷启动兜底也不能在换票前用旧令牌拉 /auth/me。
    expect(appSource).toMatch(/!route\.meta\.skipAuthBootstrap/)
  })

  it('requires the WeChat register page to fetch pending identity, validate fields, and defer account creation', () => {
    expect(wechatRegisterSource).toMatch(/authStore\.fetchWechatPending\(\)/)
    expect(wechatRegisterSource).toMatch(/result\.code === 'wechat_pending_expired'/)
    expect(wechatRegisterSource).toMatch(/username\.value = \(result\.nickname \|\| ''\)\.slice\(0, 50\)/)
    expect(wechatRegisterSource).toMatch(/WECHAT_PASSWORD_RULE_TEXT/)
    expect(wechatRegisterSource).toMatch(/WECHAT_PASSWORD_MISMATCH_TEXT/)
    expect(wechatRegisterSource).toMatch(/isValidEmail/)
    expect(wechatRegisterSource).toMatch(/usernameValid/)
    expect(wechatRegisterSource).toMatch(/wechatErrorText\(result\.code, result\.error\)/)
    expect(wechatRegisterSource).toMatch(/id="wechat-register-email"/)
    expect(wechatRegisterSource).toMatch(/id="wechat-register-username"/)
    expect(wechatRegisterSource).toMatch(/id="wechat-register-password"/)
    expect(wechatRegisterSource).toMatch(/id="wechat-register-confirm-password"/)
    expect(wechatRegisterSource).not.toMatch(/captcha/i)

    const submitBlock = slice(
      wechatRegisterSource,
      'const result = await authStore.wechatRegister({',
      'if (result.success)',
    )
    expect(submitBlock).toMatch(/email: email\.value\.trim\(\)/)
    expect(submitBlock).toMatch(/username: username\.value\.trim\(\)/)
    expect(submitBlock).toMatch(/password: password\.value/)
    expect(wechatRegisterSource).toMatch(
      /router\.push\(safeInternalRedirect\(route\.query\.redirect, '\/'\)\)/,
    )
    expect(wechatRegisterSource).toMatch(/已有账号？去登录后绑定微信/)
    expect(wechatRegisterSource).toMatch(/重新扫码注册/)
  })

  it('completes the callback via exchange and routes only to safe internal targets', () => {
    expect(wechatCompleteSource).toMatch(/authStore\.wechatExchange\(\)/)
    expect(wechatCompleteSource).toMatch(/safeInternalRedirect\(route\.query\.redirect/)
    expect(wechatCompleteSource).toMatch(/route\.query\.mode === 'bind'/)
    expect(wechatCompleteSource).toMatch(/\/profile\?wechat=bound/)
    expect(wechatCompleteSource).toMatch(/router\.replace\(successTarget\(\)\)/)
    expect(wechatCompleteSource).toMatch(/返回登录/)
    expect(wechatCompleteSource).toMatch(/返回首页/)
    expect(wechatCompleteSource).toMatch(/@click="complete"/)
    expect(wechatCompleteSource).toMatch(/返回个人中心/)
  })

  it('收纳式个人中心保留资料/账号安全/微信/标签服务入口与对应面板', () => {
    const profileItem = profileSource.indexOf("key: 'profile'")
    const passwordItem = profileSource.indexOf("key: 'password'")
    const wechatItem = profileSource.indexOf("key: 'wechat'")
    const tagItem = profileSource.indexOf("key: 'tag'")
    expect(profileItem).toBeGreaterThan(-1)
    expect(passwordItem).toBeGreaterThan(profileItem)
    expect(wechatItem).toBeGreaterThan(passwordItem)
    expect(tagItem).toBeGreaterThan(wechatItem)

    for (const panel of ['profile', 'password', 'wechat', 'tag']) {
      expect(profileSource).toContain(`activeService === '${panel}'`)
    }
    // 微信回调成功/失败时自动打开绑定面板，确保提示可见。
    expect(profileSource).toMatch(/activeService\.value = 'wechat'/)

    expect(profileSource).toMatch(/authStore\.fetchWechatBinding\(\)/)
    expect(profileSource).toMatch(/微信登录已关闭，可解除绑定/)
    expect(profileSource).not.toMatch(/user\.role === 'ADMIN'[\s\S]{0,80}showWechatCard/)
  })

  it('gates profile bind and unbind behind PasswordConfirmModal before calling APIs', () => {
    expect(profileSource).toMatch(/title="绑定微信"[\s\S]{0,120}description="为保护账号安全，请先输入当前密码"/)
    expect(profileSource).toMatch(/title="解除微信绑定"[\s\S]{0,120}description="解除后该微信将无法登录当前账号"/)
    expect(profileSource).toMatch(/authStore\.wechatBindAuthorize\(password, '\/profile'\)/)
    expect(profileSource).toMatch(/authStore\.wechatUnbind\(password\)/)
    expect(profileSource).toMatch(/bindPasswordVisible\.value = true/)
    expect(profileSource).toMatch(/unbindPasswordVisible\.value = true/)
    expect(profileSource).toMatch(/bindQrConfig/)
    expect(profileSource).not.toMatch(/unbindQr/)

    expect(profileSource).toMatch(/route\.query\.wechat === 'bound'/)
    expect(profileSource).toMatch(/route\.query\.wechat_error/)
    expect(profileSource).toMatch(/router\.replace\(\{ path: route\.path, query \}\)/)
  })

  it('loads the official WxLogin script once and falls back to authorize_url', () => {
    expect(qrModalSource).toContain('https://res.wx.qq.com/connect/zh_CN/htmledition/js/wxLogin.js')
    const loadBlock = slice(qrModalSource, 'function loadWxLoginScript()', 'function clearContainer()')
    expect(loadBlock).toMatch(/if \(scriptPromise\) return scriptPromise/)
    expect(loadBlock).toMatch(/script\.src = WX_LOGIN_SCRIPT_URL/)

    expect(qrModalSource).toMatch(/new window\.WxLogin\(wxOptions\)/)
    for (const field of [
      'self_redirect: false',
      'id: containerId.value',
      'appid: props.config.appid',
      'scope:',
      'redirect_uri: encodeURIComponent(props.config.redirect_uri)',
      'state: props.config.state',
      "style: 'black'",
      'stylelite: 1',
    ]) {
      expect(qrModalSource).toContain(field)
    }
    expect(qrModalSource).toMatch(/打开微信扫码页/)
    expect(qrModalSource).toMatch(/clearContainer\(\)/)
    expect(qrModalSource).toMatch(/onQRcodeReady/)
    expect(qrModalSource).toMatch(/onCleanup/)
    expect(qrModalSource).not.toMatch(/AppSecret|app_secret|appsecret/i)
  })

  it('clears the password modal input, never logs it, and emits confirm/close', () => {
    expect(passwordModalSource).toMatch(/autocomplete="current-password"/)
    expect(passwordModalSource).toMatch(/if \(!password\.value\)/)
    expect(passwordModalSource).toMatch(/emit\('confirm', password\.value\)/)
    expect(passwordModalSource).toMatch(/emit\('close'\)/)
    expect(passwordModalSource).toMatch(/function reset\(\)[\s\S]{0,120}password\.value = ''/)
    expect(passwordModalSource).not.toMatch(/console\./)
  })
})

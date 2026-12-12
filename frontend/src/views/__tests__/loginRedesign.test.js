import { readFileSync } from 'node:fs'

import { compileScript, parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

// 登录页聚焦式重构的源码契约：单卡片布局、表单可提交、微信入口与失效提示不丢失。
// 这是纯源码级测试（node 环境没有 DOM），真实渲染行为由本地浏览器实测覆盖。
function read(relativePath) {
  return readFileSync(new URL(relativePath, import.meta.url), 'utf8')
}

const source = read('../LoginView.vue')
const { descriptor, errors } = parse(source, { filename: 'LoginView.vue' })

function slice(text, startMarker, endMarker) {
  const start = text.indexOf(startMarker)
  expect(start, `missing start marker: ${startMarker}`).toBeGreaterThan(-1)
  const end = text.indexOf(endMarker, start + startMarker.length)
  expect(end, `missing end marker: ${endMarker}`).toBeGreaterThan(start)
  return text.slice(start, end)
}

const template = descriptor.template?.content || ''
const styles = descriptor.styles.map((style) => style.content).join('\n')

describe('登录页聚焦式重构', () => {
  it('compiles without SFC errors and stays a single-root element', () => {
    expect(errors).toEqual([])
    expect(() => compileScript(descriptor, { id: 'LoginView' })).not.toThrow()
    const rootNodes = descriptor.template.ast.children.filter((node) => node.type === 1 || node.type === 3)
    expect(rootNodes).toHaveLength(1)
    expect(rootNodes[0].type).toBe(1)
  })

  it('drops the marketing column shell in favour of one centered focus card', () => {
    expect(source).not.toMatch(/AuthShell/)
    expect(source).not.toMatch(/AnimatedCharacters/)
    // 无左侧营销文案与三条例项
    expect(source).not.toMatch(/让每一次游戏服务/)
    expect(source).not.toMatch(/auth-story/)
    expect(template).toMatch(/class="login-stage bg-page"/)
    expect(template).toMatch(/surface-card/)
    // 卡片宽度用 token/工具类表达，移动端不写死像素宽度
    expect(styles).toMatch(/\.login-card \{[\s\S]*max-width: 420px/)
  })

  it('keeps exactly the two required inputs with stable ids and v-model bindings', () => {
    const inputTags = template.match(/<input\b/g) || []
    expect(inputTags).toHaveLength(2)
    expect(template).toMatch(/id="email"[\s\S]{0,120}v-model="email"/)
    expect(template).toMatch(/id="password"[\s\S]{0,140}:type="showPassword \? 'text' : 'password'"/)
    expect(template).toMatch(/id="password"[\s\S]{0,260}v-model="password"/)
    expect(template).not.toMatch(/id="confirm-password"|id="username"/)
  })

  it('submits through a native form so Enter still works', () => {
    expect(template).toMatch(/<form[^>]*@submit\.prevent="handleLogin"/)
    expect(template).toMatch(/type="submit"/)
    expect(template).toMatch(/:disabled="isLoading \|\| !isFormValid"/)
    expect(source).toMatch(
      /const isFormValid = computed\(\(\) => email\.value\.trim\(\) !== '' && password\.value\.trim\(\) !== ''\)/,
    )
    expect(template).toMatch(/\{\{ isLoading \? copy\.entering : copy\.enterPlatform \}\}/)
  })

  it('keeps the session-invalidated / device-limit banner path intact', () => {
    expect(source).toMatch(/import \{ loginNoticeForReason, normalizeLogoutReason \} from '@\/utils\/authReason'/)
    expect(source).toMatch(/normalizeLogoutReason\(route\.query\.reason\)/)
    expect(source).toMatch(/return loginNoticeForReason\(queryReason\)/)
    expect(source).toMatch(/return loginNoticeForReason\(authStore\.lastLogoutReason\)/)
    expect(source).toMatch(/v-if="sessionNotice"/)
    expect(source).toMatch(/v-if="wechatQueryNotice"/)
    expect(source).toMatch(/v-if="errorMessage"/)
    // 提示块必须位于卡片内部、表单之前
    const cardBody = slice(template, 'class="login-card', '<form')
    expect(cardBody).toMatch(/login-alerts/)
    expect(cardBody).toMatch(/message-info/)
    expect(cardBody).toMatch(/message-error/)
  })

  it('preserves the show/hide password toggle', () => {
    expect(source).toMatch(/function togglePassword\(\) \{\n  showPassword\.value = !showPassword\.value\n\}/)
    expect(template).toMatch(/@click="togglePassword"/)
    expect(template).toMatch(/\{\{ showPassword \? copy\.hide : copy\.show \}\}/)
    expect(template).toMatch(/:aria-pressed="showPassword"/)
  })

  it('keeps the WeChat scan entry and its modal wiring unchanged', () => {
    expect(source).toMatch(/import WechatQrModal from '@\/components\/WechatQrModal\.vue'/)
    expect(source).toMatch(/authStore\.fetchWechatStatus\(\)/)
    expect(source).toMatch(/v-if="wechatEnabled"/)
    expect(template).toMatch(/微信扫码登录/)
    expect(source).toMatch(/authStore\.wechatAuthorize\(\{ mode: 'login', redirect \}\)/)
    expect(source).toMatch(/shouldRedirectWechatOnMobile\(\)/)
    expect(source).toMatch(/<WechatQrModal[\s\S]{0,180}title="微信扫码登录"/)
    expect(template).toMatch(/@close="showWechatQr = false"/)
  })

  it('keeps register and home links, carrying the redirect query', () => {
    expect(template).toMatch(/:to="\{ name: 'register', query: route\.query\.redirect \? \{ redirect: route\.query\.redirect \} : \{\} \}"/)
    expect(template).toMatch(/<router-link to="\/" class="login-foot__link">/)
    expect(template).toMatch(/\{\{ copy\.createAccount \}\}/)
    expect(template).toMatch(/\{\{ copy\.backHome \}\}/)
  })

  it('brand lockup comes from the site store with a token-styled fallback mark', () => {
    expect(source).toMatch(/import \{ useSiteStore \} from '@\/stores\/site'/)
    expect(source).toMatch(/const siteName = computed\(\(\) => siteStore\.settings\.site_name \|\| '游戏服务平台'\)/)
    expect(source).toMatch(/const siteLogo = computed\(\(\) => siteStore\.settings\.site_logo_url \|\| ''\)/)
    expect(template).toMatch(/v-if="siteLogo"[\s\S]{0,160}class="brand-mark/)
    expect(template).toMatch(/v-else class="brand-mark login-brand__mark" aria-hidden="true">◆<\/span>/)
  })

  it('stays inside the design tokens: no hardcoded colours, no dark: variants', () => {
    expect(source).not.toMatch(/#[0-9a-fA-F]{3,8}\b/)
    expect(source).not.toMatch(/\bdark:/)
    expect(styles).toMatch(/var\(--primary-soft\)/)
    expect(styles).toMatch(/var\(--text-1\)/)
    expect(styles).toMatch(/var\(--line-1\)/)
    // 渐变只允许一处极轻品牌径向光
    expect((styles.match(/gradient\(/g) || []).length).toBe(1)
  })

  it('keeps 44px touch targets on mobile without horizontal overflow tricks', () => {
    const mobileStart = styles.indexOf('@media (max-width: 767px)')
    expect(mobileStart, 'missing mobile media query').toBeGreaterThan(-1)
    const mobileBlock = styles.slice(mobileStart)
    expect(mobileBlock).toMatch(/\.login-reveal \{\n    min-height: 44px;/)
    expect(styles).toMatch(/\.login-foot__link \{[\s\S]*?min-height: 44px;/)
    expect(mobileBlock).toMatch(/padding: 1\.5rem 1rem;/)
    // 不允许超宽固定宽度导致 375px 横向滚动
    expect(styles).not.toMatch(/width: 100vw/)
    expect(styles).not.toMatch(/min-width: 4\d\dpx/)
  })
})

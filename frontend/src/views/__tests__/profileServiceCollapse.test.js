import { readFileSync } from 'node:fs'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

const profileSource = readFileSync(new URL('../ProfileView.vue', import.meta.url), 'utf8')
const gridSource = readFileSync(
  new URL('../../components/profile/ProfileServiceGrid.vue', import.meta.url),
  'utf8',
)

function compileSfc(source, filename) {
  const { descriptor, errors } = parse(source, { filename })
  expect(errors, `${filename} parse errors`).toEqual([])
  const script = compileScript(descriptor, { id: filename })
  const template = compileTemplate({
    source: descriptor.template.content,
    filename,
    id: filename,
    compilerOptions: { bindingMetadata: script.bindings },
  })
  expect(template.errors, `${filename} template errors`).toEqual([])
}

describe('个人中心收纳式服务契约', () => {
  it('页面与服务入口组件都能编译', () => {
    compileSfc(profileSource, 'ProfileView.vue')
    compileSfc(gridSource, 'ProfileServiceGrid.vue')
  })

  it('默认全部收起，只有点击后才渲染对应表单面板', () => {
    expect(profileSource).toContain('const activeService = ref(null)')
    expect(profileSource).toContain('v-if="activeService"')
    for (const panel of ['profile', 'password', 'wechat', 'tag']) {
      expect(profileSource).toContain(`activeService === '${panel}'`)
    }
    expect(profileSource).toContain(':active-key="activeService || \'\'"')
  })

  it('入口覆盖资料、账号安全、微信、标签、发单数据、黑名单、设置、管理后台', () => {
    const entries = [
      ["key: 'profile'", '资料'],
      ["key: 'password'", '账号安全'],
      ["key: 'wechat'", '微信绑定'],
      ["key: 'tag'", '打手标签'],
      ["key: 'analytics'", '我的发单数据'],
      ["key: 'blacklist'", '黑名单'],
      ["key: 'settings'", '设置'],
      ["key: 'admin'", '管理后台'],
    ]
    for (const [key, title] of entries) {
      expect(profileSource).toContain(key)
      expect(profileSource).toContain(`title: '${title}'`)
    }
    // 打手标签/发单数据仅非管理员；管理后台仅管理员；黑名单按发单权限。
    expect(profileSource).toContain("if (user.value && user.value.role !== 'ADMIN')")
    expect(profileSource).toContain('if (authStore.canPublish)')
    expect(profileSource).toContain("if (user.value?.role === 'ADMIN')")
  })

  it('表单入口点击展开，导航入口直接跳转，且同一时间只开一个面板', () => {
    expect(profileSource).toMatch(/if \(item\.kind === 'link'\)[\s\S]{0,80}router\.push\(item\.to\)/)
    expect(profileSource).toMatch(/if \(activeService\.value === item\.key\)[\s\S]{0,40}activeService\.value = null/)
    expect(profileSource).toContain('activeService.value = item.key')
    expect(profileSource).toContain('function closeServicePanel()')
    expect(profileSource).toContain('@click="closeServicePanel"')

    for (const panel of ['profile', 'password', 'wechat', 'tag']) {
      expect(profileSource).toContain(`kind: 'panel'`)
    }
    for (const link of ['analytics', 'blacklist', 'settings', 'admin']) {
      expect(profileSource).toContain(`key: '${link}'`)
    }
    expect(profileSource).toContain("kind: 'link'")
  })

  it('入口上直接显示资料/微信/标签状态摘要', () => {
    expect(profileSource).toContain('const maskedPhone = computed(')
    expect(profileSource).toContain('${phone.slice(0, 3)}****${phone.slice(7)}')
    expect(profileSource).toContain('const profileServiceSummary = computed(')
    expect(profileSource).toContain('const wechatServiceSummary = computed(')
    expect(profileSource).toContain('已绑定 ${wechatBinding.value.nickname')
    expect(profileSource).toContain("return '未绑定'")
    expect(profileSource).toContain("return '功能未开启'")
    expect(profileSource).toContain('const boosterTagServiceSummary = computed(')
    expect(profileSource).toContain("return '未绑定（可选）'")
  })

  it('服务入口可访问性：aria-expanded / aria-controls / 收起按钮', () => {
    expect(gridSource).toContain(':aria-expanded="activeKey === item.key"')
    expect(gridSource).toContain('aria-controls="profile-service-panel"')
    expect(profileSource).toContain('id="profile-service-panel"')
    expect(profileSource).toContain('role="region"')
    expect(profileSource).toContain('@click="closeServicePanel"')
  })

  it('Esc 只收起服务面板，不干扰密码/扫码弹窗', () => {
    expect(profileSource).toContain('function handleServiceKeydown(event)')
    expect(profileSource).toContain("if (event.key !== 'Escape' || !activeService.value) return")
    expect(profileSource).toContain('if (bindPasswordVisible.value || unbindPasswordVisible.value || bindQrVisible.value) return')
    expect(profileSource).toContain("document.addEventListener('keydown', handleServiceKeydown)")
    expect(profileSource).toContain("document.removeEventListener('keydown', handleServiceKeydown)")
  })
})

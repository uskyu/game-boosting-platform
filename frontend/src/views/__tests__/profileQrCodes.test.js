import { readFileSync } from 'node:fs'

import { parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

const profileSource = readFileSync(new URL('../ProfileView.vue', import.meta.url), 'utf8')
const gridSource = readFileSync(
  new URL('../../components/profile/ProfileServiceGrid.vue', import.meta.url),
  'utf8',
)
const siteStoreSource = readFileSync(new URL('../../stores/site.js', import.meta.url), 'utf8')
const adminSettingsSource = readFileSync(
  new URL('../../components/admin/AdminSiteSettings.vue', import.meta.url),
  'utf8',
)

describe('个人中心客服 / 社群二维码契约', () => {
  it('我的服务新增「客服」「社群」两张卡片，走 panel 展开', () => {
    expect(profileSource).toContain("key: 'service'")
    expect(profileSource).toContain("title: '客服'")
    expect(profileSource).toContain("summary: '扫码添加微信客服'")
    expect(profileSource).toContain("icon: 'service'")
    expect(profileSource).toContain("key: 'community'")
    expect(profileSource).toContain("title: '社群'")
    expect(profileSource).toContain("summary: '扫码加入官方社群'")
    expect(profileSource).toContain("icon: 'community'")
    // 面板标题也要能跟随展开项显示
    expect(profileSource).toContain("service: '客服'")
    expect(profileSource).toContain("community: '社群'")
  })

  it('两张卡片都有对应的展开面板与「二维码未配置」兜底', () => {
    expect(profileSource).toContain("activeService === 'service'")
    expect(profileSource).toContain("activeService === 'community'")
    expect(profileSource).toContain('siteStore.settings.customer_service_qr_url')
    expect(profileSource).toContain('siteStore.settings.community_qr_url')
    expect(profileSource).toContain('使用微信扫码添加客服')
    expect(profileSource).toContain('使用微信扫码加入官方社群')
    // 未配置时两处都要提示（客服 + 社群各一处）
    expect(profileSource.match(/二维码未配置/g)).toHaveLength(2)
    expect(profileSource).toContain('alt="客服二维码"')
    expect(profileSource).toContain('alt="社群二维码"')
  })

  it('ProfileView 已接入站点设置 store，且模板仍是单根节点', () => {
    expect(profileSource).toContain("import { useSiteStore } from '@/stores/site'")
    expect(profileSource).toContain('const siteStore = useSiteStore()')
    const { descriptor, errors } = parse(profileSource, { filename: 'ProfileView.vue' })
    expect(errors).toEqual([])
    const rootElements = descriptor.template.ast.children.filter((node) => node.type === 1)
    expect(rootElements).toHaveLength(1)
  })

  it('服务宫格提供 service / community 两个内联图标', () => {
    expect(gridSource).toContain('service: [')
    expect(gridSource).toContain('community: [')
  })

  it('站点设置 store 暴露两个二维码字段与上传/删除方法', () => {
    expect(siteStoreSource).toContain('customer_service_qr_url: null')
    expect(siteStoreSource).toContain('community_qr_url: null')
    expect(siteStoreSource).toContain('async function uploadQr(kind, file)')
    expect(siteStoreSource).toContain('async function removeQr(kind)')
    expect(siteStoreSource).toContain("'/admin/site/customer-service-qr'")
    expect(siteStoreSource).toContain("'/admin/site/community-qr'")
    expect(siteStoreSource).toContain('uploadQr, removeQr }')
  })

  it('后台站点管理提供两个二维码上传块，命中新端点', () => {
    expect(adminSettingsSource).toContain('客服二维码')
    expect(adminSettingsSource).toContain('社群二维码')
    expect(adminSettingsSource).toContain('id="site-customer-qr"')
    expect(adminSettingsSource).toContain('id="site-community-qr"')
    expect(adminSettingsSource).toContain("store.uploadQr(kind")
    expect(adminSettingsSource).toContain("store.removeQr(kind")
    expect(adminSettingsSource).toContain('store.settings.customer_service_qr_url')
    expect(adminSettingsSource).toContain('store.settings.community_qr_url')
    expect(adminSettingsSource).toContain('推荐正方形图片，≤10MB，支持 PNG/JPEG/WebP')
  })
})

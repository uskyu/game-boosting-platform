import { readFileSync } from 'node:fs'

import { parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

const profileSource = readFileSync(new URL('../ProfileView.vue', import.meta.url), 'utf8')

describe('个人中心布局契约', () => {
  it('模板只有一个元素根节点，兼容 App.vue 的 out-in 页面过渡', () => {
    const { descriptor, errors } = parse(profileSource, { filename: 'ProfileView.vue' })
    expect(errors).toEqual([])

    const rootElements = descriptor.template.ast.children.filter((node) => node.type === 1)
    expect(rootElements).toHaveLength(1)
    expect(rootElements[0].tag).toBe('div')

    // 两个弹窗组件在根节点内；组件自身仍使用 Teleport，不增加模板根节点。
    const rootChildren = rootElements[0].children.filter((node) => node.type === 1)
    const modalTags = rootChildren
      .filter((node) => ['PasswordConfirmModal', 'WechatQrModal'].includes(node.tag))
      .map((node) => node.tag)
    expect(modalTags).toEqual(['PasswordConfirmModal', 'WechatQrModal', 'PasswordConfirmModal'])
  })

  it('默认只展示账户概览和收纳式服务入口，不再把所有表单铺开', () => {
    expect(profileSource).toContain("import ProfileServiceGrid from '@/components/profile/ProfileServiceGrid.vue'")
    expect(profileSource).toContain('const activeService = ref(null)')
    expect(profileSource).toContain('我的服务')
    expect(profileSource).toContain('<ProfileServiceGrid')
    expect(profileSource).toContain(":active-key=\"activeService || ''\"")
    expect(profileSource).toContain('v-if="activeService"')
    expect(profileSource).toContain('hero-panel p-4 sm:p-5')
    expect(profileSource).toContain('surface-card p-4 sm:p-5')
    expect(profileSource).not.toContain('surface-card p-6 sm:p-8')
    expect(profileSource).not.toMatch(/lg:grid-cols-\[minmax\(0,1\.15fr\)_minmax\(0,0\.85fr\)\]/)
  })
})

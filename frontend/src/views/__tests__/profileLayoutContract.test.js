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

  it('顶部身份区与卡片保持紧凑，lg 起使用铺满宽度的双栏', () => {
    expect(profileSource).toContain('hero-panel p-4 sm:p-5')
    expect(profileSource).toContain('surface-card p-4 sm:p-5')
    expect(profileSource).not.toContain('surface-card p-6 sm:p-8')
    expect(profileSource).not.toMatch(/<h2 class="text-2xl/)
    expect(profileSource).toMatch(/lg:grid-cols-\[minmax\(0,1\.15fr\)_minmax\(0,0\.85fr\)\]/)
  })
})

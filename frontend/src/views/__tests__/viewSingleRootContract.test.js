import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

import { compileTemplate, parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

// App.vue 用 <transition mode="out-in"> 包住 router-view。Vue 只会给单个元素根节点
// 挂 leave hook；一旦模板顶层出现多个元素、Teleport 组件或裸注释，组件会编译成
// Fragment，离开该页时 afterLeave 永远不触发，下一个页面会一直空白直到刷新。
// 这里对全部路由页面做编译级防回归，而不是只检查某一个页面。
const viewsDir = join(dirname(fileURLToPath(import.meta.url)), '..')
const viewFiles = readdirSync(viewsDir).filter((name) => name.endsWith('.vue'))

describe('路由页面单根节点契约', () => {
  it.each(viewFiles)('%s 模板编译后不是 Fragment 根节点', (name) => {
    const source = readFileSync(join(viewsDir, name), 'utf8')
    const { descriptor, errors } = parse(source, { filename: name })
    expect(errors).toEqual([])
    expect(descriptor.template).not.toBeNull()

    // 顶层只允许一个元素；顶层裸注释同样会生成根 vnode，必须一起检查。
    const rootNodes = descriptor.template.ast.children.filter(
      (node) => node.type === 1 || node.type === 3,
    )
    expect(rootNodes, `${name} 模板顶层必须只有一个根元素，且不能有裸注释`).toHaveLength(1)
    expect(rootNodes[0].type, `${name} 顶层根节点必须是元素`).toBe(1)

    const result = compileTemplate({
      source: descriptor.template.content,
      filename: name,
      id: name,
    })
    expect(result.errors).toEqual([])
    expect(
      result.code,
      `${name} 不能编译成 Fragment 根节点`,
    ).not.toMatch(/return \(_openBlock\(\), _createElementBlock\(_Fragment/)
  })
})

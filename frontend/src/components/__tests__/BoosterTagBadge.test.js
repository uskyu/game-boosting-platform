import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import { createRenderer, reactive, ssrContextKey } from 'vue'
import { describe, expect, it } from 'vitest'

import BoosterTagBadgeSfc from '../BoosterTagBadge.vue'

// 仓库当前没有 @vue/test-utils：沿用 SignedImage.test.js 的做法，
// 把 SFC 模板编译成 render 函数，再用 Vue 的 createRenderer 挂到自建 host 上。
const sfcSource = readFileSync(new URL('../BoosterTagBadge.vue', import.meta.url), 'utf8')
const descriptor = parse(sfcSource, { filename: 'BoosterTagBadge.vue' }).descriptor
const setupBindings = compileScript(descriptor, { id: 'booster-tag-badge-test' }).bindings
const compiled = compileTemplate({
  source: descriptor.template.content,
  filename: 'BoosterTagBadge.vue',
  id: 'booster-tag-badge-test',
  compilerOptions: { bindingMetadata: setupBindings },
})
const vueRequire = createRequire(import.meta.url)('vue')
const renderFactoryCode = compiled.code
  .replace(/^import \{ ([^}]+) \} from "vue"\n/m, (_match, imports) => {
    const mappings = imports.split(', ').map((part) => {
      const [name, alias] = part.split(' as ')
      return alias ? `${name}: ${alias}` : name
    })
    return `const { ${mappings.join(', ')} } = Vue\n`
  })
  .replace('export function render', 'function render')
const render = new Function('Vue', `${renderFactoryCode}; return render`)(vueRequire)

const BoosterTagBadge = { ...BoosterTagBadgeSfc, render }

function createHostNode(type, text = '') {
  return {
    type,
    text,
    props: {},
    children: [],
    parent: null,
    addEventListener(name, handler) { this.props[`native:${name}`] = handler },
    removeEventListener(name) { delete this.props[`native:${name}`] },
  }
}

function createTestRenderer() {
  const body = createHostNode('body')
  const host = {
    createElement: (type) => createHostNode(type),
    createText: (text) => createHostNode('#text', text),
    createComment: (text) => createHostNode('#comment', text),
    insert(node, parent, anchor = null) {
      if (node.parent) {
        const oldIndex = node.parent.children.indexOf(node)
        if (oldIndex >= 0) node.parent.children.splice(oldIndex, 1)
      }
      const index = anchor ? parent.children.indexOf(anchor) : -1
      if (index < 0) parent.children.push(node)
      else parent.children.splice(index, 0, node)
      node.parent = parent
    },
    remove(node) {
      if (!node?.parent) return
      const index = node.parent.children.indexOf(node)
      if (index >= 0) node.parent.children.splice(index, 1)
      node.parent = null
    },
    setText(node, text) { node.text = text },
    setElementText(node, text) {
      node.children = []
      node.text = text
    },
    parentNode: (node) => node.parent,
    nextSibling(node) {
      if (!node.parent) return null
      return node.parent.children[node.parent.children.indexOf(node) + 1] || null
    },
    patchProp(node, key, _previous, value) { node.props[key] = value },
    querySelector(selector) { return selector === 'body' ? body : null },
  }
  return { renderer: createRenderer(host), body }
}

function descendants(node) {
  return [node, ...node.children.flatMap(descendants)]
}

function mountBadge(tag) {
  const { renderer } = createTestRenderer()
  const root = createHostNode('root')
  const app = renderer.createApp(BoosterTagBadge, reactive({ tag })).provide(ssrContextKey, {})
  app.mount(root)
  return { root, unmount: () => app.unmount() }
}

function findBadge(root) {
  return descendants(root).find(
    (node) => node.type === 'span' && node.props?.style,
  )
}

describe('BoosterTagBadge 组件', () => {
  it('渲染标签名，并用 tag.color 生成文字/边框/低透明度背景', () => {
    const { root, unmount } = mountBadge({
      id: 3,
      name: '微信9群',
      color: '#12B76A',
      group_name: '微信社群',
    })

    const badge = findBadge(root)
    expect(badge).toBeTruthy()
    expect(badge.props.style.color).toBe('#12B76A')
    expect(badge.props.style.borderColor).toBe('#12B76A')
    expect(badge.props.style.backgroundColor).toBe('#12B76A1A')
    expect(descendants(badge).some((node) => node.text === '微信9群')).toBe(true)

    unmount()
  })

  it('tag 为 null 时不渲染任何徽标', () => {
    const { root, unmount } = mountBadge(null)
    expect(findBadge(root)).toBeFalsy()
    unmount()
  })

  it('tag 为空对象或没有名称时也不渲染', () => {
    const { root, unmount } = mountBadge({ id: 1 })
    expect(findBadge(root)).toBeFalsy()
    unmount()
  })

  it('缺少 color 时降级为灰色，不生成非法背景值', () => {
    const { root, unmount } = mountBadge({ id: 2, name: '备用标签' })
    const badge = findBadge(root)
    expect(badge.props.style.color).toBe('#667085')
    expect(badge.props.style.backgroundColor).toBe('#6670851A')
    unmount()
  })
})

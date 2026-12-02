/**
 * BoosterTagRequiredModal 行为测试：
 * 默认选中第一个标签、单选项可切换、确认回传 tagId、空标签与 saving/error 状态。
 * 项目未安装 @vue/test-utils，沿用 OrderDeliverModal.test.js 的自定义 renderer。
 */
import { describe, expect, it } from 'vitest'
import { createRenderer, h, nextTick, reactive, ssrContextKey } from 'vue'
import { createRequire } from 'node:module'
import { readFileSync } from 'node:fs'
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc'

import BoosterTagRequiredModalSfc from '../BoosterTagRequiredModal.vue'

const source = readFileSync(new URL('../BoosterTagRequiredModal.vue', import.meta.url), 'utf8')
const descriptor = parse(source).descriptor
const setupBindings = compileScript(descriptor, { id: 'booster-tag-modal-test' }).bindings
const renderCode = compileTemplate({
  source: descriptor.template.content,
  filename: 'BoosterTagRequiredModal.vue',
  id: 'booster-tag-modal-test',
  compilerOptions: { bindingMetadata: setupBindings },
}).code
const vueRequire = createRequire(import.meta.url)('vue')
const renderFactoryCode = renderCode
  .replace(/^import \{ ([^}]+) \} from "vue"\n/m, (_match, imports) => {
    const mappings = imports.split(', ').map((part) => {
      const [name, alias] = part.split(' as ')
      return alias ? `${name}: ${alias}` : name
    })
    return `const { ${mappings.join(', ')} } = Vue\n`
  })
  .replace('export function render', 'function render')
const render = new Function('Vue', `${renderFactoryCode}; return render`)(vueRequire)
const BoosterTagRequiredModal = { ...BoosterTagRequiredModalSfc, render }

const TAGS = [
  { id: 1, name: '巅峰王者', color: '#7A5AF8', group_name: '段位' },
  { id: 2, name: '快速响应', color: '#12B76A', group_name: '服务' },
]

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

function textContent(node) {
  return `${node.text || ''}${node.children.map(textContent).join('')}`
}

function buttonByText(body, label) {
  return descendants(body).find((node) => node.type === 'button' && textContent(node).includes(label))
}

function mountModal(initialProps = {}) {
  const { renderer, body } = createTestRenderer()
  const root = createHostNode('root')
  const emitted = []
  const props = reactive({
    modelValue: true,
    tags: TAGS,
    saving: false,
    error: '',
    ...initialProps,
    'onUpdate:modelValue': (value) => emitted.push(['update:modelValue', value]),
    onConfirm: (tagId) => emitted.push(['confirm', tagId]),
  })
  const app = renderer.createApp(BoosterTagRequiredModal, props).provide(ssrContextKey, {})
  app.mount(root)

  return { body, emitted, unmount: () => app.unmount() }
}

describe('BoosterTagRequiredModal', () => {
  it('默认选中第一个标签并展示绑定说明', () => {
    const { body, unmount } = mountModal()
    const options = descendants(body).filter((node) => node.type === 'button' && node.props.role === 'radio')

    expect(options).toHaveLength(2)
    expect(options[0].props['aria-checked']).toBe(true)
    expect(options[1].props['aria-checked']).toBe(false)
    expect(textContent(body)).toContain('先绑定打手标签')
    expect(textContent(body)).toContain('绑定一次即可，后续接单默认沿用；可在个人资料修改或清除')
    // 测试环境按 SSR 编译子组件，徽标本身不渲染；这里只断言父级分组与单选项齐全，
    // 徽标用法由 boosterTagUiContract 的源码契约覆盖。
    expect(textContent(body)).toContain('段位')
    expect(textContent(body)).toContain('服务')
    unmount()
  })

  it('切换单选项后确认按钮回传所选 tagId', async () => {
    const { body, emitted, unmount } = mountModal()
    const options = descendants(body).filter((node) => node.type === 'button' && node.props.role === 'radio')

    options[1].props.onClick()
    await nextTick()

    expect(options[1].props['aria-checked']).toBe(true)
    buttonByText(body, '绑定并继续接单').props.onClick()
    expect(emitted).toContainEqual(['confirm', 2])
    unmount()
  })

  it('未选点时按默认第一个标签确认', () => {
    const { body, emitted, unmount } = mountModal()
    buttonByText(body, '绑定并继续接单').props.onClick()
    expect(emitted).toContainEqual(['confirm', 1])
    unmount()
  })

  it('无标签时展示管理员未配置说明且确认按钮禁用', () => {
    const { body, unmount } = mountModal({ tags: [] })
    expect(textContent(body)).toContain('管理员尚未配置标签，暂不需要绑定')
    expect(buttonByText(body, '绑定并继续接单').props.disabled).toBe(true)
    unmount()
  })

  it('saving 时禁用全部操作，错误文案原样展示', () => {
    const { body, emitted, unmount } = mountModal({ saving: true, error: '标签绑定失败，请稍后重试' })

    expect(textContent(body)).toContain('标签绑定失败，请稍后重试')
    expect(buttonByText(body, '取消').props.disabled).toBe(true)
    expect(buttonByText(body, '绑定中').props.disabled).toBe(true)
    buttonByText(body, '取消').props.onClick()
    expect(emitted).not.toContainEqual(['update:modelValue', false])
    unmount()
  })

  it('取消按钮关闭弹窗且不触发 confirm', () => {
    const { body, emitted, unmount } = mountModal()
    buttonByText(body, '取消').props.onClick()
    expect(emitted).toContainEqual(['update:modelValue', false])
    expect(emitted.some(([event]) => event === 'confirm')).toBe(false)
    unmount()
  })
})

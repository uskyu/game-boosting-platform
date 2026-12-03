import { readFileSync } from 'node:fs'
import { compileScript, compileStyle, compileTemplate, parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

const bubbleSource = readFileSync(new URL('../ChatMessageBubble.vue', import.meta.url), 'utf8')

function compileSfc(source, filename) {
  const { descriptor, errors } = parse(source, { filename })
  expect(errors).toEqual([])

  const script = compileScript(descriptor, { id: filename })
  const template = compileTemplate({
    source: descriptor.template.content,
    filename,
    id: filename,
    compilerOptions: { bindingMetadata: script.bindings },
  })

  expect(template.errors).toEqual([])

  for (const style of descriptor.styles) {
    const result = compileStyle({
      source: style.content,
      filename,
      id: 'data-v-order-card-test',
      scoped: style.scoped,
    })
    expect(result.errors).toEqual([])
  }

  return descriptor
}

function sliceBetween(source, startMarker, endMarker) {
  const start = source.indexOf(startMarker)
  expect(start, `missing start marker: ${startMarker}`).toBeGreaterThan(-1)
  const end = source.indexOf(endMarker, start + startMarker.length)
  expect(end, `missing end marker: ${endMarker}`).toBeGreaterThan(start)
  return source.slice(start + startMarker.length, end)
}

function templateOf(source) {
  // 模板内含嵌套 <template v-if/v-else>，必须取根模板的闭合标签
  const start = source.indexOf('<template>')
  expect(start, 'missing <template>').toBeGreaterThan(-1)
  const end = source.lastIndexOf('</template>')
  expect(end, 'missing </template>').toBeGreaterThan(start)
  return source.slice(start + '<template>'.length, end)
}

function styleOf(source) {
  return sliceBetween(source, '<style scoped>', '</style>')
}

function scriptOf(source) {
  return sliceBetween(source, '<script setup>', '</script>')
}

function blockOf(source, selector) {
  const start = source.indexOf(selector)
  expect(start, `missing block: ${selector}`).toBeGreaterThan(-1)
  const openIndex = source.indexOf('{', start + selector.length)
  let depth = 0

  for (let index = openIndex; index < source.length; index += 1) {
    if (source[index] === '{') {
      depth += 1
    } else if (source[index] === '}') {
      depth -= 1
      if (depth === 0) {
        return source.slice(start, index + 1)
      }
    }
  }

  throw new Error(`unclosed block: ${selector}`)
}

describe('ChatMessageBubble 订单上下文系统消息', () => {
  it('compiles the SFC script, template and scoped styles', () => {
    const descriptor = compileSfc(bubbleSource, 'ChatMessageBubble.vue')

    expect(descriptor.template).toBeTruthy()
    expect(descriptor.scriptSetup).toBeTruthy()
    expect(descriptor.styles.some((style) => style.scoped)).toBe(true)
  })

  it('only derives orderCardMeta from a valid order_card meta_json', () => {
    const script = scriptOf(bubbleSource)

    expect(script).toMatch(/const orderCardMeta = computed\(\(\) => \{/)
    expect(script).toMatch(/const meta = props\.message\?\.meta_json/)
    expect(script).toMatch(/meta\.type !== 'order_card'/)
    expect(script).toMatch(/Number\.isInteger\(orderId\)/)
    expect(script).toMatch(/orderId <= 0/)
    expect(script).toMatch(/link\.startsWith\('\/orders\/'\)/)
    expect(script).toMatch(/return \{ \.\.\.meta, order_id: orderId, link \}/)
  })

  it('builds a 查看 link marker and removes it from the system content', () => {
    const script = scriptOf(bubbleSource)

    expect(script).toMatch(/`查看 \$\{orderCardMeta\.value\.link\} #\$\{orderCardMeta\.value\.order_id\}`/)
    expect(script).toMatch(/const marker = orderCardLinkText\.value/)
    expect(script).toMatch(/content\.includes\(marker\)/)
    expect(script).toContain(".replace(marker, '')")
    expect(script).toContain(String.raw`.replace(/\s*[｜|]\s*$/u, '')`)
    expect(script).toMatch(/\.trim\(\)/)

    // 找不到 marker 时退回完整 content.trim()，而不是丢弃正文
    expect(script).toMatch(/if \(!content\.includes\(marker\)\) \{\s*return content\.trim\(\)/)
  })

  it('renders the order card body then a router-link to the order detail', () => {
    const template = templateOf(bubbleSource)

    expect(template).toMatch(/v-if="isSystem" class="chat-system-message"/)
    expect(template).toMatch(/<template v-if="orderCardMeta">/)
    expect(template).toMatch(/<span v-if="orderCardBefore">\{\{ orderCardBefore \}\}<\/span>/)
    expect(template).toMatch(
      /<router-link :to="orderCardMeta\.link" class="chat-order-card-link">\{\{ orderCardLinkText \}\}<\/router-link>/,
    )
    expect(template.indexOf('{{ orderCardBefore }}')).toBeLessThan(
      template.indexOf('{{ orderCardLinkText }}'),
    )
  })

  it('keeps the plain-text system message branch when there is no order card meta', () => {
    const template = templateOf(bubbleSource)

    expect(template).toMatch(/<template v-else>\{\{ message\.content \|\| '系统消息' \}\}<\/template>/)
  })

  it('styles the order link as a subtle primary underlined link', () => {
    const style = styleOf(bubbleSource)
    const link = blockOf(style, '.chat-order-card-link')
    const hover = blockOf(style, '.chat-order-card-link:hover')

    expect(link).toMatch(/color: var\(--primary\)/)
    expect(link).toMatch(/text-decoration: underline/)
    expect(link).toMatch(/text-underline-offset: 2px/)
    expect(hover).toMatch(/filter: brightness\(0\.9\)/)
  })
})

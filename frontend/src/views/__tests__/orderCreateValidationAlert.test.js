import { readFileSync } from 'node:fs'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

const createSource = readFileSync(new URL('../OrderCreate.vue', import.meta.url), 'utf8')
const alertSource = readFileSync(new URL('../../components/ViewportAlert.vue', import.meta.url), 'utf8')
const designationSource = readFileSync(new URL('../../components/order/DesignationPicker.vue', import.meta.url), 'utf8')

function compileView(source, id) {
  const { descriptor, errors } = parse(source, { filename: id })
  expect(errors).toEqual([])
  expect(() => compileScript(descriptor, { id })).not.toThrow()
  const template = compileTemplate({ source: descriptor.template.content, filename: id, id })
  expect(template.errors).toEqual([])
}

function escapeRegExp(value) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

describe('发单校验：视口顶部浮动提示 + 字段定位', () => {
  it('compiles the publish page and the viewport alert', () => {
    compileView(createSource, 'OrderCreate.vue')
    compileView(alertSource, 'ViewportAlert.vue')
  })

  it('maps field validation messages to real form controls', () => {
    const mapping = [
      ['请选择游戏', 'create-game'],
      ['原游戏已下架，请重新选择', 'create-game'],
      ['请填写订单标题', 'create-title'],
      ['请填写大于 0 的发单价格', 'create-price'],
      ['请填写老板ID', 'create-boss-contact'],
      ['老板ID不能超过 64 个字符', 'create-boss-contact'],
      ['炸单赔偿金需为大于 0 的金额', 'create-compensation'],
      ['最大接单人数需为 1-100 的整数', 'create-max-claims'],
      ['服务费费率需为 0-100 之间的数值', 'create-service-fee-rate'],
      ['请选择指定打手', 'designation-search'],
    ]

    for (const [message, fieldId] of mapping) {
      expect(createSource).toMatch(
        new RegExp(`'${escapeRegExp(message)}': '${fieldId}'`),
      )
      if (fieldId === 'designation-search') {
        expect(designationSource).toContain(`id="${fieldId}"`)
      } else {
        expect(createSource).toContain(`id="${fieldId}"`)
      }
    }
  })

  it('scrolls the failed field to center, focuses it and highlights with input-error', () => {
    expect(createSource).toMatch(/document\.getElementById\(fieldId\)/)
    expect(createSource).toMatch(/field\.scrollIntoView\(\{ block: 'center', behavior: 'smooth' \}\)/)
    expect(createSource).toMatch(/field\.focus\(\{ preventScroll: true \}\)/)
    expect(createSource).toMatch(/classList\.add\('input-error'\)/)
    expect(createSource).toMatch(/classList\.remove\('input-error'\)/)
    expect(createSource).toMatch(/FIELD_HIGHLIGHT_MS = 2_500/)
  })

  it('uses the floating alert for field errors and keeps inline banner for non-field errors', () => {
    expect(createSource).toMatch(/if \(!bossContact\) \{\s*showFieldValidation\('请填写老板ID'\)/)
    expect(createSource).toMatch(/if \(!title\) \{\s*showFieldValidation\('请填写订单标题'\)/)
    expect(createSource).toMatch(/if \(!result\.success\) \{\s*showInlineError\(result\.error\)/)
    expect(createSource).toMatch(/showInlineError\('系统已更新，请刷新页面后再发布订单'\)/)
    expect(createSource).toMatch(/showInlineError\(`订单已创建，但图片上传失败：/)
    // 字段错误不再同时写 errorMessage，避免顶部出现两份相同提示
    expect(createSource).not.toMatch(/if \(!bossContact\)[\s\S]{0,80}errorMessage\.value/)
    expect(createSource).not.toMatch(/if \(!title\)[\s\S]{0,80}errorMessage\.value/)
  })

  it('deduplicates repeated publish clicks and clears the alert on success', () => {
    expect(createSource).toMatch(/const fieldAlert = ref\(null\)/)
    expect(createSource).toMatch(/FIELD_ALERT_DEDUPE_MS = 500/)
    expect(createSource).toMatch(
      /const isImmediateRepeat = key === lastFieldAlertKey && now - lastFieldAlertAt < FIELD_ALERT_DEDUPE_MS/,
    )
    expect(createSource).toMatch(/if \(fieldId && !isImmediateRepeat\) nextTick\(\(\) => revealValidationField\(fieldId\)\)/)
    expect((createSource.match(/<ViewportAlert/g) || []).length).toBe(1)
    expect(createSource).toMatch(/dismissFieldAlert\(\)\s*successMessage\.value = '需求发出去了，等陪玩接单。'/)
  })

  it('renders the alert fixed at viewport top below the header, a11y-ready and below modals', () => {
    expect(alertSource).toContain('<Teleport to="body">')
    expect(alertSource).toContain('role="alert"')
    expect(alertSource).toContain('aria-live="assertive"')
    expect(alertSource).toContain('aria-atomic="true"')
    expect(alertSource).toContain('aria-label="关闭提示"')
    expect(alertSource).toContain('position: fixed')
    expect(alertSource).toContain('z-index: 45')
    expect(alertSource).toContain('env(safe-area-inset-top, 0px)')
    expect(alertSource).toContain('max-width: 42rem')
    expect(alertSource).toContain('pointer-events: none')
    expect(alertSource).toContain('pointer-events: auto')
    expect(alertSource).toContain('Math.min(10_000, Math.max(8_000')
    expect(alertSource).toContain('window.setTimeout(closeAlert, autoCloseMs.value)')
  })
})

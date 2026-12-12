import { readFileSync } from 'node:fs'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

import { ORDER_TEMPLATE_FIELDS, cleanTemplatePayload, resetOrderForm } from '../../utils/orderTemplates'

const createSource = readFileSync(new URL('../OrderCreate.vue', import.meta.url), 'utf8')
const adminSource = readFileSync(new URL('../AdminView.vue', import.meta.url), 'utf8')
const templateSource = readFileSync(new URL('../../utils/orderTemplates.js', import.meta.url), 'utf8')

function compileView(source, id) {
  const { descriptor, errors } = parse(source, { filename: id })
  expect(errors).toEqual([])
  expect(() => compileScript(descriptor, { id })).not.toThrow()
  const template = compileTemplate({ source: descriptor.template.content, filename: id, id })
  expect(template.errors).toEqual([])
}

describe('最低保证金要求（老板 2026-12-11）：发单/模板/管理端不丢字段', () => {
  it('compiles both publish surfaces', () => {
    compileView(createSource, 'OrderCreate.vue')
    compileView(adminSource, 'AdminView.vue')
  })

  it('keeps min_deposit_required in the template whitelist so templates and reset do not drop it', () => {
    expect(ORDER_TEMPLATE_FIELDS).toContain('min_deposit_required')
    expect(templateSource).toMatch(/ORDER_TEMPLATE_FIELDS/)
    // 模板只存金额，应用模板时必须由金额反推开关
    expect(templateSource).toMatch(/next\.min_deposit_enabled/)
    const applied = resetOrderForm(
      { min_deposit_enabled: false, min_deposit_required: '' },
      { payload: { min_deposit_required: '1000' } },
    )
    expect(applied.min_deposit_enabled).toBe(true)
    expect(applied.min_deposit_required).toBe('1000')
    // 模板没带该字段时回到「不限制」，不能留 undefined
    const cleared = resetOrderForm(
      { min_deposit_enabled: true, min_deposit_required: '1000' },
      { payload: { title: 'x' } },
    )
    expect(cleared.min_deposit_enabled).toBe(false)
    expect(cleared.min_deposit_required).toBe('')
    // 未开启时不进模板载荷
    expect(cleanTemplatePayload({ min_deposit_required: '' })).not.toHaveProperty('min_deposit_required')
    expect(cleanTemplatePayload({ min_deposit_required: 1000 })).toMatchObject({ min_deposit_required: 1000 })
  })

  it('declares the field in the create form state and the template-apply defaults', () => {
    const formState = createSource.slice(
      createSource.indexOf('const formData = ref({'),
      createSource.indexOf('// 到账时效快捷选项'),
    )
    expect(formState).toMatch(/min_deposit_enabled: false/)
    expect(formState).toMatch(/min_deposit_required: ''/)

    const applyDefaults = createSource.slice(
      createSource.indexOf('function applyTemplate('),
      createSource.indexOf('templateSheetOpen.value = false'),
    )
    expect(applyDefaults).toMatch(/min_deposit_enabled: false/)
    expect(applyDefaults).toMatch(/min_deposit_required: ''/)
  })

  it('prefills the toggle and amount when rebuilding or repeating an order', () => {
    const prefill = createSource.slice(
      createSource.indexOf('async function prefillFromOrder('),
      createSource.indexOf('async function publishOrder('),
    )
    expect(prefill).toMatch(/min_deposit_enabled: Number\(order\.min_deposit_required \|\| 0\) > 0/)
    expect(prefill).toMatch(/min_deposit_required: Number\(order\.min_deposit_required \|\| 0\) > 0[\s\S]{0,80}String\(order\.min_deposit_required\)/)
  })

  it('validates the amount and only sends the key when enabled', () => {
    const publish = createSource.slice(
      createSource.indexOf('async function publishOrder('),
      createSource.indexOf('watch(\n  catalogGames'),
    )
    expect(publish).toMatch(/if \(formData\.value\.min_deposit_enabled\) \{/)
    expect(publish).toMatch(/保证金要求需为大于 0 的金额/)
    expect(publish).toMatch(/payload\.min_deposit_required = minDepositRequired/)
    expect(publish).toMatch(/if \(minDepositRequired != null\) \{/)
    // 校验文案能定位到真实输入框
    expect(createSource).toMatch(/'保证金要求需为大于 0 的金额': 'create-min-deposit'/)
    expect(createSource).toContain('id="create-min-deposit"')
  })

  it('renders the optional min-deposit block right after the compensation block', () => {
    expect(createSource).toContain('最低保证金要求')
    expect(createSource).toMatch(/可不设置；设置后低于该保证金余额的打手无法接单（订单仍在大厅可见）/)
    const compensationIndex = createSource.indexOf('id="create-compensation"')
    const minDepositIndex = createSource.indexOf('id="create-min-deposit"')
    expect(compensationIndex).toBeGreaterThan(-1)
    expect(minDepositIndex).toBeGreaterThan(compensationIndex)
    // 同一套既有样式类，不硬编码颜色
    const block = createSource.slice(
      createSource.lastIndexOf('<div class="sm:col-span-2 rounded-tile border border-line-1 p-4">', minDepositIndex),
      minDepositIndex,
    )
    expect(block).toContain('最低保证金要求')
    expect(block).toMatch(/filter-pill-active/)
    expect(block).toMatch(/已开启/)
    expect(block).toMatch(/未开启/)
    expect(block).not.toMatch(/#[0-9a-fA-F]{3,8}/)
  })

  it('keeps the admin publish dialog payload in sync', () => {
    const stateFactory = adminSource.slice(
      adminSource.indexOf('async function openPublishModal()'),
      adminSource.indexOf('function closePublishModal()'),
    )
    expect(stateFactory).toMatch(/min_deposit_required: ''/)

    const submit = adminSource.slice(
      adminSource.indexOf('async function submitPublishModal()'),
      adminSource.indexOf('if (individualServiceFeeEnabled.value) {\n    payload.service_fee_enabled'),
    )
    expect(submit).toMatch(/state\.min_deposit_required/)
    expect(submit).toMatch(/保证金要求需为大于 0 的金额/)
    expect(submit).toMatch(/payload\.min_deposit_required = minDepositRequired/)

    expect(adminSource).toContain('id="publish-min-deposit"')
    expect(adminSource).toContain('最低保证金要求（可选）')
    expect(adminSource).toMatch(/留空表示不限制；填写 1000 则保证金 ≥1000 的打手才能接单/)
  })
})

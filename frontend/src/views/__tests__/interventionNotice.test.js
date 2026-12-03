import { readFileSync } from 'node:fs'

import { compileScript, parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

function read(relativePath) {
  return readFileSync(new URL(relativePath, import.meta.url), 'utf8')
}

const adminSettingsSource = read('../../components/admin/AdminSiteSettings.vue')
const siteStoreSource = read('../../stores/site.js')
const detailSource = read('../../views/OrderDetail.vue')

const DEFAULT_NOTICE = '对发单人处理订单结果产生纠纷发起平台介入，如果并非纠纷问题，请勿申请客服介入！恶意申请或非纠纷问题申请将扣除申请人10元服务费。'

function compileView(source, id) {
  const { descriptor, errors } = parse(source, { filename: id })
  expect(errors).toEqual([])
  expect(() => compileScript(descriptor, { id })).not.toThrow()
}

function slice(source, startMarker, endMarker) {
  const start = source.indexOf(startMarker)
  expect(start, `missing start marker: ${startMarker}`).toBeGreaterThan(-1)
  const end = source.indexOf(endMarker, start + startMarker.length)
  expect(end, `missing end marker: ${endMarker}`).toBeGreaterThan(start)
  return source.slice(start, end)
}

describe('「申请平台介入」提示 HTML 契约', () => {
  it('compiles the changed SFCs', () => {
    compileView(adminSettingsSource, 'AdminSiteSettings.vue')
    compileView(detailSource, 'OrderDetail.vue')
  })

  it('adds the intervention notice default with the exact backend copy', () => {
    expect(siteStoreSource).toContain(`intervention_notice_html: '${DEFAULT_NOTICE}'`)
  })

  it('adds the form field, sync fallback and trimmed save payload', () => {
    expect(adminSettingsSource).toContain(`const DEFAULT_INTERVENTION_NOTICE = '${DEFAULT_NOTICE}'`)
    expect(adminSettingsSource).toMatch(/intervention_notice_html: '',/)
    expect(adminSettingsSource).toMatch(
      /form\.intervention_notice_html = store\.settings\.intervention_notice_html \?\? DEFAULT_INTERVENTION_NOTICE/,
    )

    const saveBlock = slice(
      adminSettingsSource,
      'const r = await store.updateSettings({',
      'function addReplacement',
    )
    expect(saveBlock).toMatch(/intervention_notice_html: form\.intervention_notice_html\.trim\(\),/)
  })

  it('renders the editable textarea, cleaning hint and safe preview', () => {
    expect(adminSettingsSource).toMatch(/申请平台介入提示（HTML）/)
    expect(adminSettingsSource).toContain(
      '显示在订单详情『申请平台介入』弹窗标题下方；支持 HTML，留空则不显示。保存时后端会清洗脚本/iframe 等危险内容。',
    )

    expect(adminSettingsSource).toMatch(/id="intervention-notice-html"/)
    expect(adminSettingsSource).toMatch(/v-model="form\.intervention_notice_html"/)
    expect(adminSettingsSource).toMatch(/rows="6"/)
    expect(adminSettingsSource).toMatch(/maxlength="5000"/)
    expect(adminSettingsSource).toMatch(/font-mono/)
    expect(adminSettingsSource).toMatch(/:placeholder="DEFAULT_INTERVENTION_NOTICE"/)

    // 预览沿用页脚的安全判断：危险片段不渲染并给出红色阻止提示
    expect(adminSettingsSource).toContain('<script|<iframe|<object|<embed|javascript:|\\son[a-z]+\\s*=')
    expect(adminSettingsSource).toMatch(
      /class="announcement-content text-sm leading-6 text-ink-2" v-html="interventionNoticePreview"/,
    )
    expect(adminSettingsSource).toMatch(/v-else-if="interventionNoticePreviewBlocked"/)
    expect(adminSettingsSource).toMatch(/内容包含脚本类片段，保存会被拒绝，请先删除相关代码。/)
  })

  it('renders the configured notice in the order-detail dispute modal and drops the old copy', () => {
    expect(detailSource).toMatch(
      /const interventionNoticeHtml = computed\(\(\) => siteStore\.settings\.intervention_notice_html \|\| ''\)/,
    )

    const disputeModal = slice(
      detailSource,
      '<div class="modal-card" role="dialog" aria-modal="true" aria-label="申请平台介入">',
      '<label class="label" for="dispute-reason">',
    )
    expect(disputeModal).toMatch(/v-if="interventionNoticeHtml"/)
    expect(disputeModal).toMatch(/class="announcement-content mt-3 text-sm leading-6 text-ink-2"/)
    expect(disputeModal).toMatch(/v-html="interventionNoticeHtml"/)
    expect(disputeModal).not.toMatch(/提交后平台将介入处理/)

    // 标题、争议原因输入与按钮保持原样
    expect(detailSource).toMatch(/id="dispute-reason"/)
    expect(detailSource).toMatch(/确认发起/)
    expect(detailSource).not.toContain('提交后平台将介入处理')
  })
})

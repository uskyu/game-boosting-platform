/**
 * 后台「发单榜」UI 契约（source-contract 风格，与 adminStorageUi.test.js 一致）。
 *
 * 覆盖重点：
 * - AdminView 暴露 publisherRanking tab、仅管理员可见、位置在发单数据之后提现处理之前；
 * - 组件走 /admin/dashboard/publisher-ranking，参数 period + limit=30；
 * - 日榜 / 周榜 / 总榜切换，表格四列与 formatMoneyFixed 金额口径；
 * - loading / 空状态 / 失败重试 / 刷新按钮；
 * - 请求竞态防护（旧周期响应不覆盖新周期）；
 * - 两个 SFC 都能通过 parse / compileScript。
 */
import { readFileSync } from 'node:fs'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

const adminSource = readFileSync(new URL('../AdminView.vue', import.meta.url), 'utf8')
const componentSource = readFileSync(
  new URL('../../components/admin/AdminPublisherRanking.vue', import.meta.url),
  'utf8',
)

function compileView(source, id) {
  const { descriptor, errors } = parse(source, { filename: id })
  expect(errors, `${id} parse errors`).toEqual([])
  const script = compileScript(descriptor, { id })
  expect(script.content.length).toBeGreaterThan(0)
  const template = compileTemplate({
    source: descriptor.template.content,
    filename: id,
    id,
    compilerOptions: { bindingMetadata: script.bindings },
  })
  expect(template.errors, `${id} template errors`).toEqual([])
}

function buttonSnippet(source, label) {
  const marker = `>${label}</button>`
  const end = source.indexOf(marker)
  expect(end, `missing nav button: ${label}`).toBeGreaterThan(-1)
  return source.slice(source.lastIndexOf('<button', end), end + marker.length)
}

describe('admin publisher ranking tab wiring', () => {
  it('compiles both admin SFCs', () => {
    compileView(adminSource, 'AdminView.vue')
    compileView(componentSource, 'AdminPublisherRanking.vue')
  })

  it('adds publisherRanking to TAB_KEYS between 发单数据 and 提现处理', () => {
    const tabKeys = adminSource.match(/const TAB_KEYS = \[[\s\S]*?\]/)
    expect(tabKeys).not.toBeNull()
    expect(tabKeys[0]).toContain("'publisherRanking'")
    // 顺序固定在发单数据（order-analytics）之后、提现处理（withdrawals）之前
    expect(tabKeys[0].indexOf("'publisherRanking'")).toBeGreaterThan(
      tabKeys[0].indexOf("'order-analytics'"),
    )
    expect(tabKeys[0].indexOf("'publisherRanking'")).toBeLessThan(
      tabKeys[0].indexOf("'withdrawals'"),
    )
  })

  it('renders an admin-only 发单榜 tab after 发单数据 and before 提现处理', () => {
    const analyticsIndex = adminSource.indexOf('>发单数据</button>')
    const rankingIndex = adminSource.indexOf('>发单榜</button>')
    const withdrawalsIndex = adminSource.indexOf('>提现处理</button>')
    expect(analyticsIndex).toBeGreaterThan(-1)
    expect(rankingIndex).toBeGreaterThan(analyticsIndex)
    expect(withdrawalsIndex).toBeGreaterThan(rankingIndex)

    const rankingButton = buttonSnippet(adminSource, '发单榜')
    expect(rankingButton).toMatch(/v-if="isAdmin"/)
    expect(rankingButton).toMatch(/activeTab === 'publisherRanking' \? 'tab-pill-active' : 'tab-pill'/)
    expect(rankingButton).toMatch(/@click="activeTab = 'publisherRanking'"/)
  })

  it('imports and renders AdminPublisherRanking', () => {
    expect(adminSource).toContain(
      "import AdminPublisherRanking from '@/components/admin/AdminPublisherRanking.vue'",
    )
    expect(adminSource).toContain(
      '<AdminPublisherRanking v-else-if="activeTab === \'publisherRanking\'" />',
    )
    // 渲染位置紧跟发单数据面板，v-else-if 链顺序与导航一致
    const analyticsRender = adminSource.indexOf(
      '<AdminOrderAnalytics v-else-if="activeTab === \'order-analytics\'" />',
    )
    const rankingRender = adminSource.indexOf(
      '<AdminPublisherRanking v-else-if="activeTab === \'publisherRanking\'" />',
    )
    expect(rankingRender).toBeGreaterThan(analyticsRender)
  })
})

describe('AdminPublisherRanking component contracts', () => {
  it('requests the publisher ranking endpoint directly through api', () => {
    expect(componentSource).toContain("import api from '@/utils/api'")
    expect(componentSource).not.toContain("from '@/stores/")
    expect(componentSource).toContain("api.get('/admin/dashboard/publisher-ranking', {")
    expect(componentSource).toMatch(/params:\s*\{\s*period:\s*period\.value,\s*limit:\s*30\s*\}/)
  })

  it('offers 日榜 / 周榜 / 总榜 with existing filter pill styles', () => {
    expect(componentSource).toContain("{ value: 'day', label: '日榜' }")
    expect(componentSource).toContain("{ value: 'week', label: '周榜' }")
    expect(componentSource).toContain("{ value: 'all', label: '总榜' }")
    expect(componentSource).toContain('const period = ref(\'day\')')
    expect(componentSource).toMatch(/class="filter-pill"/)
    expect(componentSource).toMatch(/filter-pill-active/)
    expect(componentSource).toMatch(/@click="changePeriod\(option\.value\)"/)
  })

  it('renders the four required columns with fixed money formatting', () => {
    expect(componentSource).toContain('<th class="w-14">#</th>')
    expect(componentSource).toContain('<th>发单人</th>')
    expect(componentSource).toContain('<th class="text-right">发单数</th>')
    expect(componentSource).toContain('<th class="text-right">发单金额</th>')
    expect(componentSource).toContain("import { formatMoneyFixed } from '@/utils/display'")
    expect(componentSource).toContain('formatMoneyFixed(item.total_amount)')
    // 金额列右对齐 + 等宽数字
    expect(componentSource).toMatch(
      /<td class="text-right font-semibold tabular-nums text-price">\{\{ formatMoneyFixed\(item\.total_amount\) \}\}<\/td>/,
    )
    // 头像首字 + 用户名
    expect(componentSource).toMatch(/function avatarInitial\(item\)/)
    expect(componentSource).toMatch(/{{ avatarInitial\(item\) }}/)
    expect(componentSource).toMatch(/{{ displayName\(item\) }}/)
  })

  it('handles loading, empty and failure states with refresh/retry', () => {
    expect(componentSource).toContain("loading ? '刷新中...' : '刷新'")
    expect(componentSource).toMatch(/:disabled="loading"/)
    expect(componentSource).toMatch(/v-if="loading"/)
    expect(componentSource).toContain('skeleton')
    expect(componentSource).toContain('empty-state__title')
    expect(componentSource).toContain('暂无发单排行')
    expect(componentSource).toContain('message-error')
    expect(componentSource).toContain('role="alert"')
    expect(componentSource).toContain('重试')
  })

  it('ignores stale responses when switching periods quickly', () => {
    expect(componentSource).toMatch(/let requestSeq = 0/)
    expect(componentSource).toMatch(/const seq = \(requestSeq \+= 1\)/)
    expect(componentSource).toMatch(/if \(seq !== requestSeq\) return/)
    expect(componentSource).toMatch(/if \(seq === requestSeq\) loading\.value = false/)
  })
})

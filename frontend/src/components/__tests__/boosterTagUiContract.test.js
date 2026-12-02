/**
 * 打手标签前端契约。
 *
 * 源码层锁定以下关键点，防止后续回退：
 * - 公开/个人/后台接口路径与 v1「单个标签」语义；
 * - 个人中心绑定入口、按分组展示、保存/清除与未绑定文案；
 * - 管理台「标签管理」tab 仅管理员可见，表单色板/长度限制/删除警示齐全；
 * - 订单详情、我的派单卡片、打手主页以可选字段方式展示徽标，字段缺失不报错。
 */
import { readFileSync } from 'node:fs'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

const badgeSource = readFileSync(new URL('../BoosterTagBadge.vue', import.meta.url), 'utf8')
const storeSource = readFileSync(new URL('../../stores/boosterTags.js', import.meta.url), 'utf8')
const adminTagsSource = readFileSync(
  new URL('../admin/AdminBoosterTags.vue', import.meta.url),
  'utf8',
)
const profileSource = readFileSync(new URL('../../views/ProfileView.vue', import.meta.url), 'utf8')
const adminViewSource = readFileSync(new URL('../../views/AdminView.vue', import.meta.url), 'utf8')
const orderDetailSource = readFileSync(new URL('../../views/OrderDetail.vue', import.meta.url), 'utf8')
const orderListSource = readFileSync(new URL('../../views/OrderList.vue', import.meta.url), 'utf8')
const boosterProfileSource = readFileSync(
  new URL('../../views/BoosterProfileView.vue', import.meta.url),
  'utf8',
)

function compileSfc(source, filename) {
  const { descriptor, errors } = parse(source, { filename })
  expect(errors, `${filename} parse errors`).toEqual([])
  const script = compileScript(descriptor, { id: filename })
  const template = compileTemplate({
    source: descriptor.template.content,
    filename,
    id: filename,
    compilerOptions: { bindingMetadata: script.bindings },
  })
  expect(template.errors, `${filename} template errors`).toEqual([])
}

function slice(source, startMarker, endMarker) {
  const start = source.indexOf(startMarker)
  expect(start, `missing start marker: ${startMarker}`).toBeGreaterThan(-1)
  const end = source.indexOf(endMarker, start + startMarker.length)
  expect(end, `missing end marker: ${endMarker}`).toBeGreaterThan(start)
  return source.slice(start, end)
}

describe('打手标签 UI 契约', () => {
  it('所有改动过的 SFC 都能通过编译', () => {
    compileSfc(badgeSource, 'BoosterTagBadge.vue')
    compileSfc(adminTagsSource, 'AdminBoosterTags.vue')
    compileSfc(profileSource, 'ProfileView.vue')
    compileSfc(adminViewSource, 'AdminView.vue')
    compileSfc(orderDetailSource, 'OrderDetail.vue')
    compileSfc(orderListSource, 'OrderList.vue')
    compileSfc(boosterProfileSource, 'BoosterProfileView.vue')
  })

  it('徽标组件使用 tag.color 生成文字/边框/低透明背景，空标签不渲染', () => {
    expect(badgeSource).toMatch(/v-if="tag && tag\.name"/)
    expect(badgeSource).toMatch(/color: tag\.color/)
    expect(badgeSource).toMatch(/borderColor: tag\.color/)
    expect(badgeSource).toMatch(/backgroundColor: \(tag\.color \|\| '#667085'\) \+ '1A'/)
  })

  it('store 覆盖公开标签、我的标签与保存清空（tag_id=null）', () => {
    expect(storeSource).toContain("api.get('/site/booster-tags')")
    expect(storeSource).toContain("api.get('/users/me/booster-tag')")
    expect(storeSource).toContain("api.put('/users/me/booster-tag'")
    expect(storeSource).toContain('tag_id: tagId == null ? null : Number(tagId)')
    expect(storeSource).toMatch(/const publicTags = ref\(\[\]\)/)
    expect(storeSource).toMatch(/const myTag = ref\(null\)/)
    expect(storeSource).toMatch(/const loading = ref\(false\)/)
    expect(storeSource).toContain('fetchPublicTags')
    expect(storeSource).toContain('fetchMyTag')
    expect(storeSource).toContain('saveMyTag')
    // 公开标签响应的 items 必须归一化为数组，字段缺失不崩溃。
    expect(storeSource).toContain('Array.isArray(items) ? items : []')
    expect(storeSource).toContain('response.data?.tag || null')
  })

  it('管理台新增「标签管理」tab（仅管理员）并渲染 AdminBoosterTags', () => {
    expect(adminViewSource).toContain(
      "import AdminBoosterTags from '@/components/admin/AdminBoosterTags.vue'",
    )
    expect(adminViewSource).toContain("'boosterTags'")
    expect(adminViewSource).toMatch(
      /v-if="isAdmin"[^>]*activeTab === 'boosterTags'[^>]*>标签管理</,
    )
    expect(adminViewSource).toMatch(
      /<AdminBoosterTags v-else-if="activeTab === 'boosterTags'" \/>/,
    )
  })

  it('后台组件走 admin 接口，保留色板、长度限制与删除警示', () => {
    expect(adminTagsSource).toContain("api.get('/admin/booster-tags')")
    expect(adminTagsSource).toContain("api.post('/admin/booster-tags'")
    expect(adminTagsSource).toContain('`/admin/booster-tags/${editingId.value}`')
    expect(adminTagsSource).toContain('`/admin/booster-tags/${item.id}`')
    expect(adminTagsSource).toContain('delete(`/admin/booster-tags/${item.id}`)')

    for (const color of ['#12B76A', '#2E90FA', '#7A5AF8', '#F79009', '#F04438', '#667085']) {
      expect(adminTagsSource).toContain(color)
    }
    expect(adminTagsSource).toContain('maxlength="30"')
    expect(adminTagsSource).toContain('maxlength="50"')
    expect(adminTagsSource).toContain('标签名称不能超过 30 个字')
    expect(adminTagsSource).toContain('分组名称不能超过 50 个字')
    expect(adminTagsSource).toContain('删除后已绑定用户的标签会被清空')

    // 列表要展示标签预览、分组、颜色、排序、启用状态与操作。
    expect(adminTagsSource).toMatch(/<BoosterTagBadge :tag="item" \/>/)
    expect(adminTagsSource).toContain('item.group_name')
    expect(adminTagsSource).toContain('item.color')
    expect(adminTagsSource).toContain('item.sort_order')
    expect(adminTagsSource).toContain("item.is_active ? '已启用' : '未启用'")
    expect(adminTagsSource).toContain('@click="editTag(item)"')
    expect(adminTagsSource).toContain('@click="remove(item)"')
    // 空状态与加载态。
    expect(adminTagsSource).toContain('暂时没有打手标签')
    expect(adminTagsSource).toContain('aria-busy="true"')
  })

  it('个人中心仅非管理员展示绑定卡片，支持分组下拉与保存/清除', () => {
    expect(profileSource).toContain("import BoosterTagBadge from '@/components/BoosterTagBadge.vue'")
    expect(profileSource).toContain("import { useBoosterTagsStore } from '@/stores/boosterTags'")
    expect(profileSource).toContain('fetchPublicTags')
    expect(profileSource).toContain('fetchMyTag')
    expect(profileSource).toContain('saveMyTag')

    const card = slice(
      profileSource,
      '<article v-if="user && user.role !== \'ADMIN\'" class="surface-card p-6 sm:p-8">',
      '<h2 class="text-2xl font-semibold text-ink-1">密码</h2>',
    )
    expect(card).toContain('v-if="user && user.role !== \'ADMIN\'"')
    expect(card).toContain('未绑定标签（可选）')
    expect(card).toContain('绑定一次即可，接单时展示给发单方')
    expect(card).toContain('<BoosterTagBadge v-if="boosterTagsStore.myTag" :tag="boosterTagsStore.myTag" />')
    expect(card).toMatch(/<optgroup v-for="group in boosterTagGroups"[^>]*:label="group\.name"/)
    expect(card).toContain('@submit.prevent="saveBoosterTag"')
    expect(card).toContain('@click="clearBoosterTag"')
    expect(profileSource).toContain("(tag.group_name || '').trim() || '未分组'")
    // 后端不可用时不阻断个人中心：失败只提示中文错误。
    expect(profileSource).toContain("boosterTagMessage.value = { type: 'error', text: result.error || '标签保存失败，请稍后重试' }")
  })

  it('订单详情在打手与报名名单旁展示可选徽标', () => {
    expect(orderDetailSource).toContain("import BoosterTagBadge from '@/components/BoosterTagBadge.vue'")
    const boosterTile = slice(orderDetailSource, '<p class="info-tile__label">打手</p>', '<!-- 快捷拉黑')
    expect(boosterTile).toContain('<BoosterTagBadge v-if="order.booster_tag" :tag="order.booster_tag" />')
    expect(orderDetailSource).toMatch(
      /<BoosterTagBadge v-if="claim\.booster_tag" :tag="claim\.booster_tag"/,
    )
  })

  it('我的派单卡片在接单打手行展示 order.booster_tag', () => {
    expect(orderListSource).toContain("import BoosterTagBadge from '@/components/BoosterTagBadge.vue'")
    expect(orderListSource).toMatch(
      /<BoosterTagBadge v-if="getBoosterMetaText\(order\) && order\.booster_tag" :tag="order\.booster_tag"/,
    )
  })

  it('打手主页对 booster_tag 做可选兼容，旧响应无字段时不报错', () => {
    expect(boosterProfileSource).toContain("import BoosterTagBadge from '@/components/BoosterTagBadge.vue'")
    expect(boosterProfileSource).toMatch(
      /<BoosterTagBadge v-if="booster\.booster_tag" :tag="booster\.booster_tag" \/>/,
    )
  })
})

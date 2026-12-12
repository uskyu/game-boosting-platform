import { readFileSync } from 'node:fs'
import { compileScript, parse } from '@vue/compiler-sfc'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, disposePinia, setActivePinia } from 'pinia'

const apiGet = vi.fn()
const apiPut = vi.fn()
vi.mock('@/utils/api', () => ({
  default: {
    get: (...args) => apiGet(...args),
    put: (...args) => apiPut(...args),
    post: vi.fn(),
  },
}))

import { useSettingsStore } from '@/stores/settings'

const hallSource = readFileSync(new URL('../OrderHallView.vue', import.meta.url), 'utf8')
const settingsViewSource = readFileSync(new URL('../SettingsView.vue', import.meta.url), 'utf8')
const settingsStoreSource = readFileSync(new URL('../../stores/settings.js', import.meta.url), 'utf8')
const notificationsSource = readFileSync(new URL('../../stores/notifications.js', import.meta.url), 'utf8')
const ordersStoreSource = readFileSync(new URL('../../stores/orders.js', import.meta.url), 'utf8')

function slice(source, startMarker, endMarker) {
  const start = source.indexOf(startMarker)
  expect(start, `missing start marker: ${startMarker}`).toBeGreaterThan(-1)
  const end = source.indexOf(endMarker, start + startMarker.length)
  expect(end, `missing end marker: ${endMarker}`).toBeGreaterThan(start)
  return source.slice(start, end)
}

// 大厅头部一行：从统计条 section 到错误提示块之间（统计卡 + 发布入口 + 语音开关）
const hallHeader = slice(hallSource, '<section class="flex flex-wrap items-stretch', '</section>')
// 语音开关按钮本体（含开标签）
const hallSoundToggle = slice(hallHeader, '<!-- 新单播报语音开关', '</button>')
// 大厅列表对账兜底的条件块
const hallFallbackGuard = slice(ordersStoreSource, 'const notificationPrefs =', 'const nextPagination = {')
// 通知播报里的声音判定
const announceBlock = slice(notificationsSource, 'function announceOrderNotification(', 'function signalNewOrderNotification(')
// 设置页保存通知偏好
const saveNotificationBlock = slice(settingsViewSource, 'async function saveNotificationSettings()', 'async function savePrivacySettings()')
// store helper
const setPreferenceBlock = slice(settingsStoreSource, 'async function setNotificationPreference(', 'function resetState(')

describe('hall 新单播报语音开关（订单大厅）', () => {
  it('compiles the hall and settings views', () => {
    for (const [source, id] of [[hallSource, 'OrderHallView.vue'], [settingsViewSource, 'SettingsView.vue']]) {
      const { descriptor, errors } = parse(source, { filename: id })
      expect(errors).toEqual([])
      expect(() => compileScript(descriptor, { id })).not.toThrow()
    }
  })

  it('renders an icon-only sound toggle after the publish entry for logged-in users', () => {
    // 开关位于统计卡与发布入口之后、错误提示之前
    const publishIndex = hallHeader.indexOf('>发布</router-link>')
    const toggleIndex = hallHeader.indexOf('data-test="hall-new-order-sound-toggle"')
    expect(publishIndex).toBeGreaterThan(-1)
    expect(toggleIndex).toBeGreaterThan(publishIndex)

    // 老板 2026-12-12：去掉文字，做成圆形图标按钮省横向空间。
    // 状态改由 class 与 aria-label 表达，不再渲染「语音：开/关」文字。
    expect(hallSoundToggle).not.toContain('语音：')
    expect(hallSoundToggle).toContain(':class="newOrderSoundOn ? \'hall-sound-toggle--on\' : \'hall-sound-toggle--off\'"')
    // 仅登录用户可见
    expect(hallSoundToggle).toContain('v-if="isAuthenticated"')
    // 无障碍：aria-pressed 绑定状态 + aria-label/title 说明只静音不改通知
    expect(hallSoundToggle).toContain(':aria-pressed="newOrderSoundOn ? \'true\' : \'false\'"')
    expect(hallSoundToggle).toContain('新单语音播报：已开启，点击关闭')
    expect(hallSoundToggle).toContain('新单语音播报：关（点击开启）')
    // 内联 SVG（20px）两种图标：开=声波，关=叉号
    expect(hallSoundToggle).toContain('class="h-5 w-5"')
    expect((hallSoundToggle.match(/<svg/g) || []).length).toBe(2)
    expect(hallSoundToggle).toContain('stroke-width="1.9"')
    expect(hallSoundToggle).toMatch(/m16 9 5 6/)
  })

  it('keeps the header row wrap-friendly and the publish button shrink-0', () => {
    expect(hallHeader).toContain('flex flex-wrap items-stretch')
    // 统计卡在窄屏占满整行（basis-full），避免被按钮挤成一条缝；sm 起回到 flex-1 同行
    expect(hallHeader).toContain('hall-summary min-w-0 basis-full sm:basis-0 sm:flex-1')
    // 老板 2026-12-12：按钮文案由「发布订单」缩短为「发布」，与统计卡同一水平线
    expect(hallSource).toMatch(/class="btn-primary flex shrink-0 items-center !px-5"[\s\S]{0,40}>发布<\/router-link>/)
    expect(hallSoundToggle).toContain('shrink-0')
  })

  it('derives the displayed state from preferences and surfaces PUT failures', () => {
    expect(hallSource).toMatch(
      /const newOrderSoundOn = computed\(\s*\(\) => settingsStore\.preferences\?\.notification_settings\?\.new_order_sound !== false,?\s*\)/,
    )
    expect(hallSource).toContain('settingsStore.setNotificationPreference(\'new_order_sound\', next)')
    // 失败走既有 error 提示块：单独 ref + message-error 渲染，不静默成功
    expect(hallSource).toContain("const soundToggleError = ref('')")
    expect(hallSource).toContain('<div v-if="soundToggleError" class="message-error">{{ soundToggleError }}</div>')
    const toggleFn = slice(hallSource, 'async function toggleNewOrderSound()', '// 指定单徽标')
    expect(toggleFn).toContain("result?.success === false")
    expect(toggleFn).toContain('soundToggleError.value = result.error')
    // 服务端回写缺键时按「开」显示会假装成功，必须提示
    expect(toggleFn).toContain("settingsStore.preferences?.notification_settings?.new_order_sound !== false")
  })

  it('settings store exposes setNotificationPreference that merges instead of replacing', () => {
    expect(settingsStoreSource).toContain('setNotificationPreference,')
    expect(setPreferenceBlock).toContain('const current = preferences.value?.notification_settings || {}')
    expect(setPreferenceBlock).toContain('const merged = { ...current, [key]: value }')
    expect(setPreferenceBlock).toContain('return updatePreferences({ notification_settings: merged })')
    // 不得就地改现有对象
    expect(setPreferenceBlock).not.toMatch(/preferences\.value\.notification_settings\[key\]\s*=/)
    expect(setPreferenceBlock).not.toMatch(/\.notification_settings\.new_order_sound\s*=/)
  })

  it('gates only the new-order sound, keeping the toast and other sounds intact', () => {
    expect(announceBlock).toMatch(/let sound = payload\.type === 'ORDER_CANCEL_REQUESTED'/)
    expect(announceBlock).toMatch(/if \(sound === 'new-order' && settings\.new_order_sound === false\) \{\s*sound = null\s*\}/)
    // 门禁在 pushToast 之前，toast 仍会弹出
    expect(announceBlock.indexOf("sound === 'new-order' && settings.new_order_sound === false"))
      .toBeLessThan(announceBlock.indexOf('useToastsStore().pushToast('))
    // 被接手 / 取消申请的声音不得被该开关影响
    expect(announceBlock).not.toMatch(/'claimed'[\s\S]{0,80}new_order_sound/)
    expect(announceBlock).not.toMatch(/'cancel-requested'[\s\S]{0,80}new_order_sound/)
    // 去重键逻辑保持原样
    expect(announceBlock).toContain("soundKey: sound === 'new-order' ? notificationOrderId(payload) : null")
    expect(announceBlock).toContain('dedupKey: `notif-${payload.id}`')
    // 全局免打扰 / 按类型关闭仍是提前 return（整条通知静默）
    expect(announceBlock).toContain('if (settings.global_dnd === true || settings[payload.type] === false) return')
  })

  it('makes the hall list reconcile fallback honour new_order_sound', () => {
    expect(hallFallbackGuard).toContain('notificationPrefs.global_dnd !== true')
    expect(hallFallbackGuard).toContain('notificationPrefs.SYSTEM_ANNOUNCEMENT !== false')
    expect(hallFallbackGuard).toContain('notificationPrefs.new_order_sound !== false')
    // 三个条件是同一 guard 内的 && 串联，缺一不可
    expect(hallFallbackGuard).toMatch(/notificationPrefs\.new_order_sound !== false\s*\n\s*\)\s*\{\s*\n\s*playNewOrderOnceForOrders\(freshOrderIds\)/)
  })

  it('keeps the settings page save from wiping new_order_sound', () => {
    expect(saveNotificationBlock).toContain('...(settingsStore.preferences?.notification_settings || {})')
    expect(saveNotificationBlock).toContain('...localNotificationSettings.value')
    expect(saveNotificationBlock).toContain('global_dnd: localDnd.value')
    // 顺序必须是「原偏好 → 本页受控键 → DND」，本页键覆盖但其它键保留
    expect(saveNotificationBlock.indexOf('...(settingsStore.preferences?.notification_settings || {})'))
      .toBeLessThan(saveNotificationBlock.indexOf('...localNotificationSettings.value'))
    expect(saveNotificationBlock.indexOf('...localNotificationSettings.value'))
      .toBeLessThan(saveNotificationBlock.indexOf('global_dnd: localDnd.value'))
    expect(saveNotificationBlock).not.toContain('notification_settings: { ...localNotificationSettings.value, global_dnd: localDnd.value }')
  })
})

describe('settings store setNotificationPreference behaviour', () => {
  let pinia

  beforeEach(() => {
    apiGet.mockReset()
    apiPut.mockReset()
    pinia = createPinia()
    setActivePinia(pinia)
  })

  afterEach(() => {
    disposePinia(pinia)
  })

  it('merges into existing notification_settings without mutating them', async () => {
    const settingsStore = useSettingsStore()
    settingsStore.preferences = {
      notification_settings: { SYSTEM_ANNOUNCEMENT: true, new_order_sound: true, global_dnd: false },
      profile_visible: true,
    }
    const before = JSON.stringify(settingsStore.preferences.notification_settings)
    const currentRef = settingsStore.preferences.notification_settings

    apiPut.mockResolvedValueOnce({
      data: {
        notification_settings: { SYSTEM_ANNOUNCEMENT: true, new_order_sound: false, global_dnd: false },
        profile_visible: true,
      },
    })

    const result = await settingsStore.setNotificationPreference('new_order_sound', false)

    expect(result).toEqual({
      success: true,
      data: {
        notification_settings: { SYSTEM_ANNOUNCEMENT: true, new_order_sound: false, global_dnd: false },
        profile_visible: true,
      },
    })
    expect(apiPut).toHaveBeenCalledWith('/notifications/settings', {
      notification_settings: { SYSTEM_ANNOUNCEMENT: true, new_order_sound: false, global_dnd: false },
    })
    // 旧对象原样保留（不就地改）
    expect(JSON.stringify(currentRef)).toBe(before)
    expect(settingsStore.preferences.notification_settings.new_order_sound).toBe(false)
  })

  it('works when preferences were never fetched (defaults enabled, {} as baseline)', async () => {
    const settingsStore = useSettingsStore()
    expect(settingsStore.preferences).toBeNull()

    apiPut.mockResolvedValueOnce({ data: { notification_settings: { new_order_sound: false } } })
    const result = await settingsStore.setNotificationPreference('new_order_sound', false)

    expect(result.success).toBe(true)
    expect(apiPut).toHaveBeenCalledWith('/notifications/settings', {
      notification_settings: { new_order_sound: false },
    })
  })

  it('reports PUT failure instead of claiming success', async () => {
    const settingsStore = useSettingsStore()
    settingsStore.preferences = { notification_settings: { new_order_sound: true } }
    apiPut.mockRejectedValueOnce(new Error('网络错误'))

    const result = await settingsStore.setNotificationPreference('new_order_sound', false)

    expect(result).toEqual({ success: false, error: '网络错误' })
    // 失败后偏好保持原值（无本地乐观写入）
    expect(settingsStore.preferences.notification_settings.new_order_sound).toBe(true)
  })
})

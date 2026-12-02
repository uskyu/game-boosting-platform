/**
 * 接单前「未绑定打手标签」强制选择的前端契约。
 *
 * 锁定关键行为，防止回退：
 * - store 新增 myTagLoaded 缓存，请求失败不当作「已加载/未绑定」；
 * - 订单详情在拉起接单弹窗/预检之前先做标签预检；
 * - 无启用标签（公开列表为空）直接放行，不弹空窗；
 * - 后端 400 booster_tag_required 复用一个绑定弹窗，且不弹通用失败弹窗；
 * - 绑定成功后自动继续原接单流程（含验证码弹窗）。
 */
import { readFileSync } from 'node:fs'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

const orderDetailSource = readFileSync(new URL('../OrderDetail.vue', import.meta.url), 'utf8')
const modalSource = readFileSync(
  new URL('../../components/BoosterTagRequiredModal.vue', import.meta.url),
  'utf8',
)
const storeSource = readFileSync(new URL('../../stores/boosterTags.js', import.meta.url), 'utf8')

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

describe('接单前未绑定打手标签强制选择', () => {
  it('订单详情与绑定弹窗都能通过编译', () => {
    compileSfc(orderDetailSource, 'OrderDetail.vue')
    compileSfc(modalSource, 'BoosterTagRequiredModal.vue')
  })

  it('store 提供 myTagLoaded 缓存，失败不置 loaded，保存成功后同步标记', () => {
    expect(storeSource).toContain('const myTagLoaded = ref(false)')
    expect(storeSource).toMatch(/async function fetchMyTag\(force = false\) \{/)
    expect(storeSource).toMatch(/if \(myTagLoaded\.value && !force\) \{/)
    expect(storeSource).toContain('myTagLoaded.value = true')
    expect(storeSource).toMatch(/return \{\s*publicTags,\s*myTag,\s*myTagLoaded,/)
    // 失败分支只返回错误，不能把未绑定误判为已加载。
    const fetchMyTagBlock = slice(storeSource, 'async function fetchMyTag', 'async function saveMyTag')
    expect(fetchMyTagBlock).toContain('return { success: false, error:')
    expect(fetchMyTagBlock).not.toMatch(/catch[^}]*myTagLoaded\.value = true/s)
    // 保存成功后刷新缓存：后续接单直接沿用，不再弹绑定窗。
    const saveMyTagBlock = slice(storeSource, 'async function saveMyTag', 'return {')
    expect(saveMyTagBlock).toContain('myTagLoaded.value = true')
  })

  it('绑定弹窗具备约定的 props/emits，文案与禁用态齐全', () => {
    expect(modalSource).toMatch(/modelValue: \{\s*type: Boolean/)
    expect(modalSource).toMatch(/tags: \{\s*type: Array/)
    expect(modalSource).toMatch(/saving: \{\s*type: Boolean/)
    expect(modalSource).toMatch(/error: \{\s*type: String/)
    expect(modalSource).toContain("defineEmits(['update:modelValue', 'confirm'])")
    expect(modalSource).toContain('先绑定打手标签')
    expect(modalSource).toContain('绑定一次即可，后续接单默认沿用；可在个人资料修改或清除')
    expect(modalSource).toMatch(/<BoosterTagBadge :tag="tag" \/>/)
    expect(modalSource).toContain('管理员尚未配置标签，暂不需要绑定')
    expect(modalSource).toContain('绑定并继续接单')
    expect(modalSource).toContain('取消')
    expect(modalSource).toMatch(/:disabled="saving \|\| !tags.length"/)
    expect(modalSource).toMatch(/role="radiogroup"/)
    expect(modalSource).toMatch(/role="radio"/)
    // 空标签/后端不可用时不允许提交。
    expect(modalSource).toContain('if (props.saving || effectiveSelectedId.value == null) return')
  })

  it('OrderDetail 引入 store 与弹窗，并在 modal 区挂载', () => {
    expect(orderDetailSource).toContain("import BoosterTagRequiredModal from '@/components/BoosterTagRequiredModal.vue'")
    expect(orderDetailSource).toContain("import { useBoosterTagsStore } from '@/stores/boosterTags'")
    expect(orderDetailSource).toContain('const boosterTagsStore = useBoosterTagsStore()')
    expect(orderDetailSource).toContain('const showBoosterTagModal = ref(false)')
    expect(orderDetailSource).toContain('const boosterTagSelection = ref(null)')
    expect(orderDetailSource).toContain('const boosterTagModalError = ref(\'\')')
    expect(orderDetailSource).toContain('const boosterTagModalSaving = ref(false)')
    expect(orderDetailSource).toContain('<BoosterTagRequiredModal')
    expect(orderDetailSource).toContain('v-model="showBoosterTagModal"')
    expect(orderDetailSource).toContain(':tags="boosterTagsStore.publicTags"')
    expect(orderDetailSource).toContain(':saving="boosterTagModalSaving"')
    expect(orderDetailSource).toContain(':error="boosterTagModalError"')
    expect(orderDetailSource).toContain('@confirm="confirmBoosterTagBinding"')
  })

  it('openClaimModal 在接单预检请求之前先做标签预检，未通过直接中止', () => {
    const claimModalBlock = slice(orderDetailSource, 'async function openClaimModal()', 'function closeClaimFailModal()')
    const prepareIndex = claimModalBlock.indexOf('await prepareBoosterTagBeforeClaim()')
    const preflightIndex = claimModalBlock.indexOf('await ordersStore.fetchOrder')

    expect(prepareIndex).toBeGreaterThan(-1)
    expect(preflightIndex).toBeGreaterThan(prepareIndex)
    expect(claimModalBlock).toMatch(/if \(!\(await prepareBoosterTagBeforeClaim\(\)\)\) \{/)
    expect(claimModalBlock).toMatch(/if \(!\(await prepareBoosterTagBeforeClaim\(\)\)\) \{\s*return\s*\}/)
  })

  it('标签预检：空列表/已绑定放行，请求失败不放行，未绑定弹窗强制选择', () => {
    const prepareBlock = slice(
      orderDetailSource,
      'async function prepareBoosterTagBeforeClaim(force = false)',
      'async function confirmBoosterTagBinding',
    )
    expect(prepareBlock).toContain('boosterTagsStore.fetchPublicTags(force)')
    expect(prepareBlock).toContain('boosterTagsStore.fetchMyTag(force)')
    expect(prepareBlock).toMatch(/if \(!publicResult\.success\) \{\s*errorMessage\.value = publicResult\.error[\s\S]*?return false/)
    expect(prepareBlock).toMatch(/if \(!myResult\.success\) \{\s*errorMessage\.value = myResult\.error[\s\S]*?return false/)
    expect(prepareBlock).toMatch(/if \(!boosterTagsStore\.publicTags\.length\) \{\s*return true\s*\}/)
    expect(prepareBlock).toMatch(/if \(boosterTagsStore\.myTag\) \{\s*return true\s*\}/)
    expect(prepareBlock).toContain("boosterTagSelection.value = boosterTagsStore.publicTags[0]?.id ?? null")
    expect(prepareBlock).toContain('showBoosterTagModal.value = true')
    expect(prepareBlock).toMatch(/showBoosterTagModal\.value = true\s*\n\s*return false/)
  })

  it('绑定成功后关闭弹窗并只继续一次接单流程，失败留在弹窗内提示', () => {
    const confirmBlock = slice(
      orderDetailSource,
      'async function confirmBoosterTagBinding(tagId)',
      'async function openClaimModal()',
    )
    expect(confirmBlock).toContain('boosterTagsStore.saveMyTag(targetId)')
    expect(confirmBlock).toContain('showBoosterTagModal.value = false')
    expect(confirmBlock).toContain('await openClaimModal()')
    // 失败只设置中文错误，不关闭弹窗、不继续接单。
    expect(confirmBlock).toMatch(/if \(!result\.success\) \{\s*boosterTagModalError\.value = result\.error[\s\S]*?return\s*\}/)
    expect(confirmBlock).toContain("'标签绑定失败，请稍后重试'")
    expect(confirmBlock.match(/await openClaimModal\(\)/g)).toHaveLength(1)
  })

  it('接单接口识别 booster_tag_required 后转绑定弹窗，不弹通用失败弹窗', () => {
    const confirmClaimBlock = slice(
      orderDetailSource,
      'async function handleConfirmClaim()',
      'function openDeliverModal()',
    )
    expect(confirmClaimBlock).toContain("result.detail?.code === 'booster_tag_required'")

    const failureRegion = slice(
      confirmClaimBlock,
      '// 失败（含 409 重复确认）：保留页面顶部错误提示，同时中央强提醒。',
      'const dailyLimit = parseDailyLimitInfo(result.detail)',
    )
    expect(failureRegion).toContain('showClaimModal.value = false')

    const tagBranch = slice(
      failureRegion,
      "if (result.detail?.code === 'booster_tag_required') {",
      '// 验证码无论因何失败都已被服务端消费',
    )
    expect(tagBranch).toContain('await prepareBoosterTagBeforeClaim(true)')
    expect(tagBranch).toContain('return')
    expect(tagBranch).not.toContain('showClaimFailModal')
    expect(tagBranch).not.toContain('showDailyLimitModal')
  })
})

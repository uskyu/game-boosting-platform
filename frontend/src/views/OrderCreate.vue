<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { useGamesStore } from '@/stores/games'
import { useOrdersStore } from '@/stores/orders'
import { useOrderTemplatesStore } from '@/stores/orderTemplates'
import { useServiceFeeStore } from '@/stores/serviceFee'
import { useAuthStore } from '@/stores/auth'
import { useAppUpdateStore } from '@/stores/appUpdate'
import { useSiteStore } from '@/stores/site'
import DesignationPicker from '@/components/order/DesignationPicker.vue'
import ViewportAlert from '@/components/ViewportAlert.vue'
import api from '@/utils/api'
import { DEFAULT_PAYOUT_DELAY_DAYS, formatFeeRate, formatMoneyFixed, parsePayoutDelay, serviceFeeBreakdown } from '@/utils/display'
import { getPublishButtonLabel } from '@/utils/humanCopy'
import { cleanTemplatePayload, resetOrderForm } from '@/utils/orderTemplates'
import { measureOrderFlowStage } from '@/utils/orderFlowTiming'
import { tryDirectImageUpload } from '@/utils/directImageUpload'

const router = useRouter()
const route = useRoute()
const gamesStore = useGamesStore()
const ordersStore = useOrdersStore()
const templatesStore = useOrderTemplatesStore()
const serviceFeeStore = useServiceFeeStore()
const authStore = useAuthStore()
const appUpdateStore = useAppUpdateStore()
const siteStore = useSiteStore()
// 全局服务费设置与逐单开关对任何发布者生效（2026-10-11 修复：此前按管理员
// 身份门禁，普通用户发单既没有逐单选项、也不按全局费率收服务费）
const globalServiceFeeRate = ref(0)
const individualServiceFeeEnabled = ref(false)
const templateSheetOpen = ref(false)
const saveTemplateOpen = ref(false)
const templateName = ref('')
const templateMessage = ref('')
const errorMessage = ref('')
// 字段校验错误独立于顶部内联 banner：前者固定在当前视口顶部，并滚到/聚焦具体字段；
// 后者只承接接口失败、上传失败、续单预检失败等不可定位错误，避免同一错误显示两遍。
const fieldAlert = ref(null)
const fieldAlertNonce = ref(0)
const FIELD_HIGHLIGHT_MS = 2_500
const FIELD_ALERT_DEDUPE_MS = 500
let lastFieldAlertKey = ''
let lastFieldAlertAt = 0
let fieldHighlightTimer = null
let highlightedField = null

// message → 表单字段 id：新增/调整校验文案时在这里补映射，错填会落到真实输入框。
const FIELD_IDS_BY_VALIDATION_MESSAGE = {
  '请选择游戏': 'create-game',
  '原游戏已下架，请重新选择': 'create-game',
  '请填写订单标题': 'create-title',
  '请填写大于 0 的发单价格': 'create-price',
  '请填写老板ID': 'create-boss-contact',
  '老板ID不能超过 64 个字符': 'create-boss-contact',
  '炸单赔偿金需为大于 0 的金额': 'create-compensation',
  '保证金要求需为大于 0 的金额': 'create-min-deposit',
  '最大接单人数需为 1-100 的整数': 'create-max-claims',
  '服务费费率需为 0-100 之间的数值': 'create-service-fee-rate',
  '请选择指定打手': 'designation-search',
}

function resolveValidationFieldId(message, explicitFieldId) {
  return explicitFieldId || FIELD_IDS_BY_VALIDATION_MESSAGE[message] || ''
}

function clearFieldHighlight() {
  if (fieldHighlightTimer != null) {
    window.clearTimeout(fieldHighlightTimer)
    fieldHighlightTimer = null
  }
  if (highlightedField) {
    highlightedField.classList.remove('input-error')
    highlightedField = null
  }
}

function revealValidationField(fieldId) {
  if (!fieldId || typeof document === 'undefined') return
  const field = document.getElementById(fieldId)
  if (!field) return
  clearFieldHighlight()
  // 用现有 input-error 高亮 2.5 秒；不改字段本身的任何业务状态。
  field.classList.add('input-error')
  highlightedField = field
  fieldHighlightTimer = window.setTimeout(() => {
    field.classList.remove('input-error')
    if (highlightedField === field) highlightedField = null
    fieldHighlightTimer = null
  }, FIELD_HIGHLIGHT_MS)
  field.scrollIntoView({ block: 'center', behavior: 'smooth' })
  try {
    field.focus({ preventScroll: true })
  } catch {
    field.focus()
  }
}

function showFieldValidation(message, explicitFieldId) {
  // 字段错误不再同时写内联 banner，避免页面顶部出现两份相同提示。
  errorMessage.value = ''
  const fieldId = resolveValidationFieldId(message, explicitFieldId)
  const key = `${fieldId}\n${message}`
  const now = Date.now()
  // 连续点击发布：同一提示只保留一个实例，且只在首次出现时滚动/聚焦。
  const isImmediateRepeat = key === lastFieldAlertKey && now - lastFieldAlertAt < FIELD_ALERT_DEDUPE_MS
  lastFieldAlertKey = key
  lastFieldAlertAt = now
  fieldAlert.value = { message, fieldId, nonce: ++fieldAlertNonce.value }
  if (fieldId && !isImmediateRepeat) nextTick(() => revealValidationField(fieldId))
}

function dismissFieldAlert() {
  fieldAlert.value = null
  clearFieldHighlight()
}

// 非字段错误（接口/上传/版本/续单预检）继续走页面顶部内联 banner。
function showInlineError(message) {
  dismissFieldAlert()
  errorMessage.value = message
}

const submitting = ref(false)
const createActionsBar = ref(null)

function templateFields() {
  const fields = cleanTemplatePayload(formData.value)
  delete fields.attachments
  return fields
}

async function saveTemplate() {
  if (!templateName.value.trim()) { templateMessage.value = '请输入模板名称'; return }
  const result = await templatesStore.createTemplate(templateName.value, templateFields())
  if (!result.success) { templateMessage.value = result.error; return }
  saveTemplateOpen.value = false; templateName.value = ''; templateMessage.value = '模板已保存'
}

function applyTemplate(template) {
  formData.value = resetOrderForm({
    game_id: null, game_name: '', title: '', price: '', service_type: '陪玩', notes: '',
    description_raw: '', boss_contact: '', max_claims: 1, compensation_enabled: false,
    compensation_amount: '', min_deposit_enabled: false, min_deposit_required: '',
    payout_delay_days: '', payout_delay_hours: '',
    require_delivery_image: true,
    // 模板不存服务费字段，必须在此补默认值，否则留下 undefined 会被提交校验当成非法费率
    service_fee_enabled: false, service_fee_rate: '',
    attachments: formData.value.attachments,
  }, template)
  handleGameChange()
  // 指定人独立于 formData、不进模板；模板可能带别的 max_claims，指定模式下强制回 1
  if (claimMode.value === 'designated') {
    formData.value.max_claims = 1
  }
  if (individualServiceFeeEnabled.value && globalServiceFeeRate.value > 0) {
    formData.value.service_fee_enabled = true
  }
  templateSheetOpen.value = false
  templateMessage.value = `已应用模板：${template.name}`
}

async function removeTemplate(template) {
  await templatesStore.deleteTemplate(template.id)
}

const successMessage = ref('')
const attachmentTypes = ['image/png', 'image/jpeg', 'image/webp']
const maxAttachmentCount = 5
const maxAttachmentSize = 10 * 1024 * 1024
const uploadProgress = ref('')

// 真正待上传的图片只有 File 对象；从原单带过来的附件是 {url,name,...} 对象，
// 直接进 payload.attachments（OrderCreate schema 本就支持），不再走创建后上传。
function isUploadFile(item) {
  return typeof File !== 'undefined' && item instanceof File
}

function validateAttachments(files) {
  const selected = Array.from(files || []).filter(isUploadFile)
  if (selected.length > maxAttachmentCount) return '订单最多上传5张图片'
  const invalid = selected.find((file) => !attachmentTypes.includes((file.type || '').toLowerCase()))
  if (invalid) return `仅支持 PNG、JPEG、WebP 图片：${invalid.name}`
  const oversized = selected.find((file) => file.size > maxAttachmentSize)
  if (oversized) return `单张图片不能超过10MB：${oversized.name}`
  return ''
}

// 从原单带过来的附件条目（非 File）：URL 形状见 schemas/order.py 的 OrderAttachment
// （{url,name,size,content_type}），OrderCreate.attachments 接受的正是这个形态。
function carriedAttachments() {
  return Array.from(formData.value.attachments || [])
    .filter((item) => !isUploadFile(item) && item && typeof item === 'object' && typeof item.url === 'string')
}

async function uploadAttachments(orderId, files) {
  const selected = Array.from(files || []).filter(isUploadFile)
  for (let index = 0; index < selected.length; index += 1) {
    const file = selected[index]
    submitStage.value = `图片上传中 ${index + 1}/${selected.length}`
    uploadProgress.value = `${index + 1}/${selected.length}（0%）`
    // 优先走 COS 直传（浏览器 -> 对象存储，不经服务器带宽）；
    // 未启用对象存储或直传失败时回退到原来的 multipart 上传。
    const direct = await tryDirectImageUpload(file, {
      scope: 'order_attachment',
      orderId,
      onProgress: (percent) => {
        uploadProgress.value = `${index + 1}/${selected.length}（${percent}%）`
      },
    })
    if (direct) continue
    const body = new FormData()
    body.append('attachment', file)
    await api.post(`/orders/${orderId}/attachments`, body, {
      headers: { 'Content-Type': 'multipart/form-data' },
      onUploadProgress: (event) => {
        const percent = event.total ? Math.round((event.loaded / event.total) * 100) : 0
        uploadProgress.value = `${index + 1}/${selected.length}（${percent}%）`
      },
    })
  }
  uploadProgress.value = ''
}

const formData = ref({
  game_id: null,
  game_name: '',
  title: '',
  price: '',
  service_type: '陪玩',
  notes: '',
  ai_tags: null,
  attachments: null,
  description_raw: '',
  // 老板ID / 炸单赔偿金 / 到账时效 / 最大接单人数
  boss_contact: '',
  max_claims: 1,
  compensation_enabled: false,
  compensation_amount: '',
  // 最低保证金要求：开关默认关，开启后填写金额；留空/关闭 = 不限制
  min_deposit_enabled: false,
  min_deposit_required: '',
  // 到账时效：表单保持留空（不预填）。不填时后端按默认 3 天算
  // （老板 2026-10-18），发布人想改再点下面的快捷选项或手填。
  payout_delay_days: '',
  payout_delay_hours: '',
  // 老板开关：必须上传完成截图才能申请结单（默认开启）
  require_delivery_image: true,
  service_fee_enabled: false,
  service_fee_rate: '',
})

// 到账时效快捷选项：点选后填入天/小时输入框
const payoutDelayShortcuts = [
  { label: '1天', days: 1, hours: '' },
  { label: '3天', days: 3, hours: '' },
  { label: '7天', days: 7, hours: '' },
  { label: '12小时', days: '', hours: 12 },
  { label: '1天12小时', days: 1, hours: 12 },
]

function applyPayoutDelayShortcut(shortcut) {
  formData.value.payout_delay_days = shortcut.days
  formData.value.payout_delay_hours = shortcut.hours
}

const serviceFeeShortcuts = [
  { label: '5%', rate: '5' },
  { label: '8%', rate: '8' },
  { label: '10%', rate: '10' },
]

const serviceFeePreview = computed(() => {
  if (!formData.value.service_fee_enabled) return null
  const price = Number(formData.value.price)
  if (!Number.isFinite(price) || price <= 0) return null
  const typed = Number(formData.value.service_fee_rate)
  const rate = formData.value.service_fee_rate === '' ? globalServiceFeeRate.value : typed
  const breakdown = serviceFeeBreakdown(price, Number.isFinite(rate) ? rate : 0)
  return { price, ratePercent: breakdown.ratePercent, fee: breakdown.fee, net: breakdown.net }
})

// 游戏下拉：只列管理员上架的游戏；仅有一个时默认选中
const catalogGames = computed(() => gamesStore.games)
const selectedGame = computed(() => (
  formData.value.game_id ? gamesStore.getGameById(Number(formData.value.game_id)) : null
))
// 发布栏锁 = 发布请求（submitting）+ 原单预填（recycleLoading，见 prefillFromOrder）；
// 不再读 store 的全局 loading——列表刷新/动作请求的 loading 不再误锁本页按钮。
const isSubmitting = computed(() => submitting.value || recycleLoading.value)
const submitStage = ref('')
const createdOrderUploadFailed = ref(false)
const createdOrderId = ref(null)

// 余额托管提示：发布后冻结 ¥price × max_claims，完结后结算给打手
const escrowHint = computed(() => {
  const price = Number(formData.value.price)
  const maxClaims = Number(formData.value.max_claims) || 1
  if (Number.isFinite(price) && price > 0) {
    return `发布后将冻结 ¥${(price * maxClaims).toFixed(2)} 托管，完结后结算给打手`
  }
  return '发布后将冻结 ¥发单价格 × 接单人数 的托管金额，完结后结算给打手'
})

// 接单方式：公开（默认）/ 指定（只有一名指定打手可见可接）。
// 指定人状态独立于 formData，避免被模板/租户字段影响；max_claims 在指定模式下锁定为 1。
const claimMode = ref('public')
const designatedUser = ref(null)

function setClaimMode(mode) {
  claimMode.value = mode === 'designated' ? 'designated' : 'public'
  if (claimMode.value === 'designated') {
    formData.value.max_claims = 1
  }
}

// 指定模式下无论模板/预填把 max_claims 写成多少，都强制回 1（输入框同时 disabled）
watch(() => formData.value.max_claims, (value) => {
  if (claimMode.value === 'designated' && Number(value) !== 1) {
    formData.value.max_claims = 1
  }
})

const canPublish = computed(() => {
  return Boolean(
    selectedGame.value
    && !gameOffline.value
    && formData.value.title.trim()
    && Number(formData.value.price) > 0
    && (claimMode.value !== 'designated' || Boolean(designatedUser.value))
  )
})

function handleGameChange() {
  formData.value.service_type = '陪玩'
  const game = selectedGame.value
  formData.value.game_name = game?.name || ''
}

// 发单权限门禁（独立于上面的表单校验 canPublish，现有测试精确断言表单表达式）。
// 无权限时整页只显示阻止卡片，不加载游戏/模板/服务费，也不处理重建预填。
const hasPublishPermission = computed(() => authStore.canPublish)
const publishApplyEnabled = computed(() => siteStore.settings.publish_permission_apply_enabled !== false)

// ── 重建 / 续单预填（URL: /orders/create?recycle=<orderId>&mode=rebuild|repeat）──
// 原游戏已下架时保留 game_id/game_name 并告警，发布被 canPublish 拦截
const recycleOrderId = ref(null)
const recycleMode = ref('')
// 预填是否失败/原单是否有可指定打手：续单失败时绝不能悄悄按公开单发布。
const recyclePrefillFailed = ref(false)
const repeatSourceTargetId = ref(null)
const repeatDispatchHint = computed(() => {
  if (recycleMode.value !== 'repeat') return ''
  if (claimMode.value !== 'designated') {
    return '本次续单按公开单发布，所有符合条件的打手都可以看见并接单。'
  }
  if (!designatedUser.value) {
    return '本次续单为指定接单，请先选择打手；发布后仅指定打手可见并可接单。'
  }
  const username = designatedUser.value.username || '原接单打手'
  return `本次续单指定给 ${username}，仅该打手可见并可接单。`
})
// 预填原单期间的页面本地锁：详情请求现在不写 store 的全局 loading（它归列表
// 请求所有），预填要不要禁用发布栏由本页自己的请求状态决定，互不牵连。
const recycleLoading = ref(false)
const gameOffline = computed(() => (
  Boolean(formData.value.game_id)
  && !catalogGames.value.some((game) => Number(game.id) === Number(formData.value.game_id))
))

// canPublish 是按钮门禁；真正被绕过时，这里给出第一个可定位的缺失项，
// 而不是把用户带回一句笼统的「都是必填项」。
function resolveMissingPublishField() {
  if (!selectedGame.value) return { message: '请选择游戏', fieldId: 'create-game' }
  if (gameOffline.value) return { message: '原游戏已下架，请重新选择', fieldId: 'create-game' }
  if (!formData.value.title.trim()) return { message: '请填写订单标题', fieldId: 'create-title' }
  if (!(Number(formData.value.price) > 0)) return { message: '请填写大于 0 的发单价格', fieldId: 'create-price' }
  if (claimMode.value === 'designated' && !designatedUser.value) {
    return { message: '请选择指定打手', fieldId: 'designation-search' }
  }
  return null
}

async function prefillFromOrder(orderId, mode) {
  recycleOrderId.value = orderId
  recycleMode.value = mode
  recyclePrefillFailed.value = false
  repeatSourceTargetId.value = null
  recycleLoading.value = true
  try {
    const result = await ordersStore.fetchOrder(orderId)
    const order = result?.data || ordersStore.currentOrder
    if (!order) {
      recyclePrefillFailed.value = true
      errorMessage.value = result?.error || '原订单读取失败，请手动填写后发布'
      return
    }
    const price = order.price != null ? String(order.price) : ''
    const compensation = Number(order.compensation_amount || 0)
    formData.value = {
      ...formData.value,
      game_id: order.game_id ?? null,
      game_name: order.game_name || '',
      // 续单：指定同一位打手（标题「指定<打手名>」）；无人接过的单没有打手可指定，
      // 沿用原标题（此时续单与重建等价）；重建一律沿用原标题
      title: mode === 'repeat' && order.booster?.username
        ? `指定${order.booster.username}`
        : (order.title || ''),
      price,
      description_raw: order.description_raw || '',
      notes: order.notes || '',
      boss_contact: order.boss_contact || '',
      max_claims: Number(order.max_claims) || 1,
      compensation_enabled: compensation > 0,
      compensation_amount: compensation > 0 ? String(order.compensation_amount) : '',
      payout_delay_days: order.payout_delay_days ?? '',
      payout_delay_hours: order.payout_delay_hours ?? '',
      require_delivery_image: Boolean(order.require_delivery_image),
      // 原单的保证金门槛同开关一起回填，重建/续单不能把它丢掉
      min_deposit_enabled: Number(order.min_deposit_required || 0) > 0,
      min_deposit_required: Number(order.min_deposit_required || 0) > 0
        ? String(order.min_deposit_required)
        : '',
      // 原单附件以对象形态直接进 payload.attachments（含 /uploads/orders/ URL），
      // 用户仍可继续选新图一起发布
      attachments: Array.isArray(order.attachments) ? [...order.attachments] : [],
    }
    // 指定接单预填：
    // - 原单本身指定了打手：重建/续单都沿用该指定人；
    // - 普通续单：把原单打手作为指定人，让「续单」真正只给他；
    // - 普通重建：保持公开模式，不擅自指定原打手。
    const designatedPrefill = order.designated_booster
      || (mode === 'repeat' ? order.booster : null)
    if (designatedPrefill?.id != null) {
      claimMode.value = 'designated'
      repeatSourceTargetId.value = mode === 'repeat' ? Number(designatedPrefill.id) : null
      designatedUser.value = {
        id: designatedPrefill.id,
        username: designatedPrefill.username,
        avatar_url: designatedPrefill.avatar_url ?? null,
        ...(designatedPrefill.deposit_balance != null
          ? { deposit_balance: designatedPrefill.deposit_balance }
          : {}),
      }
      formData.value.max_claims = 1
    } else if (mode === 'repeat' && order.booster_id != null) {
      // 原单确实有接单打手，详情却没能给出可指定的目标信息：这是数据/接口
      // 异常，绝不能悄悄按公开单发布（否则全站打手都可见，正是 2026-11-24
      // 反馈的 bug）。直接阻断，让用户重试或改用重建。
      recyclePrefillFailed.value = true
      errorMessage.value = '无法读取原单的接单打手信息，续单可能变成公开单；请重新打开续单或改用「重建订单」'
      claimMode.value = 'public'
      designatedUser.value = null
      return
    } else {
      claimMode.value = 'public'
      designatedUser.value = null
    }
    if (individualServiceFeeEnabled.value) {
      const feeRate = Number(order.service_fee_rate || 0)
      formData.value.service_fee_enabled = feeRate > 0
      formData.value.service_fee_rate = feeRate > 0 ? String(order.service_fee_rate) : ''
    }
    // 游戏仍在架时同步 catalog 里的最新名称；已下架则保留原值并告警
    if (selectedGame.value) {
      handleGameChange()
    }
  } catch (err) {
    recyclePrefillFailed.value = true
    errorMessage.value = err?.message || '原订单读取失败，请稍后重试或改用重建订单'
  } finally {
    // 预填结束（成功、失败、原单不存在）都要解锁发布栏
    recycleLoading.value = false
  }
}

async function publishOrder() {
  if (submitting.value) return
  // 发版后长驻旧页面的入口：旧代码可能不认识指定派单，先要求刷新再发单。
  if (appUpdateStore.available) {
    showInlineError('系统已更新，请刷新页面后再发布订单')
    return
  }
  // 续单必须确认原单/指定人：预填失败时默认 public 会悄悄把指定单发成公开单。
  if (recycleMode.value === 'repeat' && recyclePrefillFailed.value) {
    showInlineError('原订单读取失败，无法确认指定打手；请重新打开续单或改用重建订单')
    return
  }
  if (recycleMode.value === 'repeat' && repeatSourceTargetId.value && claimMode.value !== 'designated') {
    showInlineError('原单有接单打手，续单默认指定该打手；如确需公开，请改用「重建订单」')
    return
  }
  if (claimMode.value === 'designated' && !designatedUser.value) {
    showFieldValidation('请选择指定打手')
    return
  }
  if (!canPublish.value) {
    const missing = resolveMissingPublishField()
    if (missing) {
      showFieldValidation(missing.message, missing.fieldId)
    } else {
      showInlineError('游戏、标题和价格都是必填项。')
    }
    return
  }

  submitting.value = true
  errorMessage.value = ''
  dismissFieldAlert()
  submitStage.value = '创建订单中'
  const attachmentCount = Array.from(formData.value.attachments || []).filter(isUploadFile).length
  try {
    await measureOrderFlowStage('order_publish', 'publish_total', async () => {
      uploadProgress.value = ''

      const attachmentError = validateAttachments(formData.value.attachments)
      if (attachmentError) {
        showFieldValidation(attachmentError, 'create-attachments')
        return
      }

      const bossContact = formData.value.boss_contact.trim()
      // 老板 2026-10-05 拍板：老板ID必填（打手接单后凭此添加老板好友）
      if (!bossContact) {
        showFieldValidation('请填写老板ID')
        return
      }
      if (bossContact.length > 64) {
        showFieldValidation('老板ID不能超过 64 个字符')
        return
      }

      let compensationAmount = null
      if (formData.value.compensation_enabled) {
        compensationAmount = Number(formData.value.compensation_amount)
        if (!Number.isFinite(compensationAmount) || compensationAmount <= 0) {
          showFieldValidation('炸单赔偿金需为大于 0 的金额')
          return
        }
      }

      let minDepositRequired = null
      if (formData.value.min_deposit_enabled) {
        minDepositRequired = Number(formData.value.min_deposit_required)
        if (!Number.isFinite(minDepositRequired) || minDepositRequired <= 0) {
          showFieldValidation('保证金要求需为大于 0 的金额')
          return
        }
      }

      const payoutDelay = parsePayoutDelay(formData.value.payout_delay_days, formData.value.payout_delay_hours)
      if (payoutDelay.error) {
        // 「需至少设置天数或小时数」同时提到两者，此时优先回到天数输入框。
        const payoutFieldId = payoutDelay.error.includes('小时') && !payoutDelay.error.includes('天数')
          ? 'create-payout-delay-hours'
          : 'create-payout-delay-days'
        showFieldValidation(payoutDelay.error, payoutFieldId)
        return
      }

      // 指定单只能 1 人接：即使 formData 被模板/旧值污染，也按 1 提交
      const maxClaims = claimMode.value === 'designated'
        ? 1
        : Number(formData.value.max_claims)
      if (!Number.isInteger(maxClaims) || maxClaims < 1 || maxClaims > 100) {
        showFieldValidation('最大接单人数需为 1-100 的整数')
        return
      }

      let serviceFeeRate = null
      // null/undefined 视同留空（走全局费率），只有显式填了值才校验
      if (individualServiceFeeEnabled.value && formData.value.service_fee_enabled && formData.value.service_fee_rate != null && formData.value.service_fee_rate !== '') {
        serviceFeeRate = Number(formData.value.service_fee_rate)
        if (!Number.isFinite(serviceFeeRate) || serviceFeeRate < 0 || serviceFeeRate > 100) {
          showFieldValidation('服务费费率需为 0-100 之间的数值')
          return
        }
      }

      const title = formData.value.title.trim()
      // 标题必填（2026-10-19 老板拍板）：这里再拦一道，后端同样强制
      if (!title) {
        showFieldValidation('请填写订单标题')
        return
      }
      const payload = {
        game_id: selectedGame.value.id,
        game_name: selectedGame.value.name,
        title,
        price: Number(formData.value.price),
        // 需求描述改为可选：留空就不传，后端归一为 NULL，列表会自动回退到标题/AI 摘要
        description_raw: formData.value.description_raw.trim() || null,
        service_type: '陪玩',
        notes: formData.value.notes.trim() || null,
        boss_contact: bossContact || null,
        max_claims: maxClaims,
        // 指定模式带指定人 id；公开模式显式传 null，避免旧值残留
        designated_booster_id: claimMode.value === 'designated'
          ? (designatedUser.value?.id ?? null)
          : null,
        payout_delay_days: payoutDelay.days,
        payout_delay_hours: payoutDelay.hours,
        require_delivery_image: formData.value.require_delivery_image,
      }
      if (compensationAmount != null) {
        payload.compensation_amount = compensationAmount
      }
      // 未开启时整个键都不发（后端默认不限制），不能用 null 覆盖历史行为
      if (minDepositRequired != null) {
        payload.min_deposit_required = minDepositRequired
      }
      // 从原单带过来的附件（URL 条目）直接进 payload；File 仍走创建后上传
      if (individualServiceFeeEnabled.value) {
        payload.service_fee_enabled = formData.value.service_fee_enabled
        if (serviceFeeRate != null) payload.service_fee_rate = serviceFeeRate
      }
      const keptAttachments = carriedAttachments()
      if (keptAttachments.length) {
        payload.attachments = keptAttachments
      }

      submitStage.value = '创建订单中'
      const result = await measureOrderFlowStage(
        'order_publish',
        'create_api',
        () => ordersStore.createOrder(payload),
        attachmentCount,
      )
      if (!result.success) {
        showInlineError(result.error)
        return
      }
      createdOrderId.value = result.data.id

      try {
        await measureOrderFlowStage(
          'order_publish',
          'attachment_uploads',
          () => uploadAttachments(result.data.id, formData.value.attachments),
          attachmentCount,
        )
      } catch (error) {
        uploadProgress.value = ''
        createdOrderUploadFailed.value = true
        showInlineError(`订单已创建，但图片上传失败：${error.message || '请稍后重试'}。请勿重新发布同一订单，附件仍保留在表单中。`)
        return
      }

      dismissFieldAlert()
      successMessage.value = '需求发出去了，等陪玩接单。'
      submitStage.value = '即将跳转'
      await new Promise((resolve) => window.setTimeout(resolve, 900))
      await router.push({ name: 'orders' })
    }, attachmentCount)
  } finally {
    submitting.value = false
    submitStage.value = ''
  }
}

watch(
  catalogGames,
  (games) => {
    if (formData.value.game_id == null && games.length === 1) {
      formData.value.game_id = games[0].id
      handleGameChange()
    }
  },
  { immediate: true }
)

onMounted(async () => {
  // 无发单权限：不请求游戏目录/模板/服务费，也不处理 recycle 预填，直接展示阻止卡片
  if (!hasPublishPermission.value) return
  await Promise.all([gamesStore.ensureCatalog(), templatesStore.fetchTemplates()])
  // 全局服务费设置任何发布者都要读：总开关关闭时本单按全局费率烙盘
  // （表单给一句说明），开启时才渲染逐单「本单服务费」区块。
  const feeResult = await serviceFeeStore.fetchSettings(true)
  if (feeResult.success) {
    globalServiceFeeRate.value = Number(feeResult.data?.service_fee_rate ?? 0)
    individualServiceFeeEnabled.value = Boolean(feeResult.data?.individual_service_fee_enabled)
    if (individualServiceFeeEnabled.value && globalServiceFeeRate.value > 0) {
      formData.value.service_fee_enabled = true
    }
  }
  // 续单/重建前主动核对一次构建版本：长驻旧页面（微信 XWEB）里跑的旧代码
  // 不认识指定派单，会把续单发成公开单（2026-11-24 线上反馈）。
  const recycleId = Number(route.query.recycle)
  const wantsRecycle = Number.isInteger(recycleId) && recycleId > 0
  if (wantsRecycle) {
    await appUpdateStore.checkNow()
    if (appUpdateStore.available) {
      recyclePrefillFailed.value = true
      errorMessage.value = '系统已更新，请刷新页面后再续单（当前页面运行的是旧版本）'
      return
    }
  }
  // 重建 / 续单：等 catalog 就绪后再拉原单，避免游戏下拉还没渲染
  if (wantsRecycle) {
    const mode = route.query.mode === 'repeat' ? 'repeat' : 'rebuild'
    await prefillFromOrder(recycleId, mode)
    if (mode === 'rebuild' && !errorMessage.value) {
      await nextTick()
      window.requestAnimationFrame(() => {
        createActionsBar.value?.scrollIntoView({ behavior: 'smooth', block: 'end' })
      })
    }
  }
})

onBeforeUnmount(() => {
  clearFieldHighlight()
})
</script>

<template>
  <div class="page-shell page-shell--create space-y-6">
    <template v-if="hasPublishPermission">
    <section class="hero-panel p-6 sm:p-8">
      <p class="eyebrow">发布订单</p>
      <h1 class="section-title">填好需求，直接发布</h1>
      <p class="section-copy max-w-3xl">
        选游戏、写需求和价格，一键发布到大厅；打手接单后你去审核打款就行。
      </p>
      <div class="message-info mt-5 !mb-0">{{ escrowHint }}</div>
    </section>

    <!-- 重建 / 续单：按原单预填后的提示横幅 -->
    <div v-if="recycleOrderId" class="message-info">
      <p>已根据订单 #{{ recycleOrderId }} 预填（{{ recycleMode === 'repeat' ? '续单' : '重建' }}），可修改后发布</p>
      <p v-if="repeatDispatchHint" class="mt-1 text-sm leading-5">{{ repeatDispatchHint }}</p>
    </div>

    <!-- 非字段错误（接口失败/上传失败/续单预检失败）仍用顶部内联 banner；
         字段校验改用固定在视口顶部的 ViewportAlert，滚动到哪里都能看见。 -->
    <div v-if="errorMessage" class="message-error">{{ errorMessage }}</div>
    <div v-if="successMessage" class="message-success">{{ successMessage }}</div>
    <ViewportAlert
      :message="fieldAlert?.message || ''"
      :nonce="fieldAlert?.nonce || 0"
      @close="dismissFieldAlert"
    />

    <div v-if="templateMessage" class="message-info">{{ templateMessage }}</div>

    <section class="surface-card flex flex-wrap items-center justify-between gap-3 p-4">
      <div><p class="text-sm font-semibold text-ink-1">订单模板</p><p class="text-xs text-ink-3">保存常用订单字段，附件不会保存</p></div>
      <div class="flex gap-2">
        <button type="button" class="filter-pill" @click="templateSheetOpen = true">选择模板</button>
        <button type="button" class="filter-pill-active" @click="saveTemplateOpen = true">保存为模板</button>
      </div>
    </section>

      <div v-if="templateSheetOpen" class="modal-scrim modal-scrim--sheet" @click.self="templateSheetOpen = false">
      <section class="modal-card modal-sheet mx-auto max-w-lg" role="dialog" aria-modal="true" aria-label="选择订单模板">
        <div class="mb-4 flex items-center justify-between"><h2 class="text-lg font-semibold">选择订单模板</h2><button type="button" class="filter-pill" @click="templateSheetOpen = false">关闭</button></div>
        <p v-if="!templatesStore.hasTemplates" class="text-sm text-ink-3">暂无模板</p>
        <div v-for="template in templatesStore.templates" :key="template.id" class="flex items-center justify-between border-b border-line-1 py-3">
          <button type="button" class="text-left text-sm font-semibold text-primary" @click="applyTemplate(template)">{{ template.name }}</button>
          <button type="button" class="text-xs text-danger" @click="removeTemplate(template)">删除</button>
        </div>
      </section>
    </div>

    <div v-if="saveTemplateOpen" class="modal-scrim" @click.self="saveTemplateOpen = false">
      <section class="modal-card max-w-md" role="dialog" aria-modal="true" aria-label="保存订单模板"><h2 class="text-lg font-semibold">保存订单模板</h2><input v-model="templateName" class="input mt-4" maxlength="50" placeholder="模板名称" @keyup.enter="saveTemplate" /><p v-if="templateMessage" class="mt-2 text-sm text-danger">{{ templateMessage }}</p><div class="mt-5 flex justify-end gap-2"><button type="button" class="filter-pill" @click="saveTemplateOpen = false">取消</button><button type="button" class="btn-primary" @click="saveTemplate">保存</button></div></section>
    </div>

    <section class="surface-card p-6 sm:p-8">
      <div class="grid gap-5 sm:grid-cols-2">
        <div>
          <label class="label" for="create-game">游戏 *</label>
          <select id="create-game" v-model="formData.game_id" class="input" @change="handleGameChange">
            <option :value="null" disabled>请选择游戏</option>
            <option v-for="game in catalogGames" :key="game.id" :value="game.id">{{ game.name }}</option>
          </select>
          <p class="mt-1 text-xs text-ink-3">只能选择管理员上架的游戏</p>
          <!-- 原单游戏已被下架：保留原值但禁止发布，逼用户重新选 -->
          <p v-if="gameOffline" class="mt-1 text-xs font-semibold text-warning">原游戏已下架，请重新选择</p>
        </div>
        <div>
          <label class="label" for="create-service-type">服务类型</label>
          <input id="create-service-type" :value="formData.service_type" type="text" class="input" readonly />
        </div>

        <div class="sm:col-span-2">
          <label class="label" for="create-title">订单标题 <span class="text-danger">*</span></label>
          <input id="create-title" v-model="formData.title" type="text" maxlength="200" class="input" placeholder="例如：三角洲烽火地带上分单" />
        </div>

        <div class="sm:col-span-2">
          <label class="label" for="create-description">需求描述（可选）</label>
          <textarea
            id="create-description"
            v-model="formData.description_raw"
            rows="5"
            class="input resize-none"
            placeholder="例如：王者荣耀，星耀三上王者，希望晚上开打，要求打野位。"
          ></textarea>
        </div>

        <div>
          <label class="label" for="create-price">发单价格 *</label>
          <input id="create-price" v-model="formData.price" type="number" min="1" step="0.01" class="input" placeholder="例如：88" />
        </div>
        <div>
          <label class="label" for="create-max-claims">最大接单人数</label>
          <input
            id="create-max-claims"
            v-model="formData.max_claims"
            type="number"
            min="1"
            max="100"
            step="1"
            class="input"
            placeholder="例如：1"
            :disabled="claimMode === 'designated'"
          />
          <p v-if="claimMode === 'designated'" class="helper-text">指定单固定 1 人接单</p>
        </div>

        <!-- 接单方式：公开 → 全大厅可接；指定 → 仅指定打手可见可接（固定 1 人） -->
        <div class="sm:col-span-2 rounded-tile border border-line-1 p-4">
          <p class="label">接单方式</p>
          <div class="flex flex-wrap gap-2">
            <button
              type="button"
              :class="claimMode === 'public' ? 'filter-pill-active' : 'filter-pill'"
              :aria-pressed="claimMode === 'public'"
              @click="setClaimMode('public')"
            >
              公开接单
            </button>
            <button
              type="button"
              :class="claimMode === 'designated' ? 'filter-pill-active' : 'filter-pill'"
              :aria-pressed="claimMode === 'designated'"
              @click="setClaimMode('designated')"
            >
              指定接单
            </button>
          </div>
          <p class="mt-1 text-xs leading-5 text-ink-3">公开接单：大厅所有打手可见可接；指定接单：只有你指定的打手能看到并接单。</p>
          <template v-if="claimMode === 'designated'">
            <p class="mt-2 text-xs font-semibold leading-5 text-primary">指定单仅 1 人接单，其他打手看不到也接不了</p>
            <div class="mt-3">
              <DesignationPicker v-model="designatedUser" />
            </div>
          </template>
        </div>

        <div>
          <label class="label" for="create-boss-contact">老板ID <span class="text-danger">*</span></label>
          <input id="create-boss-contact" v-model="formData.boss_contact" type="text" class="input" maxlength="64" placeholder="接单后打手可见，用于添加你为好友" />
        </div>
        <div>
          <label class="label" for="create-payout-delay-days">到账时效（不填按默认 {{ DEFAULT_PAYOUT_DELAY_DAYS }} 天）</label>
          <div class="flex items-center gap-2">
            <input id="create-payout-delay-days" v-model="formData.payout_delay_days" type="number" min="0" max="30" step="1" class="input" placeholder="天（0-30）" />
            <span class="text-sm text-ink-3">天</span>
            <input id="create-payout-delay-hours" v-model="formData.payout_delay_hours" type="number" min="0" max="23" step="1" class="input" placeholder="小时（0-23）" />
            <span class="text-sm text-ink-3">小时</span>
          </div>
          <div class="mt-2 flex flex-wrap gap-2">
            <button
              v-for="shortcut in payoutDelayShortcuts"
              :key="shortcut.label"
              type="button"
              class="filter-pill"
              @click="applyPayoutDelayShortcut(shortcut)"
            >
              {{ shortcut.label }}
            </button>
          </div>
        </div>

        <!-- 结单必须上传截图：老板开关，默认开启 -->
        <div class="sm:col-span-2 rounded-tile border border-line-1 p-4">
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div>
              <p class="text-sm font-semibold text-ink-1">结单必须上传完成截图</p>
              <p class="mt-1 text-xs leading-5 text-ink-3">开启后，打手必须先上传至少 1 张完成截图才能提交结单申请，避免误点直接结单。</p>
            </div>
            <button
              type="button"
              :class="formData.require_delivery_image ? 'filter-pill-active' : 'filter-pill'"
              :aria-pressed="formData.require_delivery_image"
              @click="formData.require_delivery_image = !formData.require_delivery_image"
            >
              {{ formData.require_delivery_image ? '已开启' : '未开启' }}
            </button>
          </div>
        </div>

        <div v-if="!individualServiceFeeEnabled" class="sm:col-span-2 rounded-tile border border-line-1 bg-surface-2 p-4 text-sm text-ink-2">
          后台已关闭单独服务费设置，本单按全局服务费收取{{ globalServiceFeeRate > 0 ? `（当前 ${globalServiceFeeRate}%）` : '（当前全局为 0%，不收取）' }}。
        </div>

        <!-- 逐单服务费由后台总开关控制（任何发布者一致） -->
        <div v-if="individualServiceFeeEnabled" class="sm:col-span-2 rounded-tile border border-line-1 p-4">
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div>
              <p class="text-sm font-semibold text-ink-1">本单服务费</p>
              <p class="mt-1 text-xs leading-5 text-ink-3">开启后按全局费率收取；也可为本单自定义费率或关闭。</p>
            </div>
            <button
              type="button"
              :class="formData.service_fee_enabled ? 'filter-pill-active' : 'filter-pill'"
              :aria-pressed="formData.service_fee_enabled"
              @click="formData.service_fee_enabled = !formData.service_fee_enabled"
            >
              {{ formData.service_fee_enabled ? '已开启' : '未开启' }}
            </button>
          </div>
          <p class="mt-2 text-xs leading-5 text-ink-2">
            <template v-if="globalServiceFeeRate > 0">当前全局服务费 {{ globalServiceFeeRate }}%；自定义费率留空时按此收取。</template>
            <template v-else>后台全局服务费为 0%；如需收取，请填写自定义费率。</template>
          </p>
          <div v-if="formData.service_fee_enabled" class="mt-3">
            <label class="label" for="create-service-fee-rate">自定义费率（%，留空 = 按全局）</label>
            <div class="flex flex-wrap items-center gap-2">
              <input id="create-service-fee-rate" v-model="formData.service_fee_rate" type="number" min="0" max="100" step="0.1" class="input max-w-[140px]" placeholder="例如：8" />
              <button v-for="shortcut in serviceFeeShortcuts" :key="shortcut.label" type="button" class="filter-pill" @click="formData.service_fee_rate = shortcut.rate">
                {{ shortcut.label }}
              </button>
            </div>
            <p v-if="serviceFeePreview" class="mt-2 text-xs leading-5 text-ink-2">
              订单金额 {{ formatMoneyFixed(serviceFeePreview.price) }} · 服务费 {{ formatFeeRate(serviceFeePreview.ratePercent) }} -{{ formatMoneyFixed(serviceFeePreview.fee) }} · 打手实际到账 <span class="font-semibold text-price">{{ formatMoneyFixed(serviceFeePreview.net) }}</span>
            </p>
          </div>
        </div>

        <!-- 炸单赔偿金：开关默认关，开启后填写金额（>0） -->
        <div class="sm:col-span-2 rounded-tile border border-line-1 p-4">
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div>
              <p class="text-sm font-semibold text-ink-1">炸单赔偿金</p>
              <p class="mt-1 text-xs leading-5 text-ink-3">打手接单时冻结，订单完结自动返还；炸单可在审核时扣除。</p>
            </div>
            <button
              type="button"
              :class="formData.compensation_enabled ? 'filter-pill-active' : 'filter-pill'"
              :aria-pressed="formData.compensation_enabled"
              @click="formData.compensation_enabled = !formData.compensation_enabled"
            >
              {{ formData.compensation_enabled ? '已开启' : '未开启' }}
            </button>
          </div>
          <div v-if="formData.compensation_enabled" class="mt-3">
            <label class="label" for="create-compensation">赔偿金额</label>
            <input id="create-compensation" v-model="formData.compensation_amount" type="number" min="0.01" step="0.01" class="input" placeholder="例如：50" />
          </div>
        </div>

        <!-- 最低保证金要求：可不设置；设置后低于该保证金余额的打手无法接单（大厅仍可见） -->
        <div class="sm:col-span-2 rounded-tile border border-line-1 p-4">
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div>
              <p class="text-sm font-semibold text-ink-1">最低保证金要求</p>
              <p class="mt-1 text-xs leading-5 text-ink-3">可不设置；设置后低于该保证金余额的打手无法接单（订单仍在大厅可见）</p>
            </div>
            <button
              type="button"
              :class="formData.min_deposit_enabled ? 'filter-pill-active' : 'filter-pill'"
              :aria-pressed="formData.min_deposit_enabled"
              @click="formData.min_deposit_enabled = !formData.min_deposit_enabled"
            >
              {{ formData.min_deposit_enabled ? '已开启' : '未开启' }}
            </button>
          </div>
          <div v-if="formData.min_deposit_enabled" class="mt-3">
            <label class="label" for="create-min-deposit">保证金金额</label>
            <input id="create-min-deposit" v-model="formData.min_deposit_required" type="number" min="1" step="1" class="input" placeholder="例如：1000" />
            <p class="mt-1 text-xs text-ink-3">单位：元；可填写小数，按填写值校验打手保证金余额。</p>
          </div>
        </div>

        <div class="sm:col-span-2">
          <label class="label" for="create-attachments">图片附件（可选）</label>
          <input id="create-attachments" type="file" accept="image/png,image/jpeg,image/webp" multiple class="input min-h-[44px]" @change="formData.attachments = $event.target.files" />
          <p class="mt-1 text-xs text-ink-3">最多5张，支持 PNG、JPEG、WebP，单张不超过10MB。</p>
          <!-- 重建/续单带入的原单图片：走 payload.attachments 直接发布，不再重复上传 -->
          <p v-if="carriedAttachments().length" class="mt-1 text-xs text-ink-2">已带入原单 {{ carriedAttachments().length }} 张图片，可直接发布；重新选择图片会替换它们。</p>
          <p v-if="uploadProgress" class="mt-2 text-sm text-primary">图片上传中：{{ uploadProgress }}</p>
        </div>

        <div class="sm:col-span-2">
          <label class="label" for="create-notes">备注（可选）</label>
          <textarea id="create-notes" v-model="formData.notes" rows="3" class="input resize-none" placeholder="例如：希望晚上 8 点后开打，全程语音沟通。"></textarea>
        </div>
      </div>
    </section>

    <!-- 底部固定操作栏（sticky）：表单区照常滚动，取消/发布永远可见 -->
    <div ref="createActionsBar" class="create-actions-bar">
      <p class="hidden text-xs text-ink-3 sm:block">发布后金额进入托管，打手完结并经你审核后打款</p>
      <div class="flex w-full gap-3 sm:w-auto">
        <button v-if="createdOrderUploadFailed" type="button" class="btn-secondary flex-1 sm:flex-none" @click="router.push({ name: 'order-detail', params: { id: createdOrderId } })">查看已创建订单</button>
        <button v-else type="button" class="btn-secondary flex-1 sm:flex-none" :disabled="isSubmitting" @click="router.push({ name: 'orders' })">取消</button>
        <button type="button" class="btn-primary flex-1 sm:flex-none" :disabled="isSubmitting || !canPublish || createdOrderUploadFailed" @click="publishOrder">
          {{ isSubmitting ? `${submitStage || '正在发布...'}` : (createdOrderUploadFailed ? '订单已创建' : getPublishButtonLabel(formData.service_type)) }}
        </button>
      </div>
    </div>
    </template>
    <section v-else class="hero-panel p-6 sm:p-8">
      <!-- 无发单权限：不渲染表单，避免留下任何可用入口；给出申请或联系管理员路径 -->
      <p class="eyebrow">发布订单</p>
      <h1 class="section-title">暂无发单权限</h1>
      <p class="section-copy max-w-3xl">
        当前账号还没有发单权限，暂时不能发布订单。管理员发单不受此限制；如果你需要发单，可按下方方式开通。
      </p>
      <div class="mt-6 flex flex-wrap items-center gap-3">
        <router-link
          v-if="publishApplyEnabled"
          :to="{ name: 'publish-permission' }"
          class="btn-primary min-h-[44px] !px-5"
        >申请发单权限</router-link>
        <p v-else class="message-warning !my-0 text-sm leading-6">未开启自助申请，请联系管理员开通发单权限。</p>
        <router-link :to="{ name: 'home' }" class="btn-secondary min-h-[44px] !px-5">返回大厅</router-link>
      </div>
    </section>
  </div>
</template>

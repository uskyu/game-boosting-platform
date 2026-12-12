<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import Lightbox from '@/components/Lightbox.vue'
import AfterSaleStatusModal from '@/components/AfterSaleStatusModal.vue'
import BlacklistConfirmModal from '@/components/BlacklistConfirmModal.vue'
import BoosterTagBadge from '@/components/BoosterTagBadge.vue'
import BoosterTagRequiredModal from '@/components/BoosterTagRequiredModal.vue'
import ChatFloatingWindow from '@/components/chat/ChatFloatingWindow.vue'
import OrderDeliverModal from '@/components/OrderDeliverModal.vue'
import OrderTimeline from '@/components/OrderTimeline.vue'
// 带签名 URL 解析与过期重试的图片组件（COS 私有读图片直连对象存储）
import SignedImage from '@/components/SignedImage.vue'
import { useAfterSalesStore } from '@/stores/afterSales'
import { useAuthStore } from '@/stores/auth'
import { useBlacklistStore } from '@/stores/blacklist'
import { useBoosterTagsStore } from '@/stores/boosterTags'
import { useChatStore } from '@/stores/chat'
import { useOrdersStore } from '@/stores/orders'
import { useSiteStore } from '@/stores/site'
import { getGameImage } from '@/data/gameImages'
import api from '@/utils/api'
import { formatDateTime, formatDueCountdown, formatFeeRate, formatMoneyFixed, formatOrderPrice, formatPayoutDelay, formatPrice, formatSettlementDelay, formatShortDate, getAcceptWaitMeta, payoutDelayInfo, serverNow } from '@/utils/display'
import { CANCEL_PENDING_CLAIM_META, getClaimSettlementMeta, getOrderStatusBadgeClass, getOrderStatusLabel, getOrderStatusMeta, getHumanStatusLabel, getHumanStatusSubtitle } from '@/utils/order'
import { measureOrderFlowStage } from '@/utils/orderFlowTiming'

const props = defineProps({
  id: {
    type: [String, Number],
    required: true,
  },
})

const router = useRouter()
const authStore = useAuthStore()
const chatStore = useChatStore()
const ordersStore = useOrdersStore()
const afterSalesStore = useAfterSalesStore()
const blacklistStore = useBlacklistStore()
const boosterTagsStore = useBoosterTagsStore()
const siteStore = useSiteStore()
// 发单/接单权限：管理员不受限；未返回字段时默认放行（兼容旧响应）。
const canPublish = computed(() => authStore.canPublish)
const canAccept = computed(() => authStore.canAccept)
const publishApplyEnabled = computed(() => siteStore.settings.publish_permission_apply_enabled !== false)
// 后台可编辑的「申请平台介入」弹窗提示；空串表示前台不显示。
const interventionNoticeHtml = computed(() => siteStore.settings.intervention_notice_html || '')

const errorMessage = ref('')
const successMessage = ref('')
const actionLoading = ref(false)
// 接单预检在飞锁：静默请求期间按钮不禁用、无反馈，用户连点会打出并发预检，
// 先返回的响应被判 stale，反被误报成"被抢走"。
const claimPreflightLoading = ref(false)
// 预检确认订单已不可见（403/404）后，关闭失败弹窗时重新加载页面进入"已接走"态，
// 避免页面继续渲染大厅缓存里过期的可接订单，诱导用户反复点击。
let claimFailShouldReload = false
const chatLoading = ref(false)
// 悬浮聊天窗：点击订单上的聊天入口后不跳路由，直接在当前订单页浮层对话。
const chatFloatingOpen = ref(false)
const chatFloatingConversationId = ref(null)
// 会话失败就近提示：终态订单后端仍拒绝「新建」会话（403），
// 顶部 errorMessage 离按钮太远，用户只看到按钮闪一下"打开中..."，故在按钮下方同步展示。
const chatError = ref('')
const reviews = ref([])
let detailLoadSeq = 0
let reviewsLoadSeq = 0
const reviewForm = ref({ rating: 5, content: '' })
const editingReview = ref(false)
const confirmSuccess = ref(false)
const showDeliverModal = ref(false)
// 两步抢单：详情页先弹「接手订单」，确认后才调 acceptOrder
const showClaimModal = ref(false)
// 接单失败中央强提醒（复用 modal-scrim/modal-card，保留顶部 errorMessage 的同时弹窗）
const showClaimFailModal = ref(false)
// 接单失败若是「可用余额不够冻结炸单赔付金」，弹窗里补缺口文案并给直达充值的按钮，
// 让用户知道下一步该干什么（很多人看不懂裸的错误文案就来问）。
const claimFailNeedsRecharge = computed(() => (errorMessage.value || '').includes('余额不足以冻结'))
// 每日接单量达限：单独弹窗展示四项权益信息（你的权益/等级/当前接单数/上限），
// 服务端 detail 为 {code:'daily_accept_limit', benefit, level, current, limit}。
const showDailyLimitModal = ref(false)
const dailyLimitInfo = ref(null)

// 接单前未绑定打手标签：服务端兜底也会返回 400 booster_tag_required，
// 两处入口共用同一个绑定弹窗。绑定成功后自动继续原来的接单流程。
const showBoosterTagModal = ref(false)
const boosterTagSelection = ref(null)
const boosterTagModalError = ref('')
const boosterTagModalSaving = ref(false)

// 接单图形验证码（后台「接单需要验证码」开启时由详情响应
// accept_captcha_required 告知）。验证码一次性消费：每次失败/重开弹窗都
// 重新拉取，避免用已作废的 captcha_id 反复提交。
const claimCaptchaId = ref('')
const claimCaptchaCode = ref('')
const claimCaptchaImage = ref('')
const claimCaptchaLoading = ref(false)
const claimCaptchaError = ref('')
let claimCaptchaSeq = 0
const claimCaptchaRequired = computed(() => Boolean(order.value?.accept_captcha_required))
const claimCaptchaReady = computed(
  () => !claimCaptchaRequired.value || (!!claimCaptchaId.value && claimCaptchaCode.value.trim() !== ''),
)

async function refreshAcceptCaptcha({ autoRetry = true } = {}) {
  if (!claimCaptchaRequired.value) {
    clearClaimCaptcha()
    return
  }
  const seq = ++claimCaptchaSeq
  claimCaptchaLoading.value = true
  claimCaptchaError.value = ''
  let retryScheduled = false
  try {
    const orderId = order.value?.id
    if (!orderId) {
      claimCaptchaError.value = '订单信息加载中，请稍后重试'
      return
    }
    // 验证码绑定当前订单：服务端只接受本单的码，脚本预取的码不能跨单复用
    const response = await api.get('/orders/accept-captcha', {
      params: { order_id: orderId },
    })
    if (seq !== claimCaptchaSeq) return
    claimCaptchaId.value = response.data?.captcha_id || ''
    claimCaptchaImage.value = response.data?.image || ''
    if (!claimCaptchaId.value || !claimCaptchaImage.value) {
      claimCaptchaError.value = '验证码获取失败，请点击图片重试'
    }
  } catch (err) {
    if (seq !== claimCaptchaSeq) return
    claimCaptchaId.value = ''
    claimCaptchaImage.value = ''
    // 验证码接口也可能在保证金闸门前返回“还需等待 N 秒”（例如前端倒计时
    // 显示的 0 与服务端时钟相差几百毫秒）。这不是验证码失效，不能只让用户
    // 手动点重试；进入与 accept 400 相同的本地等待态，到点自动重新取码。
    const waitSeconds = parseAcceptWaitSeconds(err?.message || '')
    if (waitSeconds > 0) {
      acceptGateOverrideUntil.value = serverNow() + waitSeconds * 1000
      if (autoRetry) {
        retryScheduled = true
        claimCaptchaError.value = `接单等待中，约 ${waitSeconds} 秒后自动重试`
        setTimeout(() => {
          if (seq === claimCaptchaSeq && claimCaptchaRequired.value) {
            refreshAcceptCaptcha({ autoRetry: false })
          }
        }, waitSeconds * 1000 + 300)
        return
      }
      claimCaptchaError.value = `接单还需等待 ${waitSeconds} 秒，请稍后重试`
      return
    }
    // 429 = 自己短时间开弹窗/刷新太多次被限流（每账号独立额度，与他人无关），
    // 稍等即可恢复，自动退避重试一次，用户不必自己点刷新。
    if (err?.status === 429) {
      const retryAfter = Math.max(
        1,
        Number(err?.original?.response?.data?.detail?.retry_after) || 2,
      )
      if (autoRetry) {
        retryScheduled = true
        claimCaptchaError.value = '操作过于频繁，正在重新加载…'
        setTimeout(() => {
          if (seq === claimCaptchaSeq && claimCaptchaRequired.value) {
            refreshAcceptCaptcha({ autoRetry: false })
          }
        }, retryAfter * 1000)
        return
      }
      claimCaptchaError.value = '操作过于频繁，请点图片重试'
      return
    }
    claimCaptchaError.value = err?.message || '验证码获取失败，请点击图片重试'
  } finally {
    // 已安排自动重试时保持 loading（文案显示"正在重新加载…"），
    // 由重试请求自己收尾；其余情况收掉 loading。
    if (seq === claimCaptchaSeq && !retryScheduled) {
      claimCaptchaLoading.value = false
    }
  }
}

function clearClaimCaptcha() {
  claimCaptchaSeq += 1
  claimCaptchaId.value = ''
  claimCaptchaCode.value = ''
  claimCaptchaImage.value = ''
  claimCaptchaError.value = ''
  claimCaptchaLoading.value = false
}

// 模板里 @click 会把 MouseEvent 作为第一个实参传进来，而
// refreshAcceptCaptcha 的参数是选项对象；这里做一层薄封装避免误当作
// { autoRetry } 解构（否则用户点图刷新时 autoRetry 退化为 undefined）。
function handleRefreshCaptchaClick() {
  refreshAcceptCaptcha()
}

function goRechargeFromFail() {
  showClaimFailModal.value = false
  router.push({ name: 'wallet', query: { recharge: '1' } })
}
// 取消协商（双方直接同意/拒绝，无管理员）：发起弹窗 + 收件方处理状态
const cancelRequestModalOpen = ref(false)
const cancelRequestSubmitting = ref(false)
const cancelRequestError = ref('')
const cancelRequestForm = ref({ claim_id: null, reason: '', compensation_amount: '0' })
const decisionSubmittingId = ref(null)
const decisionError = ref('')
const rejectDraft = ref({ requestId: null, reason: '' })
// 发起争议：正式弹窗替代 window.prompt（移动端 prompt 体验差且样式不统一）
const showDisputeModal = ref(false)
const disputeForm = ref({ reason: '' })
const deletingDeliveryAttachmentIndex = ref(null)
// 灯箱：订单画廊 / 交付附件各自独立索引
const orderLightboxVisible = ref(false)
const orderLightboxIndex = ref(0)
const deliveryLightboxVisible = ref(false)
const deliveryLightboxIndex = ref(0)
const claimPreview = ref([])
const claimPreviewIndex = ref(0)
const claimPreviewVisible = ref(false)

function openClaimPreview(claim, index) {
  claimPreview.value = claim.delivery_attachments || []
  claimPreviewIndex.value = index
  claimPreviewVisible.value = true
}

const order = computed(() => ordersStore.currentOrder)
// 详情页骨架屏只认自己的请求：store 的全局 loading 会被列表刷新/动作请求改写，
// 一旦它被别的请求提前复位，整页会在数据回来前闪成空白或「订单不存在」。
const detailLoading = ref(false)
// 403/404：订单对本用户已不可见（被抢走/下架/名额满）。此时要丢掉大厅缓存
// 预填的陈旧快照，整页切到"已接走"态，而不是留一个还能点的接手按钮。
const detailGone = ref(false)
// 只有「没有任何订单可渲染」时才把 store 错误当成页面级加载失败展示；
// 有内容时局部错误走 errorMessage，别把整页替换掉。
const detailError = computed(() => (order.value ? '' : ordersStore.error || ''))
const currentUser = computed(() => authStore.user)
const isBooster = computed(() => authStore.isBooster)
const isOwner = computed(() => order.value?.user_id === currentUser.value?.id)
const isAssignedBooster = computed(() => order.value?.booster_id === currentUser.value?.id)
const isAdmin = computed(() => authStore.isAdmin)

// ── 指定接单 ──
// 目标本人看到「指定给你」；发布人/管理员看到「指定给 @昵称」；其余可见者只看到「指定单」。
// 昵称缺失时回退用户编号，全程不展示账号信息。
const hasDesignatedBooster = computed(() => order.value?.designated_booster_id != null)
const isDesignatedBooster = computed(() => (
  hasDesignatedBooster.value
  && currentUser.value?.id != null
  && Number(order.value.designated_booster_id) === Number(currentUser.value.id)
))
const designatedBoosterName = computed(() => {
  if (!hasDesignatedBooster.value) return ''
  return order.value?.designated_booster?.username
    || `用户 #${order.value.designated_booster_id}`
})
const designationLabel = computed(() => {
  if (!hasDesignatedBooster.value) return '公开接单'
  if (isDesignatedBooster.value) return '指定给你'
  if ((isOwner.value || isAdmin.value) && designatedBoosterName.value) {
    return `指定给 @${designatedBoosterName.value}`
  }
  return '指定单'
})
const chatTargetUserId = computed(() => {
  if (!order.value || !currentUser.value) {
    return null
  }
  if (isOwner.value) {
    return order.value.booster_id || null
  }
  if (isAssignedBooster.value) {
    return order.value.user_id || null
  }
  // 已报名但不是首抢打手时，历史订单仍可联系发布者
  if (myClaim.value && isBooster.value && !isOwner.value) {
    return order.value.user_id || null
  }
  // 代练在 PENDING 状态下也可以和老板聊（接单前沟通）
  if (isBooster.value && !isOwner.value && order.value.status === 'PENDING') {
    return order.value.user_id || null
  }
  return null
})
// 当前订单 + 当前对方在本地的会话（用于悬浮入口的未读角标；没有则显示 0）。
const orderChatConversation = computed(() => {
  const orderId = Number(order.value?.id)
  const targetId = Number(chatTargetUserId.value)
  if (!Number.isFinite(orderId) || !Number.isFinite(targetId)) {
    return null
  }
  return chatStore.conversations.find((item) => {
    if (Number(item.order_id) !== orderId) return false
    if (Number(item.counterpart_user_id) === targetId) return true
    return (item.participants || []).some(
      (participant) => Number(participant.user_id ?? participant.user?.id) === targetId,
    )
  }) || null
})
// 非发布人没有接单权限时，仍允许打开已有的历史会话（can_accept=false 不能
// 封死售后记录），但不给「新建订单咨询」入口，避免点了必 403。
const canStartChat = computed(() => {
  if (chatTargetUserId.value == null) {
    return false
  }
  if (isOwner.value || canAccept.value) {
    return true
  }
  return Boolean(orderChatConversation.value)
})
const orderChatUnread = computed(() => Math.max(0, Number(orderChatConversation.value?.unread_count || 0)))
const statusMeta = computed(() => getOrderStatusMeta(viewCancelPending.value ? 'CANCELLING' : order.value?.status))
const viewRole = computed(() => isAssignedBooster.value || (isBooster.value && !isOwner.value) ? 'booster' : 'owner')
const humanStatusLabel = computed(() => getHumanStatusLabel(order.value?.status, order.value?.service_type, viewRole.value))
const humanStatusSubtitle = computed(() => {
  // 打手视角有报名单时，副标题按 my_claim.status 描述审核流
  if (myClaim.value && viewRole.value === 'booster' && !isOwner.value) {
    const map = {
      CLAIMED: myClaim.value.delivery_rejection_reason
        ? '交付被驳回，请查看原因并重新上传后提交'
        : '完成后点击「提交结单」提交汇报',
      DELIVERED: myClaim.value.approved_at
        ? `审核已通过，${myClaim.value.settlement_due_at ? `预计 ${formatDateTime(myClaim.value.settlement_due_at)} 自动入账` : '等待自动入账'}`
        : (myClaim.value.settlement_paused
          ? '协商/争议处理中，到账倒计时已暂停'
          : (formatDueCountdown(myClaim.value.settlement_due_at, now.value)
            ? `已提交汇报，还需 ${formatDueCountdown(myClaim.value.settlement_due_at, now.value)} 自动入账钱包`
            : '已提交汇报，等待订单发布人通过审核')),
      SETTLED: '报酬已结算，已计入钱包余额',
    }
    return map[myClaim.value.status] ?? ''
  }
  return getHumanStatusSubtitle(order.value?.status, order.value?.service_type, viewRole.value)
})
const isPending = computed(() => order.value?.status === 'PENDING')
// 发单人是否拉黑了当前查看者：服务端在本来可接的订单上下发标记，并固定
// accept_blocked_reason 文案（不暴露发单人填写的备注）。
const acceptBlocked = computed(() => Boolean(order.value?.accept_blocked))
const acceptBlockedReason = computed(
  () => order.value?.accept_blocked_reason || '你已被该发布人拉黑，无法接此单',
)
// 等待时间尚未由服务端按当前查看者计算（如 WS 新单卡片/详情预填快照）：
// 此时字段缺失不能当成「无需等待」，按钮也不能提前放开。
const acceptWindowPending = computed(() => Boolean(order.value?.accept_window_pending))

// 与订单大厅保持一致：LOCKED 多人订单只要仍有空余名额即可继续接单。
const canAcceptOrder = computed(() => {
  const o = order.value
  if (!o || isOwner.value || hasClaimed.value || acceptBlocked.value) return false
  if (!['PENDING', 'LOCKED'].includes(o.status) || o.claim_status !== 'OPEN') return false
  if (o.is_archived || Number(o.claimed_count) >= Number(o.max_claims)) return false
  if (o.status === 'LOCKED' && Number(o.max_claims) <= 1) return false
  if (!o.deadline) return true
  const deadline = new Date(o.deadline)
  return !Number.isNaN(deadline.getTime()) && deadline.getTime() > serverNow()
})

// ── 抢单倒计时：每秒刷新 now，基于 accept_available_at 求剩余等待秒数 ──
const now = ref(serverNow())
let claimCountdownTimer = null
// 服务端 400「还需等待 N 秒」时前端补一个本地等待截止：进入与 accept_available_at
// 相同的倒计时禁用态，避免用户在闸门期内反复点按钮、反复吃 400（线上失败率 71%）。
// 闸门以服务端为准，这里只是本地节流，归零即自动恢复可点。
const acceptGateOverrideUntil = ref(0)
const acceptGateOverrideSeconds = computed(() => {
  const diff = acceptGateOverrideUntil.value - now.value
  return diff > 0 ? Math.ceil(diff / 1000) : 0
})
const acceptWaitMeta = computed(() => getAcceptWaitMeta(order.value, now.value))
// 取服务端等待（accept_available_at）与本地 400 补时的较大值：任一还在等待都禁用。
const acceptWaitSeconds = computed(
  () => Math.max(acceptWaitMeta.value.remaining, acceptGateOverrideSeconds.value),
)
// 本单要求等待的总秒数（后端按当前用户所在阶梯下发，null=保证金模式关闭）
const acceptRequiredWait = computed(() => acceptWaitMeta.value.total)
const acceptWaitState = computed(() => {
  if (acceptWaitSeconds.value > 0) return 'waiting'
  if (acceptWindowPending.value) return 'pending'
  return acceptWaitMeta.value.state
})
const claimButtonLabel = computed(() => {
  if (hasClaimed.value) return '已接手订单'
  if (claimPreflightLoading.value) return '正在确认…'
  if (acceptWaitSeconds.value > 0) return `接手订单（${acceptWaitSeconds.value} 秒后可接）`
  if (acceptWindowPending.value) return '等待时间加载中…'
  return '接手订单'
})
const claimConfirmLabel = computed(() => {
  if (actionLoading.value) return '接手中…'
  if (acceptWaitSeconds.value > 0) return `接手订单（${acceptWaitSeconds.value} 秒后可接）`
  return '接手订单'
})
// 统计卡只显示已填写的参数：未填服务/区服直接不渲染，节省 UI
const detailStats = computed(() => {
  const o = order.value || {}
  const items = []
  if (o.service_type) items.push({ icon: 'S', label: '服务', value: o.service_type })
  if (o.server) items.push({ icon: 'R', label: '区服', value: o.server })
  items.push({ icon: '$', label: '金额', value: formatOrderPrice(o), valueClass: 'text-price' })
  items.push({ icon: 'T', label: '发布时间', value: formatShortDate(o.created_at) })
  return items
})
const isLocked = computed(() => order.value?.status === 'LOCKED')
const isDelivered = computed(() => order.value?.status === 'DELIVERED')
const isBoostOrder = computed(() => order.value?.service_type === '代练')
const heroStyle = computed(() => {
  const visual = getGameImage(order.value?.game_name)
  // 刮层走主题变量：亮色白纱 / 暗色黑纱，语义文字在两态都可读
  return {
    backgroundImage: visual.hero
      ? `linear-gradient(115deg, var(--scrim-strong) 0%, var(--scrim-mid) 60%, var(--scrim-soft) 100%), url('${visual.hero}')`
      : 'var(--surface-3)',
    backgroundPosition: 'center',
    backgroundSize: 'cover',
  }
})

const deadlineRemaining = computed(() => {
  const d = order.value?.deadline
  if (!d) return ''
  const t = new Date(d)
  if (Number.isNaN(t.getTime())) return formatDateTime(d)
  const diff = t.getTime() - now.value
  if (diff <= 0) return `已截止 ${formatDateTime(d)}`
  const h = Math.floor(diff / 3600000)
  const days = Math.floor(h / 24)
  if (days >= 1) return `剩余 ${days}天${h % 24}小时`
  if (h >= 1) return `剩余 ${h}小时`
  const mins = Math.max(1, Math.floor(diff / 60000))
  return `剩余 ${mins}分钟`
})

const isDeadlineOverdue = computed(() => {
  const d = order.value?.deadline
  if (!d) return false
  const t = new Date(d)
  return !Number.isNaN(t.getTime()) && t.getTime() <= now.value
})

const deliveryAttachments = computed(() => {
  // 优先读自己的报名单（my_claim），老数据回退订单级字段
  const v = myClaim.value?.delivery_attachments ?? order.value?.delivery_attachments
  return Array.isArray(v) ? v : []
})

const deliveryNoteText = computed(() => myClaim.value?.delivery_note ?? order.value?.delivery_note ?? '')

const orderAttachments = computed(() => {
  const v = order.value?.attachments
  return Array.isArray(v) ? v : []
})

// 我的报名单：订单序列化附带 my_claim；老数据回退到报名名单里自己的那条
const myClaim = computed(() => {
  if (order.value?.my_claim) return order.value.my_claim
  if (!order.value || !currentUser.value) return null
  const orderId = Number(order.value.id)
  return ordersStore.claims.find((claim) =>
    (claim?.order_id == null || Number(claim.order_id) === orderId) &&
    Number(claim?.booster_id) === Number(currentUser.value.id)
  ) || null
})

// 名额里已保存的交付图数量：交付弹窗"必须上传截图"门禁用它判断
const myClaimAttachmentsCount = computed(() => {
  const items = myClaim.value?.delivery_attachments
  return Array.isArray(items) ? items.length : 0
})

// 我的报名单是否已提交汇报（DELIVERED/SETTLED）；无报名单时回退订单级 DELIVERED
const isClaimDelivered = computed(() => {
  if (myClaim.value) return ['DELIVERED', 'SETTLED'].includes(myClaim.value.status)
  return isDelivered.value
})

// 一键复制老板ID（接单打手加好友用）
const bossContactCopied = ref(false)
async function copyBossContact() {
  const text = order.value?.boss_contact
  if (!text) return
  try {
    await navigator.clipboard.writeText(text)
  } catch {
    const el = document.createElement('textarea')
    el.value = text
    document.body.appendChild(el)
    el.select()
    document.execCommand('copy')
    document.body.removeChild(el)
  }
  bossContactCopied.value = true
  window.setTimeout(() => { bossContactCopied.value = false }, 2000)
}

// 取消协商挂起中的展示状态（老板 2026-10-07：申请取消后要自动显示「申请取消中」，
// 不能仍显示进行中）。订单级用服务端 cancel_pending 标记 + 本地已加载协商兜底
// （发起申请后不刷新订单也要立刻变色）；名额级只看自己的名额。
const orderCancelPending = computed(() => (
  Boolean(order.value?.cancel_pending) || cancelRequests.value.some(isCancelRequestPending)
))
const myClaimCancelPending = computed(() => {
  if (!myClaim.value) return false
  return cancelRequests.value.some(
    (request) => isCancelRequestPending(request) && Number(request.claim_id) === Number(myClaim.value.id)
  )
})
// 发单员看订单级（任一名额在谈取消），打手看自己的名额
const viewCancelPending = computed(() => (
  isOwner.value ? orderCancelPending.value : myClaimCancelPending.value
))

// 打手自己的状态标签按 my_claim.status 显示
const heroStatusClass = computed(() => {
  if (viewCancelPending.value && ['LOCKED', 'DELIVERED'].includes(order.value?.status)) {
    return getOrderStatusBadgeClass('CANCELLING')
  }
  if (myClaim.value && viewRole.value === 'booster' && !isOwner.value) {
    return getClaimSettlementMeta(myClaim.value, now.value).tagClass
  }
  return getOrderStatusBadgeClass(order.value?.status)
})

const heroStatusLabel = computed(() => {
  if (viewCancelPending.value && ['LOCKED', 'DELIVERED'].includes(order.value?.status)) {
    return getOrderStatusLabel('CANCELLING')
  }
  if (myClaim.value && viewRole.value === 'booster' && !isOwner.value) {
    return getClaimSettlementMeta(myClaim.value, now.value).label
  }
  return humanStatusLabel.value
})

// 已报名：当前用户是接单人（booster_id），或出现在报名名单（claims）里
const hasClaimed = computed(() => {
  if (!order.value || !currentUser.value) {
    return false
  }
  if (isAssignedBooster.value) {
    return true
  }
  const orderId = Number(order.value.id)
  return ordersStore.claims.some((claim) => {
    if (claim?.order_id != null && Number(claim.order_id) !== orderId) return false
    return Number(claim?.booster_id) === Number(currentUser.value.id)
  })
})

// 接手订单弹窗正文用的订单标题（标题缺省时回退游戏名）
const claimSubject = computed(() => {
  if (!order.value) return ''
  return order.value.title || order.value.game_name || '代练订单'
})

// 可提交结束汇报：报名单进行中；老数据回退接单人 + 订单进行中
const canDeliver = computed(() => {
  if (isOwner.value) return false
  if (myClaim.value) return myClaim.value.status === 'CLAIMED'
  return isAssignedBooster.value && isLocked.value
})

const canReview = computed(() => {
  if (!order.value || !currentUser.value) {
    return false
  }
  return order.value.user_id === currentUser.value.id || order.value.booster_id === currentUser.value.id
})

const hasReviewed = computed(() => {
  return reviews.value.some((review) => review.reviewer_id === currentUser.value?.id)
})

function compactSummary() {
  const detail = order.value?.ai_tags?.detail || {}
  const requirements = Array.isArray(detail.requirements) ? detail.requirements.filter(Boolean) : []
  const items = [
    detail.role,
    requirements[0],
    order.value?.description_raw,
  ].filter(Boolean)

  const summary = items[0] || ''
  return summary.length > 36 ? `${summary.slice(0, 36)}...` : summary
}

function attachmentUrl(attachment) {
  return typeof attachment === 'string' ? attachment : attachment?.url || ''
}

function attachmentName(attachment) {
  return typeof attachment === 'string' ? '' : attachment?.name || ''
}

function openOrderLightbox(index) {
  orderLightboxIndex.value = index
  orderLightboxVisible.value = true
}

function openDeliveryLightbox(index) {
  deliveryLightboxIndex.value = index
  deliveryLightboxVisible.value = true
}

// ── 发布人审核（人人可发单模式：交付由发单用户自己审核打款，管理员兜底）──
// 命名避开既有「订单评价」的 reviewForm/submitReview
const ownerClaims = computed(() => ordersStore.claims)
const pendingReviewCount = computed(() => ownerClaims.value.filter((claim) => getClaimSettlementMeta(claim).isPendingReview).length)
const pendingSettlementCount = computed(() => ownerClaims.value.filter((claim) => getClaimSettlementMeta(claim).isPendingSettlement).length)
const showPayoutModal = ref(false)
// 审核固定结账金额（老板 2026-10-12：审核时不能调节结单多少钱，只能固定
// 结账钱）：弹窗不再收集金额/扣除/备注，只按固定净额确认。
const payoutForm = ref({ claimId: null })
const payoutSubmitting = ref(false)
const showRejectionModal = ref(false)
const rejectionForm = ref({ claimId: null, reason: '' })
const rejectionSubmitting = ref(false)
const rejectionError = ref('')

function claimBoosterName(claim) {
  return claim?.booster_nickname || (claim?.booster_id != null ? `用户 #${claim.booster_id}` : '打手')
}

// ── 接单名单快捷拉黑（发单人/管理员）──
// 复用 blacklist store 与 BlacklistConfirmModal，与「我的派单」列表的快捷拉黑
// 保持同一套二次确认文案与提交逻辑。
const showBlacklistConfirm = ref(false)
const blacklistTarget = ref(null)

// 订单概要「打手」卡片上的快捷拉黑：只给发单人（不是管理员代操作），
// 目标固定为该单的 booster；多名额的其余打手仍走下方接单名单逐条操作。
const canBlacklistOrderBooster = computed(() => (
  isOwner.value
  && order.value?.booster_id != null
  && Number(order.value.booster_id) !== Number(currentUser.value?.id)
))

function openBlacklistConfirm(claim) {
  if (!claim?.booster_id || blacklistStore.isBlocked(claim.booster_id)) return
  blacklistTarget.value = {
    userId: Number(claim.booster_id),
    username: claimBoosterName(claim),
  }
  showBlacklistConfirm.value = true
}

function openBlacklistConfirmForOrderBooster() {
  const booster = order.value?.booster
  if (!booster || order.value?.booster_id == null) return
  openBlacklistConfirm({
    booster_id: order.value.booster_id,
    booster_nickname: booster.username,
  })
}

function onBlacklistBlocked(userId) {
  successMessage.value = `已拉黑该打手（用户 #${userId}）；对方仍能看到订单，但不能接单。`
}

// 服务费拆分：后端按有效费率回显（分位四舍五入，与结算同口径）；费率 0 时不展示
// 到账时效是否为「没填 → 默认 3 天」：是则在数值后标注「默认」，让用户分得清
// 「我自己填了 3 天」和「我没填、系统按 3 天算」。
function payoutDelayIsDefault(o) {
  return payoutDelayInfo(o).isDefault
}

const serviceFeeView = computed(() => {
  const fee = Number(order.value?.service_fee_amount ?? 0)
  if (!(fee > 0)) return null
  return {
    rate: formatFeeRate(order.value?.service_fee_rate),
    fee,
    net: Number(order.value?.net_amount ?? 0),
  }
})

function openPayoutModal(claim) {
  payoutForm.value = { claimId: claim.id }
  showPayoutModal.value = true
}

async function submitPayout() {
  if (payoutSubmitting.value || payoutForm.value.claimId == null) {
    return
  }
  payoutSubmitting.value = true
  errorMessage.value = ''
  // 固定结账：不带 amount/deduction/note，服务端按「订单报酬-服务费」的
  // 固定净额结算（非管理员审核服务端同样忽略这些字段，双保险）。
  const payload = { action: 'approve' }
  try {
    const result = await ordersStore.reviewClaim(order.value.id, payoutForm.value.claimId, payload)
    if (result.success) {
      showPayoutModal.value = false
      const approvedClaim = result.data
      if (approvedClaim?.status === 'DELIVERED' && approvedClaim.approved_at) {
        successMessage.value = approvedClaim.settlement_due_at
          ? `已审核通过，预计 ${formatDateTime(approvedClaim.settlement_due_at)} 自动结算`
          : '已审核通过，报酬将自动结算'
      } else {
        successMessage.value = '已审核通过，报酬已结算并计入对方钱包'
      }
      await Promise.all([ordersStore.fetchOrder(order.value.id), ordersStore.fetchClaims(order.value.id)])
    } else {
      errorMessage.value = result.error || '审核失败，请稍后重试'
    }
  } finally {
    // 必须复位：没有 finally 时，任何 await 链上的异常/挂起都会把按钮
    // 永久钉在"提交中..."（叠加防重入 guard，只能刷新页面）。
    payoutSubmitting.value = false
  }
}

function openRejectionModal(claim) {
  rejectionForm.value = { claimId: claim.id, reason: '' }
  rejectionError.value = ''
  showRejectionModal.value = true
}

async function submitRejection() {
  if (rejectionSubmitting.value || rejectionForm.value.claimId == null) return
  const reason = rejectionForm.value.reason.trim()
  if (reason.length < 3) {
    rejectionError.value = '请填写至少 3 个字符的驳回原因'
    return
  }
  rejectionSubmitting.value = true
  rejectionError.value = ''
  try {
    const result = await ordersStore.reviewClaim(
      order.value.id,
      rejectionForm.value.claimId,
      { action: 'reject', reason },
    )
    if (result.success) {
      showRejectionModal.value = false
      successMessage.value = '已驳回交付，打手可按原因重新上传并提交'
      await Promise.all([ordersStore.fetchOrder(order.value.id), ordersStore.fetchClaims(order.value.id)])
    } else {
      rejectionError.value = result.error || '驳回失败，请稍后重试'
    }
  } finally {
    rejectionSubmitting.value = false
  }
}

// 报名名单：发布人/管理员侧用于审核面板（人人可发单模式自审）。
// 打手侧不请求：后端只允许发布人/管理员读名单，打手会稳定 403，
// 而打手的按钮态靠订单响应里的 my_claim / booster_id 就够。
async function loadClaims(orderId = order.value?.id, loadSeq = detailLoadSeq) {
  if (!orderId || !currentUser.value || (!isOwner.value && !isAdmin.value)) {
    return { success: true, skipped: true }
  }
  const result = await ordersStore.fetchClaims(orderId)
  if (loadSeq !== detailLoadSeq || String(props.id) !== String(orderId)) {
    return { ...result, stale: true }
  }
  return result
}

/**
 * 接单前的标签预检：返回 true 表示可以继续接单，false 表示本次接单流程中止
 * （已打开绑定弹窗，或标签接口失败已给出提示）。
 *
 * - 公开标签为空：管理员尚未配置标签，后端允许接单，直接放行且不弹空窗；
 * - 已绑定标签：账号级绑定沿用，直接放行；
 * - 未绑定：打开强制选择弹窗，绑定成功后由确认回调重新进入 openClaimModal。
 * 拉取失败绝不当作「未绑定」放行，否则会走到后端 400 再弹一个空标签弹窗。
 *
 * force=true 用于后端已明确返回 400 booster_tag_required 的兜底入口：
 * 此时本地缓存的「已绑定」可能已过期（例如管理员删除了标签），必须强制刷新。
 */
async function prepareBoosterTagBeforeClaim(force = false) {
  boosterTagModalError.value = ''
  const [publicResult, myResult] = await Promise.all([
    boosterTagsStore.fetchPublicTags(force),
    boosterTagsStore.fetchMyTag(force),
  ])
  if (!publicResult.success) {
    errorMessage.value = publicResult.error || '标签加载失败，请稍后重试'
    showClaimFailModal.value = true
    return false
  }
  if (!myResult.success) {
    errorMessage.value = myResult.error || '当前标签加载失败，请稍后重试'
    showClaimFailModal.value = true
    return false
  }
  if (!boosterTagsStore.publicTags.length) {
    return true
  }
  if (boosterTagsStore.myTag) {
    return true
  }
  boosterTagSelection.value = boosterTagsStore.publicTags[0]?.id ?? null
  boosterTagModalSaving.value = false
  showBoosterTagModal.value = true
  return false
}

async function confirmBoosterTagBinding(tagId) {
  if (boosterTagModalSaving.value) return
  const targetId = tagId ?? boosterTagSelection.value
  if (targetId == null) {
    boosterTagModalError.value = '请选择一个标签后再继续接单'
    return
  }
  boosterTagModalSaving.value = true
  boosterTagModalError.value = ''
  try {
    const result = await boosterTagsStore.saveMyTag(targetId)
    if (!result.success) {
      boosterTagModalError.value = result.error || '标签绑定失败，请稍后重试'
      return
    }
    showBoosterTagModal.value = false
    // 绑定成功后只继续一次：store 已缓存 myTag，openClaimModal 的预检会直接放行，
    // 不会再弹绑定窗；后续验证码弹窗等原流程照常执行。
    await openClaimModal()
  } finally {
    boosterTagModalSaving.value = false
  }
}

async function openClaimModal() {
  if (hasClaimed.value || actionLoading.value || claimPreflightLoading.value || acceptWaitSeconds.value > 0) {
    return
  }
  // 被发单人拉黑、或等待时间尚未由服务端计算时，不进入接单流程；
  // 服务端接单接口的 403/400 仍是最终兜底。
  if (acceptBlocked.value || acceptWindowPending.value) {
    return
  }
  errorMessage.value = ''
  successMessage.value = ''
  // 上一次弹窗残留的验证码一律作废（一次性、可能已被消费）
  clearClaimCaptcha()

  // 未绑定打手标签时先强制选择并绑定；取消或标签接口失败都终止本次接单。
  if (!(await prepareBoosterTagBeforeClaim())) {
    return
  }

  // 接单前拉一次最新快照：详情页停留期间别人可能刚抢走（后端有行锁会确定性
  // 拒绝，但先校验能立刻告知"手慢了"，不必等一个注定失败的往返）。
  // silent 不切全局 loading，避免又把整页打回骨架屏；在飞锁 + 按钮禁用
  // 保证用户拿到的反馈是确定性的，而不是并发预检互相作废后的假失败。
  claimPreflightLoading.value = true
  let fresh = { success: false }
  try {
    fresh = await ordersStore.fetchOrder(order.value.id, { silent: true })
  } catch (err) {
    fresh = { success: false, error: err?.message }
  } finally {
    claimPreflightLoading.value = false
  }
  // stale 只代表本次响应被更新的请求取代（并发刷新/连点），store 里已是最新
  // 快照，继续按最新数据判断即可——绝不能把它当成"被抢走"。
  if (!fresh.success && !fresh.stale) {
    showClaimModal.value = false
    if (fresh.status === 403 || fresh.status === 404) {
      // 单人单被抢走后非参与者就看不到订单了，这时刷新会 403/404；
      // 别把"无权访问此订单"裸丢给用户，说清是被抢走或已下架。
      errorMessage.value = '该单刚刚被其他打手接走或已下架，请返回大厅看其他订单'
      claimFailShouldReload = true
    } else {
      // 超时/断连/服务端异常不等于被抢走：照实说，别让用户以为单没了。
      errorMessage.value = fresh.error || '网络异常，请稍后重试'
    }
    showClaimFailModal.value = true
    return
  }
  // 预检拿到最新快照后重新判断：拉黑可能发生在页面打开之后；等待时间也可能
  // 刚从 pending 补算出来且仍在等待。两种情况都不打开验证码弹窗，改为操作卡提示。
  if (acceptBlocked.value) {
    showClaimModal.value = false
    errorMessage.value = acceptBlockedReason.value
    showClaimFailModal.value = true
    return
  }
  if (acceptWindowPending.value || acceptWaitSeconds.value > 0) {
    showClaimModal.value = false
    errorMessage.value = acceptWaitSeconds.value > 0
      ? `接单还需等待 ${acceptWaitSeconds.value} 秒，倒计时结束后再试`
      : '正在获取接单等待时间，请稍候…'
    return
  }
  if (!canAcceptOrder.value) {
    showClaimModal.value = false
    errorMessage.value = '手慢了，该单刚被其他打手接走或已停止接单，请看其他订单'
    showClaimFailModal.value = true
    return
  }
  showClaimModal.value = true
  // 预检拿到的最新快照决定本单是否需要接单验证码；拉取失败时弹窗内
  // 展示「点击重试」，确认按钮保持禁用，不会带着空验证码提交。
  if (claimCaptchaRequired.value) {
    refreshAcceptCaptcha()
  }
}

// 关闭"接手失败"强提醒：若失败原因是订单已不可见，顺手重载页面进入"已接走"态，
// 让陈旧的接手按钮彻底消失。
function closeClaimFailModal() {
  showClaimFailModal.value = false
  if (claimFailShouldReload) {
    claimFailShouldReload = false
    loadDetail(props.id).catch(() => {})
  }
}

function closeClaimModal() {
  if (actionLoading.value) {
    return
  }
  showClaimModal.value = false
}

// 服务端等待闸门 400 的文案形如「还需等待 5 秒」：解析出剩余秒数，用于本地补一个
// 等待截止（与 accept_available_at 等价的禁用态）。解析不到返回 0。
function parseAcceptWaitSeconds(message) {
  const match = /还需等待\s*(\d+)\s*秒/.exec(String(message || ''))
  if (!match) return 0
  const seconds = Number(match[1])
  return Number.isFinite(seconds) && seconds > 0 ? seconds : 0
}

// 满员/已被抢/已归档：订单已失效，刷新一次详情即可，重试无意义。
function isUnavailableAcceptError(message) {
  return /满员|已被抢|已归档|已下架/.test(String(message || ''))
}

// 每日接单量达限的结构化错误（后端 detail dict）。非该类错误返回 null。
function parseDailyLimitInfo(detail) {
  if (!detail || typeof detail !== 'object') return null
  if (detail.code !== 'daily_accept_limit') return null
  return {
    benefit: String(detail.benefit || '当前档位'),
    level: Number(detail.level) || 0,
    current: Number(detail.current) || 0,
    limit: Number(detail.limit) || 0,
  }
}

function closeDailyLimitModal() {
  showDailyLimitModal.value = false
}

async function handleConfirmClaim() {
  if (actionLoading.value) return
  // 按钮在缺验证码时是禁用态，这里再兜一层，避免键盘回车/程序化触发提交
  if (!claimCaptchaReady.value) {
    errorMessage.value = '请先输入验证码'
    return
  }
  actionLoading.value = true
  errorMessage.value = ''
  successMessage.value = ''
  let acceptSucceeded = false
  try {
    const orderId = order.value.id
    // 接单验证码开启时按后端契约带上 body；关闭时保持旧的无 body 请求
    const acceptPayload = claimCaptchaRequired.value
      ? { captcha_id: claimCaptchaId.value, captcha_code: claimCaptchaCode.value.trim() }
      : undefined
    const result = await measureOrderFlowStage(
      'order_accept',
      'accept_api',
      () => ordersStore.acceptOrder(orderId, acceptPayload),
    )
    if (result.success) {
      acceptSucceeded = true
      showClaimModal.value = false
      clearClaimCaptcha()
      successMessage.value = '已接手订单，开始进行吧'
      // 必须再取详情补齐当前用户的 my_claim 等个性化字段，但不能切整页骨架屏。
      const detailRefresh = await measureOrderFlowStage(
        'order_accept',
        'accept_detail_refresh',
        () => ordersStore.fetchOrder(orderId, { silent: true }),
      )
      if (!detailRefresh.success) {
        successMessage.value = '已接手订单，但订单信息刷新失败；请稍后重试或手动刷新'
      } else {
        await loadClaims()
      }
    } else {
      // 失败（含 409 重复确认）：保留页面顶部错误提示，同时中央强提醒。
      showClaimModal.value = false
      // 后端兜底「先绑定打手标签」：关闭接单弹窗，转到同一个绑定弹窗，
      // 绑定成功后自动继续接单；不弹通用失败弹窗。
      if (result.detail?.code === 'booster_tag_required') {
        clearClaimCaptcha()
        errorMessage.value = ''
        await prepareBoosterTagBeforeClaim(true)
        return
      }
      // 验证码无论因何失败都已被服务端消费（校验成功后才可能落到其他
      // 业务错误），必须换一张；错误码/业务提示仍按原分支展示。
      if (claimCaptchaRequired.value) {
        claimCaptchaCode.value = ''
        refreshAcceptCaptcha()
      }
      errorMessage.value = result.error || '接单失败，请稍后重试'
      const dailyLimit = parseDailyLimitInfo(result.detail)
      if (dailyLimit) {
        // 每日接单量达限：用权益信息弹窗替代通用失败弹窗；订单状态未变，
        // 刷新拿到的还是同一结果，故不重试不刷新。
        dailyLimitInfo.value = dailyLimit
        showDailyLimitModal.value = true
        return
      }
      showClaimFailModal.value = true
      const waitSeconds = parseAcceptWaitSeconds(result.error)
      if (waitSeconds > 0) {
        // 服务端 400「还需等待 N 秒」：进入本地倒计时禁用态并提示，不自动重试
        //（闸门以服务端为准，重试只会继续吃 400）。
        acceptGateOverrideUntil.value = serverNow() + waitSeconds * 1000
      } else if (isUnavailableAcceptError(result.error)) {
        // 满员/已被抢/已归档：订单状态已变，只刷新一次详情，不重试。
        await ordersStore.fetchOrder(orderId, { silent: true })
      } else {
        // 其他失败：刷新详情与名单，避免页面仍显示陈旧的 0/1 与可点的「接手订单」，
        // 用户再点必然再拿同一个错误。
        await Promise.all([
          ordersStore.fetchOrder(orderId, { silent: true }),
          loadClaims(),
        ])
      }
    }
  } catch {
    if (acceptSucceeded) {
      successMessage.value = '已接手订单，但订单信息刷新失败；请稍后重试或手动刷新'
      return
    }
    showClaimModal.value = false
    if (claimCaptchaRequired.value) {
      claimCaptchaCode.value = ''
      refreshAcceptCaptcha()
    }
    errorMessage.value = '接单失败，请稍后重试'
    showClaimFailModal.value = true
  } finally {
    actionLoading.value = false
  }
}

function openDeliverModal() {
  errorMessage.value = ''
  successMessage.value = ''
  showDeliverModal.value = true
}

function onDeliverSuccess() {
  successMessage.value = '汇报已提交，等待订单发布人审核'
  // 刷新报名名单（不切换全局 loading，避免骨架屏闪断）；my_claim 随订单数据更新
  loadClaims()
}

async function handleDeleteDeliveryAttachment(index) {
  if (deletingDeliveryAttachmentIndex.value != null || !Number.isInteger(Number(index))) return
  const attachmentIndex = Number(index)
  if (attachmentIndex < 0 || attachmentIndex >= deliveryAttachments.value.length) return

  deletingDeliveryAttachmentIndex.value = attachmentIndex
  errorMessage.value = ''
  successMessage.value = ''
  try {
    const result = await ordersStore.deleteDeliverAttachment(order.value.id, attachmentIndex)
    if (result.success) {
      successMessage.value = '交付附件已删除'
    } else {
      errorMessage.value = result.error || '删除交付附件失败，请稍后重试'
    }
  } finally {
    deletingDeliveryAttachmentIndex.value = null
  }
}

async function handleConfirm() {
  actionLoading.value = true
  errorMessage.value = ''
  successMessage.value = ''
  const result = await ordersStore.confirmOrder(order.value.id)
  if (result.success) {
    successMessage.value = '已确认完成！'
    confirmSuccess.value = true
    window.setTimeout(() => { confirmSuccess.value = false }, 1500)
    await fetchReviews()
  } else {
    errorMessage.value = result.error
  }
  actionLoading.value = false
}

async function handleDispute() {
  disputeForm.value = { reason: '' }
  showDisputeModal.value = true
}

async function submitDispute() {
  if (actionLoading.value) {
    return
  }
  // 争议原因已改为必填（后端 reason 为必带 query 参数）：按钮禁用只是体验，
  // 这里再挡一次空白输入，避免直接打出 422。
  if (!disputeForm.value.reason.trim()) {
    errorMessage.value = '请填写争议原因'
    return
  }
  actionLoading.value = true
  errorMessage.value = ''
  successMessage.value = ''
  const result = await ordersStore.disputeOrder(order.value.id, disputeForm.value.reason.trim())
  if (result.success) {
    showDisputeModal.value = false
    successMessage.value = '已申请平台介入，平台会尽快处理'
  } else {
    errorMessage.value = result.error
  }
  actionLoading.value = false
}

// ── 取消协商（双方直接同意/拒绝，无管理员）──────────────────────────
// 契约：POST/GET /orders/{id}/cancel-requests、POST .../{request_id}/decision
// 发单员从活跃名额里选一个名额发起；打手只能为自己的名额发起。
// 同意后只取消该名额并按约定金额划转；拒绝后订单/名额状态不变，可重提。
const activeClaims = computed(() => {
  const claims = Array.isArray(ordersStore.claims) ? ordersStore.claims : []
  return claims.filter((claim) => ['CLAIMED', 'DELIVERED'].includes(claim?.status))
})

// 打手自己的进行中名额（打手端发起入口固定用它）
const myNegotiableClaim = computed(() => {
  const claim = myClaim.value
  return claim && ['CLAIMED', 'DELIVERED'].includes(claim.status) ? claim : null
})

const cancelRequests = computed(() => (
  Array.isArray(ordersStore.cancelRequests) ? ordersStore.cancelRequests : []
))

const isCancelRequestPending = (request) => String(request?.status || '').toUpperCase() === 'PENDING'

const isCancelRequestRejected = (request) => String(request?.status || '').toUpperCase() === 'REJECTED'

// 被拒绝后的结果文案：发起方看到"对方拒绝了…"，收件方看到"你已拒绝…"
const cancelRequestRejectedOutcome = (request) => {
  const role = cancelRequestRole(request)
  if (role === 'requester') return '对方拒绝了取消申请'
  if (role === 'recipient') return '你已拒绝该申请'
  return '该申请已被拒绝'
}

// 我方在某条协商里的角色：requester=发起方 / recipient=收件方 / ''=与本人无关
function cancelRequestRole(request) {
  if (!request || !currentUser.value) return ''
  const userId = Number(currentUser.value.id)
  if (Number(request.requester_id) === userId) return 'requester'
  if (Number(request.recipient_id) === userId) return 'recipient'
  return ''
}

// 与本人相关的待处理协商（自己发起的或等自己处理的）
const myPendingCancelRequest = computed(() => (
  cancelRequests.value.find(
    (request) => isCancelRequestPending(request) && cancelRequestRole(request) !== ''
  ) || null
))

// 名额粒度防重：没有任何待处理协商的活跃名额。一个名额在谈时，
// 多打手订单的其他名额仍可继续发起、其他打手继续接单。
const requestableClaims = computed(() => {
  const pendingClaimIds = new Set(
    cancelRequests.value
      .filter((request) => isCancelRequestPending(request))
      .map((request) => Number(request.claim_id))
  )
  return activeClaims.value.filter((claim) => !pendingClaimIds.has(Number(claim.id)))
})

// 打手自己的可协商名额：自己的名额没有待处理协商时才能发起
const myRequestableClaim = computed(() => {
  const claim = myNegotiableClaim.value
  if (!claim) return null
  const hasPending = cancelRequests.value.some(
    (request) => isCancelRequestPending(request) && Number(request.claim_id) === Number(claim.id)
  )
  return hasPending ? null : claim
})

// 本人能否发起：进行中/待确认 + 有可协商名额（按名额防重，不是整单一刀切）
const canInitiateCancelRequest = computed(() => {
  if (!order.value) return false
  if (!['LOCKED', 'DELIVERED'].includes(order.value.status)) return false
  if (isOwner.value) return requestableClaims.value.length > 0
  return Boolean(myRequestableClaim.value)
})

// 取消协商区只对订单参与方展示（发单员 / 有自己的名额的打手）
const canSeeCancelNegotiation = computed(() => (
  Boolean(order.value) && (isOwner.value || Boolean(myClaim.value))
))

const CANCEL_REQUEST_STATUS_META = {
  PENDING: { label: '待处理', tagClass: 'tag !bg-warning-soft !text-warning' },
  APPROVED: { label: '已同意', tagClass: 'tag !bg-success-soft !text-success' },
  REJECTED: { label: '已拒绝', tagClass: 'tag !bg-danger-soft !text-danger' },
  // 管理员另行取消订单时，旧的待处理协商会被关掉
  CANCELLED: { label: '已关闭', tagClass: 'tag !bg-surface-3 !text-ink-2' },
}

function cancelRequestStatusMeta(request) {
  const key = String(request?.status || '').toUpperCase()
  return CANCEL_REQUEST_STATUS_META[key] || {
    label: request?.status || '未知',
    tagClass: 'tag !bg-surface-3 !text-ink-2',
  }
}

function cancelRequestRoleLabel(request) {
  const role = String(request?.requester_role || '').toUpperCase()
  if (role.includes('PUBLISHER') || role === 'OWNER') return '发单员'
  if (role.includes('BOOSTER') || role === 'CLAIMANT') return '打手'
  return request?.requester_role || '发起方'
}

// 发起方是发单员 → 金额是「从该打手处扣除」；发起方是打手 → 是打手自愿赔偿
// （扣除顺序统一为 冻结赔付 → 可用余额 → 保证金，无押金打手也可参与）
const isPublisherCancelRequest = (request) => cancelRequestRoleLabel(request) === '发单员'

// 名额维度的协商状态：该 claim 最新一条（有待处理则优先展示待处理），
// 用于报名名单行上标注，发单员一眼看到哪个名额正在谈取消。
function cancelRequestForClaim(claimId) {
  const rows = cancelRequests.value.filter((request) => Number(request?.claim_id) === Number(claimId))
  if (!rows.length) return null
  return rows.find((request) => isCancelRequestPending(request))
    || rows.reduce((latest, request) => (
      String(request?.created_at || '') > String(latest?.created_at || '') ? request : latest
    ))
}

// 报名名单行的主状态徽标：该名额有取消协商挂起时显「申请取消中」
function claimRowStatusMeta(claim) {
  const request = cancelRequestForClaim(claim.id)
  if (
    request
    && isCancelRequestPending(request)
    && ['CLAIMED', 'DELIVERED'].includes(claim?.status)
  ) {
    return CANCEL_PENDING_CLAIM_META
  }
  return getClaimSettlementMeta(claim, now.value)
}

// 表单作用的名额：发单员取选中项，打手固定为自己的名额
const cancelRequestClaim = computed(() => {
  if (isOwner.value) {
    const selectedId = Number(cancelRequestForm.value.claim_id)
    return requestableClaims.value.find((claim) => Number(claim.id) === selectedId) || null
  }
  return myNegotiableClaim.value
})

// 金额上限：报名名单带了该打手可扣款项（冻结赔付+可用余额+保证金）时才设 max，
// 其余情况交给后端校验。无押金打手也能靠冻结赔付/可用余额参与赔偿。
const cancelRequestMaxAmount = computed(() => {
  const available = Number(cancelRequestClaim.value?.booster_compensation_available)
  if (Number.isFinite(available) && available > 0) return available
  const deposit = Number(cancelRequestClaim.value?.booster_deposit_balance)
  return Number.isFinite(deposit) && deposit > 0 ? deposit : null
})

function openCancelRequestModal() {
  if (actionLoading.value) return
  errorMessage.value = ''
  successMessage.value = ''
  cancelRequestError.value = ''
  cancelRequestForm.value = {
    claim_id: isOwner.value
      ? (requestableClaims.value[0]?.id ?? null)
      : (myRequestableClaim.value?.id ?? myNegotiableClaim.value?.id ?? null),
    reason: '',
    compensation_amount: '0',
  }
  cancelRequestModalOpen.value = true
}

async function submitCancelRequest() {
  if (cancelRequestSubmitting.value) return
  const reason = cancelRequestForm.value.reason.trim()
  if (reason.length < 3) {
    cancelRequestError.value = '取消原因至少 3 个字'
    return
  }
  const claimId = Number(cancelRequestForm.value.claim_id)
  if (!Number.isInteger(claimId) || claimId <= 0) {
    cancelRequestError.value = '请选择要取消的接单名额'
    return
  }
  cancelRequestSubmitting.value = true
  cancelRequestError.value = ''
  errorMessage.value = ''
  successMessage.value = ''
  const result = await ordersStore.createCancelRequest(order.value.id, {
    claim_id: claimId,
    reason,
    compensation_amount: Number(cancelRequestForm.value.compensation_amount) || 0,
  })
  if (result.success) {
    cancelRequestModalOpen.value = false
    successMessage.value = '取消协商已发起，等待对方处理'
    await loadCancelRequests()
  } else {
    // 保证金不足 / 名额状态不允许等：就地改金额或换名额重试
    cancelRequestError.value = result.error || '发起失败，请稍后重试'
  }
  cancelRequestSubmitting.value = false
}

function startRejectCancelRequest(request) {
  rejectDraft.value = { requestId: request.id, reason: '' }
  decisionError.value = ''
}

function cancelRejectDraft() {
  rejectDraft.value = { requestId: null, reason: '' }
}

async function decideCancelRequest(request, action) {
  if (decisionSubmittingId.value) return
  decisionSubmittingId.value = request.id
  decisionError.value = ''
  errorMessage.value = ''
  successMessage.value = ''
  try {
    const payload = { action }
    const note = rejectDraft.value.requestId === request.id ? rejectDraft.value.reason.trim() : ''
    if (action === 'reject' && note) {
      payload.decision_reason = note
    }
    const result = await ordersStore.decideCancelRequest(order.value.id, request.id, payload)
    if (result.success) {
      rejectDraft.value = { requestId: null, reason: '' }
      if (action === 'approve') {
        successMessage.value = '已同意取消，该名额已结束并完成划转'
        // 名额取消会改变订单状态与报名名单：一起刷新。
        // fetchOrder 必须 silent：非静默会把全局 loading 置真，叠加后端广播
        // order_state_changed 触发的静默刷新后请求序号 +1，非静默请求回来时
        // 序号不匹配、loading 永不复位，整页卡死在骨架屏（白屏）。
        await Promise.all([
          ordersStore.fetchOrder(order.value.id, { silent: true }),
          loadClaims(),
          loadCancelRequests(),
        ])
      } else {
        successMessage.value = '已拒绝，订单与名额保持不变'
        await loadCancelRequests()
      }
    } else {
      decisionError.value = result.error || '操作失败，请稍后重试'
    }
  } catch (err) {
    // 兜底：刷新链上任何异常都不能把按钮永久钉在「处理中…」，
    // 且必须给用户可见的原因（decisionError 就地展示在协商记录里）。
    decisionError.value = err?.message || '操作失败，请稍后重试'
  } finally {
    decisionSubmittingId.value = null
  }
}

// 取消协商记录：仅订单参与方（发单员 / 已接单打手）会拉，其他人不打扰后端
async function loadCancelRequests(orderId = order.value?.id, loadSeq = detailLoadSeq) {
  if (!orderId || !currentUser.value || (!isOwner.value && !myClaim.value)) {
    return { success: true, skipped: true }
  }
  const result = await ordersStore.fetchCancelRequests(orderId)
  if (loadSeq !== detailLoadSeq || String(props.id) !== String(orderId)) {
    return { ...result, stale: true }
  }
  return result
}

// 重建 / 续单：带原单 ID 与模式进创建页预填（见 OrderCreate.vue）
function rebuildOrder(orderId) {
  router.push({ path: '/orders/create', query: { recycle: String(orderId), mode: 'rebuild' } })
}

function repeatOrder(orderId) {
  router.push({ path: '/orders/create', query: { recycle: String(orderId), mode: 'repeat' } })
}

async function handleCancel() {
  if (!window.confirm('确定取消这条订单吗？')) {
    return
  }
  actionLoading.value = true
  errorMessage.value = ''
  successMessage.value = ''
  const result = await ordersStore.cancelOrder(order.value.id)
  if (result.success) {
    successMessage.value = '已取消'
  } else {
    errorMessage.value = result.error
  }
  actionLoading.value = false
}

// 建联失败文案：优先使用后端可读 detail（409 已包含可操作提示），
// 没有 detail 时按状态码给出下一步动作，避免只显示“请求失败”。
function resolveChatFailureText(result) {
  if (result?.error) {
    return result.error
  }
  if (result?.status === 409) {
    return '该订单已有其他对话，请到消息中心查看你参与的会话，或联系客服协助处理'
  }
  if (result?.code === 'chat_rate_limited' || result?.status === 429) {
    return '操作过于频繁，请稍后再试'
  }
  if (result?.status === 403) {
    return '当前无法联系对方，请到消息中心查看已有会话或联系客服协助'
  }
  return '打开会话失败，请稍后重试'
}

async function handleStartConversation() {
  // 重入 guard：请求在飞时忽略连点，避免重复创建会话
  if (!chatTargetUserId.value || chatLoading.value) {
    return
  }

  chatLoading.value = true
  errorMessage.value = ''
  chatError.value = ''
  successMessage.value = ''
  const requestedOrderId = order.value?.id
  const requestedTargetId = chatTargetUserId.value
  try {
    const result = await chatStore.startConversation(requestedTargetId, requestedOrderId)
    if (result.success && result.data) {
      // 订单可能已在请求期间切换：不要把旧订单会话的浮窗开到新订单上。
      if (Number(order.value?.id) !== Number(requestedOrderId)) {
        return
      }
      // 订单会话改为在当前页打开悬浮窗，保留订单上下文；需要全屏时点浮窗
      // 头部的“展开”按钮进入消息中心。
      chatFloatingConversationId.value = result.data.id
      chatFloatingOpen.value = true
    } else if (result.success) {
      // stale：会话其实已在服务端创建成功，只是本地会话上下文已切换
      successMessage.value = '会话已创建，请到消息中心查看'
    } else {
      const failureText = resolveChatFailureText(result)
      errorMessage.value = failureText
      chatError.value = failureText
    }
  } catch (err) {
    const failureText = resolveChatFailureText({
      error: err?.message,
      status: err?.status,
      code: err?.code,
    })
    errorMessage.value = failureText
    chatError.value = failureText
  } finally {
    // 任何路径都要复位，否则按钮永久停在"打开中..."
    chatLoading.value = false
  }
}

// 悬浮聊天窗关闭：卸载 ChatPanel 会清空 activeConversationId，之后的新消息
// 会重新进入未读；不把浮窗改成 v-show 隐藏，避免“看起来关了但其实仍在读”。
function closeChatFloating() {
  chatFloatingOpen.value = false
}

// 展开到完整的消息中心详情页；关闭浮窗后再跳，避免两个 ChatPanel 同时挂载。
function expandChatFloating() {
  const conversationId = chatFloatingConversationId.value
  chatFloatingOpen.value = false
  if (conversationId != null) {
    router.push({ name: 'chat-detail', params: { id: conversationId } })
  }
}

// 联系管理员：原 /support AI 客服页已下线，改为直达管理员会话；
// presetMessage 供售后兜底预填案情。loading/错误处理结构照抄 handleStartConversation。
async function handleContactAdmin(options = {}) {
  // 重入 guard：请求在飞时忽略连点，避免重复创建会话
  if (chatLoading.value) {
    return
  }

  chatLoading.value = true
  errorMessage.value = ''
  chatError.value = ''
  successMessage.value = ''
  try {
    const result = await chatStore.startAdminConversation({
      presetMessage: options.presetMessage || '',
    })
    if (result.success && result.data) {
      router.push({ name: 'chat-detail', params: { id: result.data.id } })
    } else if (result.success) {
      // stale：会话其实已在服务端创建成功，只是本地会话上下文已切换
      successMessage.value = '会话已创建，请到消息中心查看'
    } else {
      const failureText = resolveChatFailureText(result)
      errorMessage.value = failureText
      chatError.value = failureText
    }
  } catch (err) {
    const failureText = resolveChatFailureText({
      error: err?.message,
      status: err?.status,
      code: err?.code,
    })
    errorMessage.value = failureText
    chatError.value = failureText
  } finally {
    // 任何路径都要复位，否则按钮永久停在"打开中..."
    chatLoading.value = false
  }
}

// 售后兜底：打手视角且本单有进行中售后时，展示「售后处理中」入口，
// 打开弹窗查看案情并处理（同意退款 / 联系平台协助，弹窗内自行拉取售后数据）。
const showAfterSaleAssist = computed(() => (
  isBooster.value && !isOwner.value && order.value?.after_sale_pending === true
))
// 售后处理中弹窗（打手侧）
const showAfterSaleModal = ref(false)

// 同意退款成功：静默刷新订单详情（after_sale_pending 等标记由接口重算）。
// fetchOrder 必须 silent：非静默会把全局 loading 置真，叠加后端广播
// order_state_changed 触发的静默刷新后请求序号 +1，非静默请求回来时
// 序号不匹配、loading 永不复位，整页卡死在骨架屏（白屏）。
function onAfterSaleAccepted() {
  const orderId = order.value?.id
  if (orderId != null) {
    ordersStore.fetchOrder(orderId, { silent: true }).catch(() => {})
  }
  successMessage.value = '已同意退款，款项已划给老板，售后结案'
}

// ── 老板侧售后入口（原「我的派单」列表卡片迁入，2026-10-18）──────────────
// 一单一裁：已有 APPROVED 售后的订单不能再发起（后端 400），但列表/详情接口
// 只给 after_sale_pending（仅 PENDING），无法区分「从没申请过」与「已裁定过」。
// 这里按需补拉一次该单售后记录（复用既有 GET /orders/{id}/after-sales），
// 避免老板点进申请页、填完表单才被拒。拉不到时按「无已裁定售后」处理，
// 后端那层校验仍是最终权威。
const afterSaleApproved = ref(false)
// 售后处理中弹窗（老板侧）：查看案情 / 撤回售后
const showAfterSaleStatusModal = ref(false)

// 售后申请：已完成或已取消单可发起（路由见 router/index.js afterSaleApply）。
// 已取消但从未被接单的订单不在此处额外拦截：是否能申请由后端判定并以
// 400 提示为准，避免前端规则与后端分成/责任口径不一致。
function goToAfterSaleApply(orderId) {
  router.push({ name: 'afterSaleApply', params: { id: orderId } })
}

async function refreshAfterSaleGate(orderId = order.value?.id) {
  // 非老板、非已完成/已取消没有售后入口；PENDING 与 APPROVED 互斥，进行中时无需再拉
  const status = order.value?.status
  if (!isOwner.value || orderId == null || (status !== 'COMPLETED' && status !== 'CANCELLED')) {
    afterSaleApproved.value = false
    return
  }
  if (order.value?.after_sale_pending) {
    afterSaleApproved.value = false
    return
  }
  const result = await afterSalesStore.fetchOrderAfterSales(orderId)
  // 期间换单/换号：丢弃不属于当前订单的结果
  if (String(order.value?.id) !== String(orderId)) return
  if (!result.success) return
  afterSaleApproved.value = (result.data || []).some((item) => item.status === 'APPROVED')
}

// 撤回成功：售后由 PENDING 转 CLOSED，需同时刷新订单标记与「已裁定」判据
function onAfterSaleWithdrawn() {
  const orderId = order.value?.id
  if (orderId == null) return
  ordersStore.fetchOrder(orderId, { silent: true })
    .then(() => refreshAfterSaleGate(orderId))
    .catch(() => {})
}

async function fetchReviews(orderId = order.value?.id, loadSeq = detailLoadSeq) {
  if (!orderId || order.value?.status !== 'COMPLETED') {
    if (loadSeq === detailLoadSeq && String(props.id) === String(orderId)) {
      reviews.value = []
    }
    return { success: true, skipped: true }
  }

  const requestSeq = ++reviewsLoadSeq
  try {
    const resp = await api.get(`/orders/${orderId}/reviews`)
    if (requestSeq !== reviewsLoadSeq || loadSeq !== detailLoadSeq || String(props.id) !== String(orderId)) {
      return { success: true, stale: true }
    }
    reviews.value = resp.data.items || []
    return { success: true }
  } catch {
    if (requestSeq !== reviewsLoadSeq || loadSeq !== detailLoadSeq || String(props.id) !== String(orderId)) {
      return { success: false, stale: true }
    }
    reviews.value = []
    return { success: false }
  }
}

function startEditReview(review) {
  reviewForm.value = { rating: review.rating, content: review.content || '' }
  editingReview.value = true
}

async function submitReview() {
  errorMessage.value = ''
  successMessage.value = ''
  const isEditing = editingReview.value

  try {
    if (isEditing) {
      await api.put(`/orders/${order.value.id}/reviews`, reviewForm.value)
    } else {
      await api.post(`/orders/${order.value.id}/reviews`, reviewForm.value)
    }
    editingReview.value = false
    reviewForm.value = { rating: 5, content: '' }
    successMessage.value = isEditing ? '评价更新了' : isAssignedBooster.value ? '评价已提交' : '谢谢，你的反馈会帮助更多人找到靠谱的代练'
    await fetchReviews()
  } catch (err) {
    errorMessage.value = err.message || '评价失败'
  }
}

async function loadDetail(orderId) {
  const loadSeq = ++detailLoadSeq
  reviewsLoadSeq += 1
  reviews.value = []
  errorMessage.value = ''
  successMessage.value = ''
  showPayoutModal.value = false
  // 换单先复位「一单一裁」判据：否则上一单的已裁定态会短暂禁用新单的售后按钮
  afterSaleApproved.value = false

  // 命中缓存（详情快照或列表卡片）就先把页面铺满再静默补全：跨境链路上详情
  // 请求要 1-2 秒，整页骨架屏在老板眼里就是「点开一片白」。
  const primed = ordersStore.primeOrderDetail(orderId)
  if (!primed) {
    ordersStore.clearCurrentOrder()
  }
  detailGone.value = false
  detailLoading.value = !primed

  let result
  try {
    result = await ordersStore.fetchOrder(orderId, primed ? { silent: true } : {})
    if (loadSeq !== detailLoadSeq || String(props.id) !== String(orderId) || result.stale) {
      return
    }
    if (!result.success) {
      // 403/404 是权威的"此单对你已不可见"（被抢走/下架/名额满）：丢掉大厅
      // 缓存预填的陈旧快照，整页切到"已接走"态，别留一个还能点的接手按钮。
      if (result.status === 403 || result.status === 404) {
        ordersStore.clearCurrentOrder()
        detailGone.value = true
      }
      return
    }

    await Promise.all([
      fetchReviews(orderId, loadSeq),
      loadClaims(orderId, loadSeq),
    ])
    if (loadSeq !== detailLoadSeq || String(props.id) !== String(orderId)) {
      return
    }
    // 报名名单就绪后再拉协商记录：myClaim 的回退来源此时才可用
    await loadCancelRequests(orderId, loadSeq)
    // 售后「一单一裁」判据：不阻塞首屏（骨架屏不等它），失败按可申请处理，
    // 后端 create 校验仍是最终权威。
    if (loadSeq === detailLoadSeq) {
      refreshAfterSaleGate(orderId).catch(() => {})
    }
  } finally {
    // 只有最新一次加载能收起骨架，避免慢响应把新页面的骨架提前关掉
    if (loadSeq === detailLoadSeq) {
      detailLoading.value = false
    }
  }
}

watch(
  () => props.id,
  (orderId) => {
    // 换单时清掉上一单的本地等待补时，避免把闸门禁用态带到另一张单上。
    acceptGateOverrideUntil.value = 0
    // 换单时关闭上一单的悬浮聊天窗，避免浮窗仍指向旧订单会话。
    chatFloatingOpen.value = false
    loadDetail(orderId).catch(() => {})
  },
  { immediate: true }
)

// 订单状态广播（别人抢单/取消/派单/名额变化）：详情页快照原本只在挂载时
// 拉一次，停留再久也不会更新，用户就会拿着过期数据点「接手订单」然后吃一个
// "订单已被抢走"。这里订阅 WS 事件静默刷新（不切全局 loading，避免整页骨架屏）。
watch(() => chatStore.lastOrderStateChange, (change) => {
  if (!change) return
  if (Number(change.order_id) !== Number(props.id)) return
  if (!order.value) return
  ordersStore.fetchOrder(props.id, { silent: true }).then((result) => {
    if (result.success && !result.stale) {
      loadClaims()
      // 售后结案（管理员裁定 / 打手同意退款）也是订单状态变化：重算一单一裁判据
      refreshAfterSaleGate(props.id).catch(() => {})
    }
  }).catch(() => {})
})

// 手机解锁/切回应用时定时器刚从冻结中恢复：立刻校准时钟基准，别让接单
// 按钮因为 displayTime 落后而多禁用一两秒（禁用条件本身是时间差计算）。
function handleDetailVisibility() {
  if (document.visibilityState === 'visible') {
    now.value = serverNow()
  }
}

onMounted(() => {
  if (!claimCountdownTimer) {
    claimCountdownTimer = window.setInterval(() => {
      now.value = serverNow()
    }, 1000)
  }
  document.addEventListener('visibilitychange', handleDetailVisibility)
  window.addEventListener('focus', handleDetailVisibility)
})

onUnmounted(() => {
  detailLoadSeq += 1
  reviewsLoadSeq += 1
  ordersStore.clearCurrentOrder()
  document.removeEventListener('visibilitychange', handleDetailVisibility)
  window.removeEventListener('focus', handleDetailVisibility)
  if (claimCountdownTimer) {
    window.clearInterval(claimCountdownTimer)
    claimCountdownTimer = null
  }
})
</script>

<template>
  <div class="page-shell od-page space-y-6">
    <div v-if="detailLoading" class="space-y-6" aria-busy="true">
      <div class="skeleton h-44 !rounded-panel"></div>
      <div class="grid gap-6 xl:grid-cols-[1.02fr_0.98fr]">
        <div class="skeleton h-72 !rounded-card"></div>
        <div class="skeleton h-72 !rounded-card"></div>
      </div>
      <!-- 加载期间移动端固定底栏：真实操作栏在下面的 order 分支里，loading 时
           会被一起卸载，手机上就只剩一片（几乎不可见的）骨架屏、没有任何可点
           元素。这里补一条常驻返回底栏，弱网上至少能退回去。 -->
      <div
        class="fixed inset-x-0 z-30 border-t border-line-1 bg-surface p-3 xl:hidden"
        style="bottom: calc(56px + env(safe-area-inset-bottom))"
      >
        <button type="button" class="btn-secondary w-full py-3" @click="router.push({ name: 'orders' })">
          返回列表
        </button>
      </div>
    </div>

    <template v-else-if="order">
      <div v-if="errorMessage" class="message-error">{{ errorMessage }}</div>
      <div v-if="successMessage" class="message-success">{{ successMessage }}</div>

      <section class="hero-panel p-6 sm:p-8 lg:p-10" :style="heroStyle">
        <div class="relative z-10 flex flex-col gap-6 lg:flex-row lg:items-end lg:justify-between">
          <div class="min-w-0 space-y-3">
            <div class="flex flex-wrap items-center gap-3">
              <span class="tag">{{ order.game_name }}</span>
              <span :class="heroStatusClass">{{ heroStatusLabel }}</span>
            </div>
            <p v-if="humanStatusSubtitle" class="mt-1 text-sm text-ink-2">{{ humanStatusSubtitle }}</p>
            <h1 class="section-title break-words">{{ order.title || order.game_name || '代练订单' }}</h1>
            <p v-if="order.intro || compactSummary()" class="break-words text-sm text-ink-2">{{ order.intro || compactSummary() }}</p>
          </div>

          <!-- 统计卡：只显示已填写参数（未填不占位），移动端不再纵向堆叠占屏 -->
          <div class="grid grid-cols-2 gap-3 sm:gap-4">
            <article v-for="item in detailStats" :key="item.label" class="stat-card flex h-16 items-center gap-3 overflow-hidden sm:h-[4.5rem] sm:gap-4">
              <div class="flex h-10 w-10 shrink-0 items-center justify-center rounded-tile border border-line-1 bg-primary-soft text-base font-semibold text-primary sm:h-11 sm:w-11 sm:text-lg">{{ item.icon }}</div>
              <div class="min-w-0 flex-1"><p class="text-xs uppercase tracking-[0.12em] text-ink-3">{{ item.label }}</p><p class="mt-1.5 truncate text-sm font-medium tabular-nums text-ink-1 sm:mt-2" :class="item.valueClass">{{ item.value }}</p></div>
            </article>
          </div>
        </div>
      </section>

            <OrderTimeline :order="order" />

      <section class="surface-card od-key p-6 sm:p-8">
        <h2 class="text-lg font-semibold text-ink-1">关键信息</h2>
        <div class="od-key__grid mt-4">
          <div class="od-key__item od-key__item--price">
            <p class="info-tile__label">金额</p>
            <p class="od-key__price">{{ formatOrderPrice(order) }}</p>
          </div>
          <div v-if="serviceFeeView" class="od-key__item">
            <p class="info-tile__label">服务费 {{ serviceFeeView.rate }}</p>
            <p class="info-tile__value tabular-nums text-warning">-{{ formatMoneyFixed(serviceFeeView.fee) }}</p>
          </div>
          <div v-if="serviceFeeView" class="od-key__item">
            <p class="info-tile__label">实际到账</p>
            <p class="od-key__price">{{ formatMoneyFixed(serviceFeeView.net) }}</p>
          </div>
          <div v-if="order.server" class="od-key__item">
            <p class="info-tile__label">区服</p>
            <p class="info-tile__value break-words">{{ order.server }}</p>
          </div>
          <div v-if="order.deadline" class="od-key__item">
            <p class="info-tile__label">截止</p>
            <p class="od-key__deadline" :class="isDeadlineOverdue ? 'text-danger' : 'text-ink-1'">{{ deadlineRemaining }} &middot; {{ formatDateTime(order.deadline) }}</p>
            <p v-if="isDeadlineOverdue" class="mt-1 text-xs font-semibold text-danger">已截止，请尽快处理</p>
          </div>
          <div v-if="order.compensation_amount" class="od-key__item">
            <p class="info-tile__label">炸单赔偿金</p>
            <p class="info-tile__value tabular-nums text-warning">{{ formatPrice(order.compensation_amount) }}</p>
          </div>
          <!-- 老板 2026-12-11：发单人设了最低保证金要求时明示门槛，
               不达标的打手在详情页就知道接不了（按钮已由 accept_blocked 禁用）。 -->
          <div v-if="Number(order.min_deposit_required || 0) > 0" class="od-key__item">
            <p class="info-tile__label">保证金要求</p>
            <p class="info-tile__value tabular-nums text-warning">需 ≥ {{ formatPrice(order.min_deposit_required) }}</p>
          </div>
          <!-- 到账时效：发布时没填也照样展示默认 3 天（不能 v-if 隐藏，
               否则用户看到的是"这个订单没有到账时间"——老板 2026-10-18 反馈）。 -->
          <div class="od-key__item">
            <p class="info-tile__label">到账时效</p>
            <p class="info-tile__value">
              {{ formatPayoutDelay(order) }}<span v-if="payoutDelayIsDefault(order)" class="text-ink-3">（默认）</span>
            </p>
          </div>
          <!-- 接单方式：公开单可照常显示；指定单明确说明仅该指定用户可见可接 -->
          <div class="od-key__item">
            <p class="info-tile__label">接单方式</p>
            <p v-if="!hasDesignatedBooster" class="info-tile__value">公开接单</p>
            <template v-else>
              <p class="info-tile__value">
                <span class="tag !bg-primary-soft !text-primary">{{ designationLabel }}</span>
              </p>
              <p class="mt-1 text-xs font-semibold text-primary">仅该指定用户可见和可接</p>
            </template>
          </div>
          <div v-if="order.require_delivery_image" class="od-key__item">
            <p class="info-tile__label">结单要求</p>
            <p class="info-tile__value font-semibold text-warning">必须上传完成截图</p>
          </div>
          <div class="od-key__item">
            <p class="info-tile__label">订单号</p>
            <p class="info-tile__value tabular-nums">#{{ order.id }}</p>
          </div>
        </div>

        <!-- 老板ID：接单后（my_claim 存在）才可见，打手据此加老板好友 -->
        <div class="mt-4 info-tile min-w-0" :class="myClaim ? '!border-primary/40' : ''">
          <p class="info-tile__label">老板ID</p>
          <div v-if="order.boss_contact" class="flex flex-wrap items-center gap-3">
            <p class="info-tile__value break-all font-semibold text-ink-1">{{ order.boss_contact }}</p>
            <button
              v-if="myClaim"
              type="button"
              class="btn-secondary shrink-0 !min-h-[32px] !px-3 !py-1 text-xs"
              @click="copyBossContact"
            >{{ bossContactCopied ? '已复制 ✓' : '复制' }}</button>
          </div>
          <p v-else-if="myClaim" class="info-tile__value text-ink-3">发布人未填写老板ID</p>
          <p v-else-if="isOwner" class="info-tile__value text-ink-3">未填写老板ID（打手接单后看不到）</p>
          <p v-else class="info-tile__value text-ink-3">接单后可见，用于添加老板好友</p>
          <p v-if="myClaim && order.boss_contact" class="mt-1 text-xs text-ink-3">接单后请尽快添加老板好友沟通进度</p>
        </div>

        <div v-if="order.description_raw || order.notes || order.user?.username || order.booster" class="mt-6 grid gap-4 sm:grid-cols-2">
          <div v-if="order.description_raw" class="info-tile min-w-0">
            <p class="info-tile__label">需求</p>
            <p class="info-tile__value break-words">{{ order.description_raw }}</p>
          </div>
          <div v-if="order.notes" class="info-tile min-w-0">
            <p class="info-tile__label">备注</p>
            <!-- 备注支持HTML（与公告同一套后端清洗）：老数据纯文本已转义，新数据保留排版 -->
            <div class="info-tile__value rich-note break-words" v-html="order.notes"></div>
          </div>
          <div v-if="order.user?.username" class="info-tile min-w-0">
            <p class="info-tile__label">发单人</p>
            <p class="info-tile__value break-words">{{ order.user.username }}</p>
          </div>
          <div v-if="order.booster" class="info-tile min-w-0">
            <p class="info-tile__label">打手</p>
            <div class="info-tile__value flex flex-wrap items-center gap-3 break-words">
              <router-link
                :to="{ name: 'booster-profile', params: { id: order.booster_id } }"
                class="text-primary underline-offset-4 hover:underline"
              >{{ order.booster.username }}</router-link>
              <BoosterTagBadge v-if="order.booster_tag" :tag="order.booster_tag" />
              <!-- 打手当前保证金余额：仅订单详情接口返回该字段（列表/大厅为 null=未提供），
                   null 时不渲染，避免把"未提供"误显示成 ¥0。 -->
              <span
                v-if="order.booster_deposit_balance != null"
                class="tag !bg-warning-soft !text-warning tabular-nums font-semibold"
              >保证金：{{ formatPrice(order.booster_deposit_balance) }}</span>
              <!-- 快捷拉黑从「我的派单」列表移到订单概要的打手行：发单人在这里就能操作 -->
              <button
                v-if="canBlacklistOrderBooster"
                type="button"
                class="btn-secondary shrink-0 !min-h-[32px] !px-3 !py-1 text-xs"
                :disabled="blacklistStore.isBlocked(order.booster_id)"
                @click.stop="openBlacklistConfirmForOrderBooster"
              >{{ blacklistStore.isBlocked(order.booster_id) ? '已拉黑' : '拉黑' }}</button>
            </div>
          </div>
        </div>
      </section>

      <!-- 取消协商：双方直接同意/拒绝，无管理员介入；按名额维度处理 -->
      <section v-if="canSeeCancelNegotiation" class="surface-card p-6 sm:p-8">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <h2 class="text-lg font-semibold text-ink-1">取消协商</h2>
          <button
            v-if="canInitiateCancelRequest"
            type="button"
            class="btn-secondary !px-4 !py-2"
            :disabled="actionLoading"
            @click="openCancelRequestModal"
          >
            申请取消
          </button>
        </div>
        <p class="mt-1 text-xs text-ink-3">
          双方直接协商：发起方填原因与金额，另一方同意或拒绝。同意后只结束该名额；拒绝后订单与名额状态不变，可修改后重提。
        </p>

        <div v-if="ordersStore.cancelRequestsLoading" class="mt-4 space-y-2" aria-busy="true">
          <div class="skeleton-line h-12 w-full"></div>
        </div>
        <template v-else>
          <div v-for="request in cancelRequests" :key="request.id" class="mt-4 stat-card">
            <div class="flex flex-wrap items-center gap-2">
              <span :class="cancelRequestStatusMeta(request).tagClass">{{ cancelRequestStatusMeta(request).label }}</span>
              <span class="text-sm font-semibold text-ink-1">{{ request.requester_name || `用户 #${request.requester_id}` }}</span>
              <span class="text-xs text-ink-3">{{ cancelRequestRoleLabel(request) }} → {{ request.recipient_name || `用户 #${request.recipient_id}` }}</span>
              <span class="text-xs text-ink-3">· 名额 #{{ request.claim_id }}</span>
            </div>
            <p class="mt-2 text-sm text-ink-2">原因：{{ request.reason }}</p>
            <p class="mt-1 text-sm text-ink-2">
              <template v-if="isPublisherCancelRequest(request)">发单员提议从该打手处扣除赔偿（冻结赔付→余额→保证金）：</template>
              <template v-else>打手愿意从自己处赔偿发单员（冻结赔付→余额→保证金）：</template>
              <span class="font-semibold tabular-nums text-price">{{ formatPrice(request.compensation_amount) }}</span>
            </p>
            <p class="mt-1 text-xs text-ink-3">
              发起于 {{ formatDateTime(request.created_at) }}<template v-if="request.resolved_at"> · 处理于 {{ formatDateTime(request.resolved_at) }}</template>
            </p>
            <p v-if="request.decision_reason" class="mt-1 text-xs text-ink-2">处理意见：{{ request.decision_reason }}</p>
            <!-- 结果文案：拒绝要说清是谁拒绝的，避免只看到一个「已拒绝」标签 -->
            <p v-if="isCancelRequestRejected(request)" class="mt-1 text-sm font-semibold text-danger">
              {{ cancelRequestRejectedOutcome(request) }}，可修改后重新发起。
            </p>

            <!-- 收件方：同意 / 拒绝（拒绝理由选填） -->
            <div v-if="isCancelRequestPending(request) && cancelRequestRole(request) === 'recipient'" class="mt-3 flex flex-wrap items-center gap-2">
              <button
                type="button"
                class="btn-primary !px-4 !py-2"
                :disabled="decisionSubmittingId === request.id"
                @click="decideCancelRequest(request, 'approve')"
              >
                {{ decisionSubmittingId === request.id ? '处理中…' : '同意取消' }}
              </button>
              <button
                type="button"
                class="btn-secondary !px-4 !py-2"
                :disabled="decisionSubmittingId === request.id"
                @click="startRejectCancelRequest(request)"
              >
                拒绝
              </button>
            </div>
            <div v-if="rejectDraft.requestId === request.id" class="mt-2">
              <label class="label" :for="`reject-reason-${request.id}`">拒绝理由（选填）</label>
              <textarea
                :id="`reject-reason-${request.id}`"
                v-model="rejectDraft.reason"
                rows="2"
                maxlength="500"
                class="input resize-none"
                placeholder="可选，告诉对方为什么拒绝"
              ></textarea>
              <div class="mt-2 flex gap-2">
                <button
                  type="button"
                  class="btn-danger !px-4 !py-2"
                  :disabled="decisionSubmittingId === request.id"
                  @click="decideCancelRequest(request, 'reject')"
                >
                  确认拒绝
                </button>
                <button type="button" class="btn-ghost !px-4 !py-2" @click="cancelRejectDraft">再想想</button>
              </div>
            </div>
            <!-- 发起方：等待对方处理 -->
            <p v-if="isCancelRequestPending(request) && cancelRequestRole(request) === 'requester'" class="mt-2 text-xs font-semibold text-warning">
              已发起，等待对方处理…
            </p>
            <p v-if="decisionError && cancelRequestRole(request) === 'recipient'" class="mt-2 text-sm text-danger">{{ decisionError }}</p>
          </div>
          <p v-if="!cancelRequests.length" class="mt-4 text-sm text-ink-3">暂无取消协商记录。</p>
        </template>
      </section>

      <!-- 发布人审核区：打手提交汇报后由发布人审核打款（管理员也可在派单台处理） -->
      <section v-if="isOwner && ownerClaims.length" class="surface-card p-6 sm:p-8">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <h2 class="text-lg font-semibold text-ink-1">接单名单</h2>
          <div class="flex flex-wrap items-center justify-end gap-2 text-xs font-semibold">
            <span v-if="pendingReviewCount" class="rounded-full bg-warning/15 px-3 py-1 text-warning">{{ pendingReviewCount }} 条待审核</span>
            <span v-if="pendingSettlementCount" class="rounded-full bg-info/15 px-3 py-1 text-info">{{ pendingSettlementCount }} 条待自动结算</span>
          </div>
        </div>
        <p class="mt-1 text-xs text-ink-3">未审核的汇报可点「通过审核」；审核通过后按结算时间自动结算。</p>
        <div class="mt-4 space-y-3">
          <div v-for="claim in ownerClaims" :key="claim.id" class="info-tile flex flex-wrap items-center justify-between gap-3">
            <div class="min-w-0">
              <p class="flex flex-wrap items-center gap-1 text-sm font-medium text-ink-1">
                <span class="truncate">{{ claimBoosterName(claim) }}</span>
                <span v-if="claim.is_first" class="text-xs font-semibold text-primary">首抢</span>
                <BoosterTagBadge v-if="claim.booster_tag" :tag="claim.booster_tag" />
              </p>
              <!-- 取消协商待处理摘要：这名额正在谈取消时，一眼看出谁在等谁 -->
              <p
                v-if="cancelRequestForClaim(claim.id)"
                class="mt-0.5 text-xs font-semibold"
                :class="isCancelRequestPending(cancelRequestForClaim(claim.id)) ? 'text-warning' : 'text-ink-2'"
              >
                取消协商{{ cancelRequestStatusMeta(cancelRequestForClaim(claim.id)).label }}<template v-if="isCancelRequestPending(cancelRequestForClaim(claim.id))">：{{ cancelRequestRole(cancelRequestForClaim(claim.id)) === 'recipient' ? '待你处理' : '等待对方处理' }}</template>
              </p>
              <p class="mt-0.5 text-xs text-ink-3">接单时间：{{ formatDateTime(claim.created_at) }}</p>
              <p v-if="claim.delivered_at" class="mt-1 text-xs text-ink-3">提交时间：{{ formatDateTime(claim.delivered_at) }}</p>
              <p v-if="claim.delivery_rejection_reason" class="mt-1 whitespace-pre-wrap break-words text-xs leading-5 text-danger">驳回原因：{{ claim.delivery_rejection_reason }}</p>
              <p v-if="claim.status !== 'CLAIMED'" class="mt-1 whitespace-pre-wrap break-words text-xs leading-5 text-ink-2">汇报：{{ claim.delivery_note || '未填写文字汇报' }}</p>
              <div v-if="claim.status !== 'CLAIMED' && claim.delivery_attachments?.length" class="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-4">
                <button v-for="(image, index) in claim.delivery_attachments" :key="image.url" type="button" class="overflow-hidden rounded-tile border border-line-1" @click="openClaimPreview(claim, index)">
                  <SignedImage :raw-url="image.url" :alt="image.name || '交付截图'" class="h-28 w-full object-cover" />
                  <span class="block px-2 py-1 text-xs text-primary">查看原图 {{ index + 1 }}</span>
                </button>
              </div>
              <p v-else-if="claim.status !== 'CLAIMED'" class="mt-2 text-xs text-ink-3">未提交交付截图</p>
            </div>
            <div class="flex shrink-0 items-center gap-3">
              <!-- 发单人可直接从接单名单拉黑该打手（只影响后续接单，不追溯本单） -->
              <button
                v-if="claim.booster_id"
                type="button"
                class="btn-secondary !min-h-[36px] !px-3"
                :disabled="blacklistStore.isBlocked(claim.booster_id)"
                @click.stop="openBlacklistConfirm(claim)"
              >
                {{ blacklistStore.isBlocked(claim.booster_id) ? '已拉黑' : '拉黑' }}
              </button>
              <div class="text-right">
                <span :class="claimRowStatusMeta(claim).tagClass">
                  {{ claimRowStatusMeta(claim).label }}
                </span>
                <!-- 名额维度的取消协商状态徽标（待处理时主徽标已是「申请取消中」，不再重复） -->
                <span
                  v-if="cancelRequestForClaim(claim.id) && !isCancelRequestPending(cancelRequestForClaim(claim.id))"
                  :class="[cancelRequestStatusMeta(cancelRequestForClaim(claim.id)).tagClass, 'ml-1']"
                >
                  取消协商·{{ cancelRequestStatusMeta(cancelRequestForClaim(claim.id)).label }}
                </span>
                <p v-if="claim.approved_at && claim.settlement_due_at" class="mt-1 text-xs text-ink-3">
                  {{ formatDateTime(claim.settlement_due_at) }} 入账
                  <span v-if="claim.settle_hours_snapshot != null">（{{ formatSettlementDelay(claim.settle_hours_snapshot) }}）</span>
                </p>
              </div>
              <div v-if="claim.status === 'DELIVERED' && !claim.approved_at" class="flex shrink-0 gap-2">
                <button type="button" class="btn-secondary !min-h-[36px] !px-3" @click="openRejectionModal(claim)">驳回重传</button>
                <button type="button" class="btn-primary !min-h-[36px] !px-4" @click="openPayoutModal(claim)">通过审核</button>
              </div>
            </div>
          </div>
        </div>
      </section>

      <!-- 订单画廊：缩略图网格，点击进灯箱（管理/打手皆可查看） -->
      <section v-if="orderAttachments.length" class="surface-card p-6 sm:p-8">
        <h2 class="text-lg font-semibold text-ink-1">订单画廊</h2>
        <div class="mt-4 grid grid-cols-3 gap-3 sm:grid-cols-5">
          <button
            v-for="(att, idx) in orderAttachments"
            :key="attachmentUrl(att) + idx"
            type="button"
            class="group relative overflow-hidden rounded-tile border border-line-1 bg-surface-2"
            @click="openOrderLightbox(idx)"
          >
            <SignedImage :raw-url="attachmentUrl(att)" :alt="attachmentName(att) || '订单图片'" class="h-24 w-full object-cover transition group-hover:opacity-90" />
          </button>
        </div>
      </section>

      <p v-if="!isOwner && myClaim?.status === 'CLAIMED' && myClaim.delivery_rejection_reason" class="message-warning text-sm leading-6">
        交付已被驳回：{{ myClaim.delivery_rejection_reason }}。请重新上传正确的交付截图后再提交。
      </p>

      <section v-if="isClaimDelivered && (deliveryNoteText || deliveryAttachments.length)" class="surface-card p-6 sm:p-8">
        <h2 class="text-lg font-semibold text-ink-1">结束汇报</h2>
        <p v-if="deliveryNoteText" class="mt-3 break-words text-sm leading-6 text-ink-2">{{ deliveryNoteText }}</p>
        <p v-else class="mt-3 text-sm text-ink-3">未填写文字汇报</p>
        <div v-if="deliveryAttachments.length" class="mt-4 grid grid-cols-3 gap-3 sm:grid-cols-5">
          <button
            v-for="(att, idx) in deliveryAttachments"
            :key="att.url + idx"
            type="button"
            class="group relative overflow-hidden rounded-tile border border-line-1 bg-surface-2"
            @click="openDeliveryLightbox(idx)"
          >
            <SignedImage :raw-url="att.url" :alt="att.name || '结束汇报截图'" class="h-24 w-full object-cover transition group-hover:opacity-90" />
          </button>
        </div>
        <p v-if="myClaim?.status === 'DELIVERED' && !isOwner" class="message-info mt-4 text-xs leading-6">
          <template v-if="myClaim.approved_at">
            订单发布人已审核通过。<span v-if="myClaim.settlement_due_at">预计 {{ formatDateTime(myClaim.settlement_due_at) }} 自动入账<span v-if="myClaim.settle_hours_snapshot === 0">（立即）</span>。</span>
          </template>
          <template v-else>
            已提交结束汇报，等待订单发布人通过审核，通过后报酬会计入余额。
          </template>
        </p>
        <p v-if="isDelivered && isOwner" class="message-warning mt-4 text-xs leading-6">
          打手已提交结单，请核实汇报与结果。如有问题可申请平台介入。
        </p>
      </section>

      <div class="grid gap-6 xl:grid-cols-[1.02fr_0.98fr] xl:items-start">
        <section class="space-y-6">
          <article class="surface-card p-6 sm:p-8">
            <h2 class="text-lg font-semibold text-ink-1">说明</h2>
            <p v-if="isLocked && isBoostOrder && isOwner" class="message-warning mt-4 text-xs leading-6">
              打手正在进行你的订单，请耐心等待，有疑问可随时联系打手。
            </p>
            <p class="mt-4 text-sm leading-6 text-ink-2">如有疑问可联系对方沟通，或对进行中/待确认订单申请平台介入。</p>
            <button
              v-if="canStartChat"
              class="btn-secondary mt-4 w-full py-2.5"
              :disabled="chatLoading"
              @click="handleStartConversation"
            >
              {{ chatLoading ? '打开中...' : (isOwner ? '联系打手' : '联系老板') }}
            </button>
            <p v-if="chatError" class="message-error mt-2 text-xs">{{ chatError }}</p>
          </article>
        </section>

        <aside class="od-ops surface-card p-6 sm:p-8 xl:sticky xl:top-28">
          <div class="od-ops__head flex items-center justify-between gap-4">
            <h2 class="text-lg font-semibold text-ink-1">操作</h2>
            <span class="chat-status-pill shrink-0">{{ statusMeta.label }}</span>
          </div>

          <!-- 桌面竖排；<xl 压缩为单行操作栏：返回列表 | 联系 | 主操作 -->
          <div class="od-ops__body mt-6 flex flex-col gap-3">
            <!-- 被发单人拉黑：订单仍可查看，但接单入口不可用（服务端 403 兜底） -->
            <p
              v-if="isBooster && !isOwner && acceptBlocked"
              class="message-warning od-ops__notice text-xs leading-6"
            >
              {{ acceptBlockedReason }}
              <span class="mt-1 block font-normal text-ink-2">订单仍可查看，已接订单不受影响。</span>
            </p>

            <!-- 抢单等待状态仅影响展示，按钮禁用条件仍由剩余秒数和服务端共同决定。
                 pending（等待时间未计算）不能被当成「无需等待」。 -->
            <div
              v-if="isBooster && canAccept && canAcceptOrder"
              :class="[acceptWaitState === 'waiting' ? 'message-warning' : 'message-info', 'od-ops__notice', 'text-xs leading-6']"
            >
              <template v-if="acceptWaitState === 'waiting'">
                接单等待中：<template v-if="acceptRequiredWait > 0">配置等待 {{ acceptRequiredWait }} 秒，</template>当前还剩 {{ acceptWaitSeconds }} 秒，倒计时结束后即可接单。
              </template>
              <template v-else-if="acceptWaitState === 'ready'">
                接单等待已结束：配置等待 {{ acceptRequiredWait }} 秒，当前可立即接单。
              </template>
              <template v-else-if="acceptWaitState === 'pending'">
                正在获取接单等待时间…
              </template>
              <template v-else>
                接单无需等待：当前可立即接单。
              </template>
            </div>

            <!-- 接单权限未开通：不展示可点的接单按钮，后端 403 仍是最终兜底 -->
            <p
              v-if="isBooster && !canAccept && (canAcceptOrder || (order.status === 'PENDING' && !isOwner && hasClaimed))"
              class="message-warning od-ops__notice text-xs leading-6"
            >
              接单权限未开通，请联系管理员开通后刷新页面。
            </p>

            <button
              v-if="isBooster && canAccept && (canAcceptOrder || (order.status === 'PENDING' && !isOwner && hasClaimed))"
              class="od-ops__primary btn-primary w-full py-3"
              :disabled="actionLoading || claimPreflightLoading || hasClaimed || acceptWaitSeconds > 0 || acceptWindowPending || detailLoading || acceptBlocked"
              @click="openClaimModal"
            >
              {{ claimButtonLabel }}
            </button>

            <button
              v-if="isBooster && order.status === 'LOCKED' && hasClaimed && !isAssignedBooster && !myClaim"
              type="button"
              class="od-ops__chip btn-secondary w-full py-3"
              disabled
            >
              已接手订单 · 排队中
            </button>

            <button
              v-if="canDeliver"
              class="od-ops__primary btn-success w-full py-3"
              :disabled="actionLoading"
              @click="openDeliverModal"
            >
              提交结单
            </button>

            <button
              v-if="myClaim?.status === 'DELIVERED'"
              type="button"
              class="od-ops__chip btn-secondary w-full py-3"
              disabled
            >
              {{ getClaimSettlementMeta(myClaim, now.value).label }}
            </button>

            <button
              v-if="!myClaim && isAssignedBooster && order.status === 'DELIVERED'"
              type="button"
              class="od-ops__chip btn-secondary w-full py-3"
              disabled
            >
              已结束 · 待老板确认
            </button>

            <button
              v-if="isOwner && order.status === 'DELIVERED'"
              class="od-ops__primary btn-success w-full py-3"
              :class="{ 'btn-confirm-success': confirmSuccess }"
              :disabled="actionLoading"
              @click="handleConfirm"
            >
              确认完成
            </button>

            <!-- 申请取消（原协商取消）：双方直接谈，无管理员介入；名额/我方名额在弹窗里选 -->
            <button
              v-if="canInitiateCancelRequest"
              class="od-ops__chip btn-danger w-full py-3"
              :disabled="actionLoading"
              @click="openCancelRequestModal"
            >
              申请取消
            </button>

            <!-- 申请平台介入：原「发起争议」，老板 2026-10-05 要求改中性样式与名称 -->
            <button
              v-if="(isOwner || isAssignedBooster) && ['LOCKED', 'DELIVERED'].includes(order.status)"
              class="od-ops__chip btn-secondary w-full py-3"
              :disabled="actionLoading"
              @click="handleDispute"
            >
              申请平台介入
            </button>

            <!-- 售后兜底：暂时联系不上发单人时，打开售后弹窗（同意退款 / 联系平台协助）。
                 文案不带「联系平台协助」：点击后是开面板而非直接起会话，避免误导 -->
            <button
              v-if="showAfterSaleAssist"
              type="button"
              class="od-ops__chip btn-secondary w-full py-3"
              @click="showAfterSaleModal = true"
            >
              售后处理中·查看详情
            </button>

            <!-- 有待处理的取消协同时，提示进详情区处理（同意/拒绝） -->
            <span
              v-if="myPendingCancelRequest"
              class="tag !bg-warning-soft !text-warning"
            >
              取消协商{{ cancelRequestRole(myPendingCancelRequest) === 'recipient' ? '待你处理' : '进行中' }}
            </span>

            <button
              v-if="isOwner && order.status === 'PENDING'"
              class="od-ops__primary btn-danger w-full py-3"
              :disabled="actionLoading"
              @click="handleCancel"
            >
              取消订单
            </button>

            <!-- 售后（原「我的派单」列表卡片迁入，老板 2026-10-18 要求放到「重建订单」
                 上方）：老板对已完成或已取消单可发起；进行中售后改开状态弹窗（可查看案情
                 并撤回），此时保持可点、只降不透明度——禁用就没法撤诉了；
                 已裁定通过（一单一裁）时禁用，避免填完表单才被后端 400 拒。 -->
            <button
              v-if="isOwner && (order.status === 'COMPLETED' || order.status === 'CANCELLED')"
              type="button"
              class="od-ops__chip btn-danger w-full py-3"
              :class="order.after_sale_pending ? 'opacity-60' : ''"
              :disabled="afterSaleApproved"
              @click="order.after_sale_pending ? (showAfterSaleStatusModal = true) : goToAfterSaleApply(order.id)"
            >
              {{ afterSaleApproved ? '售后已处理' : (order.after_sale_pending ? '售后处理中' : '售后') }}
            </button>

            <!-- 重建 / 续单：老板要求所有订单都可操作（不限状态，打手交全部单/
                 进行中单争议无回应时先派再谈），带原单进创建页预填 -->
            <button
              v-if="isOwner && canPublish"
              class="od-ops__chip btn-secondary w-full py-3"
              @click="rebuildOrder(order.id)"
            >
              重建订单
            </button>

            <button
              v-if="isOwner && canPublish"
              class="od-ops__chip btn-secondary w-full py-3"
              @click="repeatOrder(order.id)"
            >
              续单
            </button>

            <!-- 无发单权限：隐藏重建/续单，改为申请引导，不留下跳 /orders/create 的入口 -->
            <router-link
              v-if="isOwner && !canPublish && publishApplyEnabled"
              :to="{ name: 'publish-permission' }"
              class="od-ops__chip btn-secondary w-full py-3 text-center"
            >
              申请发单权限
            </router-link>
            <p
              v-else-if="isOwner && !canPublish"
              class="message-warning od-ops__notice text-xs leading-6"
            >
              发单权限未开通，请联系管理员开通。
            </p>

            <!-- 争议状态：管理员跳转派单台，争议双方联系管理员 -->
            <template v-if="order.status === 'DISPUTED'">
              <p v-if="isAdmin" class="message-warning text-xs leading-6">
                该订单有争议，请前往派单台处理。
              </p>
              <button
                v-if="isAdmin"
                type="button"
                class="od-ops__primary btn-primary w-full py-3"
                @click="router.push({ name: 'admin-dispatch-detail', params: { id: order.id } })"
              >
                前往派单台处理
              </button>
              <button
                v-else-if="isOwner || isAssignedBooster"
                type="button"
                class="btn-secondary w-full py-3"
                :disabled="chatLoading"
                @click="handleContactAdmin()"
              >
                {{ chatLoading ? '打开中...' : '联系管理员' }}
              </button>
            </template>

            <button class="od-ops__back btn-secondary w-full py-3" @click="router.push({ name: 'orders' })">返回列表</button>
          </div>
        </aside>
      </div>

      <section v-if="order.status === 'COMPLETED'" class="surface-card space-y-4 p-6 sm:p-8">
        <h3 class="section-title !text-2xl">{{ isAssignedBooster ? '给老板留个评价' : '说说这次体验' }}</h3>

        <div v-for="review in reviews" :key="review.id" class="stat-card">
          <div class="flex items-center justify-between gap-3">
            <span class="text-sm text-ink-2">{{ review.reviewer?.username }}</span>
            <span class="text-warning">{{ '★'.repeat(review.rating) }}{{ '☆'.repeat(5 - review.rating) }}</span>
          </div>
          <p v-if="review.content" class="mt-2 text-sm text-ink-2">{{ review.content }}</p>
          <button
            v-if="review.reviewer_id === currentUser?.id"
            type="button"
            class="btn-ghost mt-2 !px-3 !py-1 !text-xs"
            @click="startEditReview(review)"
          >
            修改
          </button>
        </div>

        <div v-if="(canReview && !hasReviewed) || editingReview" class="stat-card space-y-3">
          <p class="info-tile__label">
            {{ editingReview ? '修改评价' : '写评价' }}
          </p>
          <div class="flex gap-1">
            <button
              v-for="star in 5"
              :key="star"
              type="button"
              class="text-2xl transition-transform duration-150 hover:scale-110"
              :class="star <= reviewForm.rating ? 'text-warning' : 'text-ink-3'"
              @click="reviewForm.rating = star"
            >
              ★
            </button>
          </div>
          <textarea
            v-model="reviewForm.content"
            class="input resize-none"
            :placeholder="isAssignedBooster ? '老板好配合吗？沟通顺畅吗？' : '打法怎么样？服务态度好不好？达到你的预期了吗？'"
          ></textarea>
          <div class="flex gap-2">
            <button type="button" class="btn-primary !px-4 !py-2" @click="submitReview">
              {{ editingReview ? '保存修改' : '说说这次体验' }}
            </button>
            <button v-if="editingReview" type="button" class="btn-ghost !px-4 !py-2" @click="editingReview = false">
              取消
            </button>
          </div>
        </div>
      </section>
    </template>

    <!-- 拉取 403/404：该订单对本用户已不可见（被其他打手接走/下架/名额满）。
         必须丢掉陈旧快照，明确引导回大厅，而不是留一个点了必失败的接手按钮。 -->
    <section v-else-if="detailGone" class="empty-state">
      <div class="empty-state__icon" aria-hidden="true">⏳</div>
      <h2 class="empty-state__title">该单已被接走或已下架</h2>
      <p class="empty-state__copy">这条订单刚刚被其他打手接走或已停止接单，看看大厅里的其他订单吧。</p>
      <button type="button" class="btn-secondary mt-4 !px-5 !py-2.5" @click="router.push({ name: 'orders' })">
        返回大厅
      </button>
    </section>

    <!-- 拉取失败（多为跨境链路抖动）不能笼统说「订单不存在」：订单还在，
         只是没拿到。给出真实原因和重试入口，避免老板以为订单被删了。 -->
    <section v-else-if="detailError" class="empty-state">
      <div class="empty-state__icon" aria-hidden="true">⚠️</div>
      <h2 class="empty-state__title">订单加载失败</h2>
      <p class="empty-state__copy">{{ detailError }}</p>
      <button type="button" class="btn-secondary mt-4 !px-5 !py-2.5" @click="loadDetail(props.id)">
        重新加载
      </button>
    </section>

    <section v-else class="empty-state">
      <div class="empty-state__icon" aria-hidden="true">🔍</div>
      <h2 class="empty-state__title">订单不存在</h2>
      <p class="empty-state__copy">这条订单可能已被删除，或没有访问权限。</p>
    </section>

    <!-- 弹窗/灯箱挂在页面根节点：loading 骨架屏切换会卸载子组件并丢弃其关闭事件 -->
    <template v-if="order">
      <BlacklistConfirmModal
        v-model="showBlacklistConfirm"
        :user-id="blacklistTarget?.userId"
        :username="blacklistTarget?.username || ''"
        @blocked="onBlacklistBlocked"
      />

      <OrderDeliverModal
        v-model="showDeliverModal"
        :order-id="order.id"
        :require-delivery-image="!!order?.require_delivery_image"
        :attached-count="myClaimAttachmentsCount"
        :existing-attachments="myClaim?.delivery_attachments || []"
        @success="onDeliverSuccess"
        @delete-existing="handleDeleteDeliveryAttachment"
      />

      <!-- 接单前未绑定打手标签：强制选择并在账号级绑定，成功后自动继续接单 -->
      <BoosterTagRequiredModal
        v-model="showBoosterTagModal"
        :tags="boosterTagsStore.publicTags"
        :saving="boosterTagModalSaving"
        :error="boosterTagModalError"
        @confirm="confirmBoosterTagBinding"
      />

      <!-- 两步确认：详情页先弹「接手订单」，确认后订单进入进行中 -->
      <teleport to="body">
        <div v-if="showClaimModal" class="modal-scrim" @click.self="closeClaimModal">
          <div class="modal-card" role="dialog" aria-modal="true" aria-label="接手订单">
            <h3 class="text-lg font-semibold text-ink-1">接手订单</h3>
            <p class="mt-3 text-sm leading-6 text-ink-2">
              即将接手订单「{{ claimSubject }}」，报酬
              <span class="font-semibold tabular-nums text-price">{{ formatOrderPrice(order) }}</span>
              ，接手后开始进行，完成后点击「提交结单」提交汇报。
            </p>
            <!-- 接单验证码（样式与注册页一致）：点击图片刷新；拉取失败时
                 显示重试文案，确认按钮因缺少 captcha_id 保持禁用。 -->
            <div v-if="claimCaptchaRequired" class="mt-4 min-w-0">
              <label for="claim-captcha" class="label">验证码</label>
              <div class="flex min-w-0 items-stretch gap-3">
                <input
                  id="claim-captcha"
                  v-model="claimCaptchaCode"
                  type="text"
                  class="input min-w-0 flex-1"
                  placeholder="输入图中字符"
                  maxlength="6"
                  autocomplete="one-time-code"
                />
                <button
                  type="button"
                  title="点击刷新"
                  :disabled="claimCaptchaLoading"
                  class="flex h-11 w-28 shrink-0 items-center justify-center overflow-hidden rounded-field border border-line-1 bg-surface-2 text-xs text-ink-2 transition-opacity hover:opacity-80 disabled:opacity-60"
                  @click="handleRefreshCaptchaClick"
                >
                  <img
                    v-if="claimCaptchaImage"
                    :src="claimCaptchaImage"
                    alt="验证码"
                    title="点击刷新"
                    class="h-full w-full object-cover"
                  />
                  <span v-else>{{ claimCaptchaLoading ? '加载中…' : '点击重试' }}</span>
                </button>
              </div>
              <p v-if="claimCaptchaError" class="helper-text !text-danger">
                {{ claimCaptchaError }}
              </p>
            </div>
            <div class="mt-6 flex gap-3">
              <button type="button" class="btn-secondary flex-1" :disabled="actionLoading" @click="closeClaimModal">取消</button>
              <button type="button" class="btn-primary flex-1" :disabled="actionLoading || acceptWaitSeconds > 0 || !claimCaptchaReady" @click="handleConfirmClaim">
                {{ claimConfirmLabel }}
              </button>
            </div>
          </div>
        </div>
      </teleport>

      <!-- 接单失败中央强提醒：复用 modal-scrim/modal-card，顶部 errorMessage 同步保留 -->
      <teleport to="body">
        <div v-if="showClaimFailModal" class="modal-scrim" @click.self="closeClaimFailModal">
          <div class="modal-card" role="alertdialog" aria-modal="true" aria-label="接手失败">
            <h3 class="text-lg font-semibold text-ink-1">接手失败</h3>
            <p class="mt-3 text-sm leading-6 text-ink-2">{{ errorMessage || '接手失败，请稍后重试' }}</p>
            <p v-if="claimFailNeedsRecharge" class="mt-2 text-sm font-semibold leading-6 text-warning">
              【需钱包有 {{ formatPrice(order?.compensation_amount) }} 余额才可接手订单】
            </p>
            <div class="mt-6 flex gap-3">
              <button v-if="claimFailNeedsRecharge" type="button" class="btn-secondary flex-1" @click="closeClaimFailModal">知道了</button>
              <button v-if="claimFailNeedsRecharge" type="button" class="btn-primary flex-1" @click="goRechargeFromFail">去充值</button>
              <button v-else type="button" class="btn-primary flex-1" @click="closeClaimFailModal">知道了</button>
            </div>
          </div>
        </div>
      </teleport>

      <!-- 每日接单量达限：展示当前权益与用量，告知每日 12 点刷新 -->
      <teleport to="body">
        <div v-if="showDailyLimitModal" class="modal-scrim" @click.self="closeDailyLimitModal">
          <div class="modal-card" role="alertdialog" aria-modal="true" aria-label="接单量已达上限">
            <h3 class="text-lg font-semibold text-ink-1">今日接单量已达上限</h3>
            <p class="mt-3 text-sm leading-6 text-ink-2">
              您当前权益等级的每日接单量已用完，每日 0:00 刷新后即可继续接单。
            </p>
            <p class="mt-2 text-sm leading-6 text-ink-2">
              如需提升每日接单量，可前往
              <router-link :to="{ name: 'deposit' }" class="font-medium text-primary underline-offset-4 hover:underline">
                我的 → 保证金权益
              </router-link>
              查看并提升。
            </p>
            <dl class="mt-4 space-y-2 rounded-xl bg-surface-2 p-4 text-sm">
              <div class="flex items-center justify-between gap-3">
                <dt class="text-ink-2">你的权益</dt>
                <dd class="font-semibold text-ink-1">{{ dailyLimitInfo?.benefit }}</dd>
              </div>
              <div class="flex items-center justify-between gap-3">
                <dt class="text-ink-2">你的权益等级</dt>
                <dd class="font-semibold tabular-nums text-ink-1">第 {{ dailyLimitInfo?.level }} 档</dd>
              </div>
              <div class="flex items-center justify-between gap-3">
                <dt class="text-ink-2">你当前接单数</dt>
                <dd class="font-semibold tabular-nums text-ink-1">{{ dailyLimitInfo?.current }} 单</dd>
              </div>
              <div class="flex items-center justify-between gap-3">
                <dt class="text-ink-2">该权益等级最高可接单数</dt>
                <dd class="font-semibold tabular-nums text-ink-1">{{ dailyLimitInfo?.limit }} 单</dd>
              </div>
            </dl>
            <div class="mt-6 flex gap-3">
              <button type="button" class="btn-primary flex-1" @click="closeDailyLimitModal">知道了</button>
            </div>
          </div>
        </div>
      </teleport>

      <!-- 发布人审核通过弹窗（人人可发单模式：交付由发单用户自审） -->
      <teleport to="body">
        <div v-if="showPayoutModal" class="modal-scrim" @click.self="!payoutSubmitting && (showPayoutModal = false)">
          <div class="modal-card" role="dialog" aria-modal="true" aria-label="通过审核">
            <h3 class="text-lg font-semibold text-ink-1">通过审核</h3>
            <!-- 二次确认提醒：打款不可撤销，置顶固定提示，别让用户误点 -->
            <p class="message-warning mt-3 text-sm font-semibold leading-6">
              请再次确认 确认后立即到账接单人钱包!
            </p>
            <p class="mt-2 text-sm leading-6 text-ink-2">
              订单报酬
              <span class="font-semibold tabular-nums text-price">{{ formatOrderPrice(order) }}</span>
              <template v-if="serviceFeeView">
                ，已扣除服务费 {{ serviceFeeView.rate }}（-{{ formatMoneyFixed(serviceFeeView.fee) }}）
              </template>
            </p>
            <!-- 固定结账金额：不可调节（老板 2026-10-12 要求删掉可调字段） -->
            <div class="mt-4 rounded-tile border border-line-1 bg-surface-2 p-4">
              <p class="info-tile__label">固定到账金额</p>
              <p class="mt-1 text-2xl font-semibold tabular-nums text-price">
                {{ formatMoneyFixed(Number(order?.net_amount ?? order?.price ?? 0)) }}
              </p>
              <p class="mt-2 text-xs leading-5 text-ink-2">
                审核通过后按此固定金额立即结算到对方钱包，不可调整。
              </p>
            </div>
            <div class="mt-6 flex gap-3">
              <button type="button" class="btn-secondary flex-1" :disabled="payoutSubmitting" @click="showPayoutModal = false">取消</button>
              <button type="button" class="btn-primary flex-1" :disabled="payoutSubmitting" @click="submitPayout">
                {{ payoutSubmitting ? '提交中…' : '通过并打款' }}
              </button>
            </div>
          </div>
        </div>
      </teleport>

      <Lightbox :images="orderAttachments" :visible="orderLightboxVisible" :start-index="orderLightboxIndex" @close="orderLightboxVisible = false" />
      <Lightbox :images="claimPreview" :visible="claimPreviewVisible" :start-index="claimPreviewIndex" @close="claimPreviewVisible = false" />
      <Lightbox :images="deliveryAttachments" :visible="deliveryLightboxVisible" :start-index="deliveryLightboxIndex" @close="deliveryLightboxVisible = false" />
    </template>

    <teleport to="body">
      <div v-if="showRejectionModal" class="modal-scrim" @click.self="!rejectionSubmitting && (showRejectionModal = false)">
        <div class="modal-card" role="dialog" aria-modal="true" aria-label="驳回交付">
          <h3 class="text-lg font-semibold text-ink-1">驳回交付并要求重传</h3>
          <p class="mt-3 text-sm leading-6 text-ink-2">驳回后，本次交付截图会清除，打手可以重新上传并提交。请说明需要修改的内容。</p>
          <div class="mt-4">
            <label class="label" for="delivery-rejection-reason">驳回原因</label>
            <textarea id="delivery-rejection-reason" v-model="rejectionForm.reason" rows="3" maxlength="500" class="input resize-none" :disabled="rejectionSubmitting" placeholder="请填写至少 3 个字符"></textarea>
            <p class="mt-1 text-xs text-ink-3">{{ rejectionForm.reason.length }}/500</p>
            <p v-if="rejectionError" class="mt-2 text-sm text-danger">{{ rejectionError }}</p>
          </div>
          <div class="mt-6 flex gap-3">
            <button type="button" class="btn-secondary flex-1" :disabled="rejectionSubmitting" @click="showRejectionModal = false">取消</button>
            <button type="button" class="btn-danger flex-1" :disabled="rejectionSubmitting" @click="submitRejection">
              {{ rejectionSubmitting ? '提交中…' : '确认驳回并重传' }}
            </button>
          </div>
        </div>
      </div>
    </teleport>

    <!-- 争议 / 申请取消弹窗挂在 loading 分支之外：store 的全局 loading
     （disputeOrder 等）翻转时骨架屏不会卸载弹窗、丢掉关闭事件与错误状态。
     内容通过 Teleport 挂到 body，模板位置不影响视觉。 -->
    <teleport to="body">
      <div v-if="showDisputeModal" class="modal-scrim" @click.self="!actionLoading && (showDisputeModal = false)">
        <div class="modal-card" role="dialog" aria-modal="true" aria-label="申请平台介入">
          <h3 class="text-lg font-semibold text-ink-1">申请平台介入</h3>
          <!-- 提示文案由后台站点设置控制（后端已清洗 HTML）；留空则不显示 -->
          <div
            v-if="interventionNoticeHtml"
            class="announcement-content mt-3 text-sm leading-6 text-ink-2"
            v-html="interventionNoticeHtml"
          ></div>
          <div class="mt-4">
            <label class="label" for="dispute-reason">争议原因</label>
            <textarea
              id="dispute-reason"
              v-model="disputeForm.reason"
              rows="3"
              maxlength="500"
              class="input resize-none"
              placeholder="例如：打手未按约定完成，沟通无果"
            ></textarea>
            <p class="mt-1 text-xs text-ink-3">{{ disputeForm.reason.length }}/500</p>
          </div>
          <div class="mt-6 flex gap-3">
            <button type="button" class="btn-secondary flex-1" :disabled="actionLoading" @click="showDisputeModal = false">取消</button>
            <button type="button" class="btn-danger flex-1" :disabled="actionLoading || !disputeForm.reason.trim()" @click="submitDispute">
              {{ actionLoading ? '提交中…' : '确认发起' }}
            </button>
          </div>
        </div>
      </div>
    </teleport>

    <!-- 取消协商发起弹窗：发单员选名额 / 打手用自己的名额，填原因 + 金额（默认 0） -->
    <teleport to="body">
      <div v-if="cancelRequestModalOpen" class="modal-scrim" @click.self="!cancelRequestSubmitting && (cancelRequestModalOpen = false)">
        <div class="modal-card" role="dialog" aria-modal="true" aria-label="申请取消">
          <h3 class="text-lg font-semibold text-ink-1">申请取消</h3>
          <p class="mt-3 text-sm leading-6 text-ink-2">
            双方直接协商，无需管理员介入：{{ isOwner ? '选择一位打手的名额' : '使用你自己的接单名额' }}，对方同意后仅该名额结束；{{ isOwner ? '约定金额从该打手处扣除（按冻结赔付→可用余额→保证金顺序），等额补偿到你的可用余额' : '约定金额从你处扣除（按冻结赔付→可用余额→保证金顺序），等额补偿给发单员' }}。拒绝后订单与名额状态不变，你可以修改后重提。
          </p>
          <div class="mt-4 space-y-4">
            <div v-if="isOwner">
              <label class="label" for="cancel-request-claim">接单名额</label>
              <select id="cancel-request-claim" v-model="cancelRequestForm.claim_id" class="input">
                <option v-for="claim in requestableClaims" :key="claim.id" :value="claim.id">
                  {{ claimBoosterName(claim) }}<template v-if="claim.booster_compensation_available != null">（可扣 {{ formatPrice(claim.booster_compensation_available) }}）</template>
                </option>
              </select>
              <p class="mt-1 text-xs text-ink-3">只列出可协商的名额（进行中且没有待处理的协商）；已在谈的名额要等对方处理，其他打手的名额不受影响。</p>
            </div>
            <div v-else>
              <label class="label">接单名额</label>
              <p class="input !bg-surface-2">你的名额 · {{ claimBoosterName(myNegotiableClaim) }}</p>
            </div>
            <div>
              <label class="label" for="cancel-request-reason">取消原因</label>
              <textarea
                id="cancel-request-reason"
                v-model="cancelRequestForm.reason"
                rows="3"
                maxlength="500"
                class="input resize-none"
                placeholder="请说明取消原因（至少 3 个字）"
              ></textarea>
              <p class="mt-1 text-xs text-ink-3">{{ cancelRequestForm.reason.length }}/500</p>
            </div>
            <div>
              <label class="label" for="cancel-request-amount">
                {{ isOwner ? '从该打手扣除赔偿' : '愿意赔偿发单员' }}（默认 0 = 不扣）
              </label>
              <input
                id="cancel-request-amount"
                v-model="cancelRequestForm.compensation_amount"
                type="number"
                min="0"
                step="0.01"
                :max="cancelRequestMaxAmount ?? undefined"
                class="input"
                placeholder="0"
              />
              <p class="mt-2 text-xs leading-5 text-ink-2">
                <template v-if="cancelRequestMaxAmount != null">
                  该打手当前可扣款项 {{ formatPrice(cancelRequestMaxAmount) }}（冻结赔付+可用余额+保证金），最高可扣该金额；等额补偿到发单员可用余额。
                </template>
                <template v-else>金额按冻结赔付→可用余额→保证金顺序从该打手处扣除，不足时对方会看到提示。</template>
              </p>
            </div>
            <p v-if="cancelRequestError" class="text-sm text-danger">{{ cancelRequestError }}</p>
          </div>
          <div class="mt-6 flex gap-3">
            <button type="button" class="btn-secondary flex-1" :disabled="cancelRequestSubmitting" @click="cancelRequestModalOpen = false">再想想</button>
            <button type="button" class="btn-primary flex-1" :disabled="cancelRequestSubmitting" @click="submitCancelRequest">
              {{ cancelRequestSubmitting ? '提交中…' : '发起协商' }}
            </button>
          </div>
        </div>
      </div>
    </teleport>

    <!-- 售后弹窗必须放在 v-if="order" 保护范围内：它们直接读 order.id，
         order 为 null（未加载完 / 拉取失败 / 订单不存在）时求值会抛
         「Cannot read properties of null (reading 'id')」，把整个模板的渲染
         打断 —— 表现为整页白屏，连「订单加载失败 / 重新加载」的兜底分支都
         显示不出来（老板 2026-10-18 报的线上白屏就是这个）。 -->
    <template v-if="order">
      <!-- 售后处理中（打手侧）：查看案情 / 同意退款（两步确认）/ 联系平台协助 -->
      <AfterSaleStatusModal
        v-model="showAfterSaleModal"
        :order-id="order.id"
        :viewer-role="'booster'"
        @accepted="onAfterSaleAccepted"
      />

      <!-- 售后处理中（老板侧，详情页操作卡「售后处理中」打开）：查看案情 / 撤回售后。
           与打手侧实例并存但互斥（owner 与 booster 不会同时成立），默认 viewerRole='boss'。 -->
      <AfterSaleStatusModal
        v-model="showAfterSaleStatusModal"
        :order-id="order.id"
        @withdrawn="onAfterSaleWithdrawn"
      />
    </template>

    <!-- 订单悬浮聊天窗：桌面为右侧非模态浮卡，手机为底部抽屉；关闭即卸载 ChatPanel。 -->
    <ChatFloatingWindow
      v-if="order"
      :open="chatFloatingOpen"
      :conversation-id="chatFloatingConversationId"
      :title="isOwner ? '联系打手' : '联系老板'"
      @close="closeChatFloating"
      @expand="expandChatFloating"
    />

    <!-- 订单悬浮入口：只对当前订单有明确聊天对象的人显示，避免把 409 暴露给所有人。 -->
    <!-- Teleport 到 body：页面根节点在路由切换时有 translateY 过渡，祖先的
         transform 会把 position: fixed 变成相对页面定位，按钮会跟着内容滚动。 -->
    <Teleport to="body">
      <button
        v-if="order && canStartChat && !chatFloatingOpen"
        type="button"
        class="order-chat-fab"
        :class="{ 'order-chat-fab--loading': chatLoading }"
        :disabled="chatLoading"
        :aria-label="isOwner ? '联系打手' : '联系老板'"
        @click="handleStartConversation"
      >
        <svg viewBox="0 0 24 24" class="h-6 w-6 shrink-0" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
          <path stroke-linecap="round" stroke-linejoin="round" d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z" />
        </svg>
        <span class="order-chat-fab__label">{{ isOwner ? '联系打手' : '联系老板' }}</span>
        <span v-if="orderChatUnread > 0" class="order-chat-fab__badge">
          {{ orderChatUnread > 99 ? '99+' : orderChatUnread }}
        </span>
      </button>
    </Teleport>
  </div>
</template>

<style scoped>
.order-chat-fab {
  position: fixed;
  right: 20px;
  bottom: 28px;
  z-index: 35;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 52px;
  height: 52px;
  border: 1px solid rgba(255, 255, 255, 0.18);
  border-radius: 999px;
  background: var(--primary);
  color: var(--on-primary);
  box-shadow: 0 12px 28px rgba(var(--brand-rgb), 0.28);
  transition: transform 0.16s ease, box-shadow 0.16s ease, opacity 0.16s ease;
}

.order-chat-fab:hover {
  /* 不位移：这是贴着屏幕边缘的常驻入口，悬停时挪 1px 会让鼠标命中点抖动。 */
  box-shadow: 0 16px 32px rgba(var(--brand-rgb), 0.34);
  filter: brightness(1.05);
}

.order-chat-fab:active {
  transform: scale(0.98);
}

.order-chat-fab:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 3px;
}

.order-chat-fab--loading {
  opacity: 0.7;
  pointer-events: none;
}

.order-chat-fab__badge {
  position: absolute;
  top: -4px;
  right: -4px;
  min-width: 19px;
  height: 19px;
  padding: 0 5px;
  border: 1px solid var(--surface);
  border-radius: 999px;
  background: var(--danger);
  color: #fff;
  font-size: 10px;
  font-weight: 700;
  line-height: 17px;
  text-align: center;
  font-variant-numeric: tabular-nums;
}

.order-chat-fab__label {
  display: none;
}

/* 768–1279 有固定订单操作栏（约 64px）；<768 再叠 56px TabBar。 */
@media (max-width: 1279px) {
  .order-chat-fab {
    bottom: calc(88px + env(safe-area-inset-bottom));
  }
}

@media (max-width: 767px) {
  .order-chat-fab {
    right: 16px;
    bottom: calc(160px + env(safe-area-inset-bottom));
  }
}

/* 桌面端：视口右下角固定胶囊入口（与常见桌面聊天组件一致）。
   左右栏在 1280–1599px 时没有足够侧边留白，按钮会轻压在右侧卡片边缘；
   1600px 以上则完全落在内容栏外的右侧留白里。带文字后比移动端圆形
   按钮更大、更容易发现。 */
@media (min-width: 1280px) {
  .order-chat-fab {
    right: 24px;
    bottom: 32px;
    width: auto;
    min-width: 56px;
    height: 56px;
    padding: 0 20px;
    gap: 8px;
    font-size: 14px;
    font-weight: 600;
    letter-spacing: 0.01em;
    white-space: nowrap;
  }

  .order-chat-fab__label {
    display: inline;
  }

  .order-chat-fab__badge {
    top: -5px;
    right: -5px;
  }
}
</style>

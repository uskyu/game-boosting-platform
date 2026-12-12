<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import { useNotificationsStore } from '@/stores/notifications'
import { useOrdersStore } from '@/stores/orders'
import { useSettingsStore } from '@/stores/settings'
import { useSiteStore } from '@/stores/site'
import LeaderboardWidget from '@/components/leaderboard/LeaderboardWidget.vue'
// 带签名 URL 解析与过期重试的图片组件（COS 私有读图片直连对象存储）
import SignedImage from '@/components/SignedImage.vue'
import { formatCount, formatPayoutDelay, formatPrice, formatShortDate, getAcceptWaitMeta, serverNow } from '@/utils/display'
import { getHallOrderDisplayBadgeClass, getHallOrderDisplayStatus } from '@/utils/order'
import api from '@/utils/api'
import { measureOrderFlowStage } from '@/utils/orderFlowTiming'

/**
 * 订单大厅（IA v2：/ = 产品心脏）。
 * 顶部统计条（待接单 / 进行中 / 今日完成，大数字）
 * → 订单卡网格（桌面 2 列、移动 1 列）→ 空态 → 今日已接单区块。
 * 大厅固定只展示「可抢」订单：历史/已完结订单不再出现在大厅，请到「我的订单」查看。
 * 卡片信息层级：价格 + 状态徽标 → 标题（最多 2 行）→ 需求摘要（2 行）
 * → 炸单赔偿 / 到账时效 / 当前情况 chips → 分隔线 → 归属 chips（游戏 / 发单人 / 未读）
 * → 编号 · 发布时间 +「查看详情 →」。
 * 接单两步走：整卡点击进详情，详情页内确认接单。
 * 挂载后静默刷新当前页（页面可见时），检测到新订单弹轻提示。
 */
const router = useRouter()
const authStore = useAuthStore()
const chatStore = useChatStore()
const notificationsStore = useNotificationsStore()
const ordersStore = useOrdersStore()
const settingsStore = useSettingsStore()
const siteStore = useSiteStore()

// 抢单倒计时：每秒刷新 now，与 accept_available_at 求差得到剩余等待秒数
// now 必须用服务器校准时间（serverNow），设备本地时钟偏差会误导显示
const now = ref(serverNow())

function getAcceptWaitMetaFor(order) {
  // 接不了的订单不展示倒计时（服务端也不会再下发等待字段），徽标另行提示原因。
  if (!isOrderClaimable(order) || order.my_claim || order.accept_blocked) {
    return { remaining: 0, total: 0, state: 'available' }
  }
  return getAcceptWaitMeta(order, now.value)
}

// accept_blocked 有两种来源，徽标文案必须分开：
// - 保证金门槛不达标（服务端原因里带「保证金」）：提示门槛，说明提保证金就能接；
// - 其余（当前只有发单人拉黑）：沿用既有「发单人已限制」。
function getAcceptBlockedBadge(order) {
  const reason = String(order.accept_blocked_reason || '')
  if (reason.includes('保证金')) return `保证金未达标`
  return '发单人已限制'
}

function getAcceptWaitLabel(order) {
  const { remaining, total } = getAcceptWaitMetaFor(order)
  if (remaining <= 0) return ''
  return total > 0
    ? `接单等待：剩余 ${remaining} 秒（配置等待 ${total} 秒）`
    : `接单等待：剩余 ${remaining} 秒`
}

// 卡片等待区展示：pending（服务端还没算好）优先于剩余秒数；
// pending 时绝不能显示「无需等待」（旧版把 null 当无需等待就是该 bug）。
function getAcceptWaitView(order) {
  const meta = getAcceptWaitMetaFor(order)
  if (meta.state === 'pending') {
    return { pending: true, label: '等待时间加载中' }
  }
  if (meta.remaining > 0) {
    return { pending: false, label: getAcceptWaitLabel(order) }
  }
  return { pending: false, label: '' }
}

const orders = computed(() => ordersStore.orders)
const hasHallOrders = computed(() => ordersStore.hasOrdersForContext('hall', {
  page: 1,
  pageSize: 100,
  slim: true,
}))

function isOrderClaimable(order) {
  if (!order || !['PENDING', 'LOCKED'].includes(order.status) || order.claim_status !== 'OPEN' || order.is_archived) return false
  if (Number(order.claimed_count ?? 0) >= Number(order.max_claims ?? 0)) return false
  if (!order.deadline) return true
  const deadline = new Date(order.deadline)
  return !Number.isNaN(deadline.getTime()) && deadline.getTime() > serverNow()
}

// 大厅固定只显示「可抢」订单：非可抢/历史订单请到「我的订单」等专用页面查看。
const visibleOrders = computed(() => orders.value.filter((order) => isOrderClaimable(order)))

function getOrderDisplayStatus(order) {
  return getHallOrderDisplayStatus(order)
}

function getOrderDisplayBadgeClass(order) {
  return getHallOrderDisplayBadgeClass(order)
}

function getPublisherNickname(order) {
  return order?.publisher_nickname || order?.user?.username || ''
}
const loading = computed(() => ordersStore.loading)
const error = computed(() => ordersStore.error)
const isAuthenticated = computed(() => authStore.isAuthenticated)
// 发单门禁：无权限时不展示发布入口，改为申请引导或联系管理员提示。
const canPublish = computed(() => authStore.canPublish)
const publishApplyEnabled = computed(() => siteStore.settings.publish_permission_apply_enabled !== false)
const isAdmin = computed(() => authStore.isAdmin)

// ── 大厅「新单播报」语音开关（个人偏好，登录用户可见）──
// 显示状态只认服务端偏好：键缺失一律按「开」处理，与 SYSTEM_ANNOUNCEMENT 的
// 默认约定一致。preferences 未拉到时也默认开；点击仍可用（helper 以 {} 为基线）。
const newOrderSoundOn = computed(
  () => settingsStore.preferences?.notification_settings?.new_order_sound !== false,
)
const soundToggleSaving = ref(false)
const soundToggleError = ref('')

async function toggleNewOrderSound() {
  if (soundToggleSaving.value) return
  const next = !newOrderSoundOn.value
  soundToggleSaving.value = true
  soundToggleError.value = ''
  try {
    // 只改 new_order_sound，其余通知偏好由 store helper 合并保留。
    const result = await settingsStore.setNotificationPreference('new_order_sound', next)
    if (result?.success === false) {
      // 未做本地乐观写入，失败时界面自然停在原状态；这里显式提示，不假装成功。
      soundToggleError.value = result.error || '语音开关保存失败，请稍后重试'
      return
    }
    // 服务端回写的偏好里必须真带上关闭值：键缺失按「开」处理，会表现为点击无效。
    if (next === false && settingsStore.preferences?.notification_settings?.new_order_sound !== false) {
      soundToggleError.value = '语音开关保存失败，请刷新后重试'
    }
  } catch (err) {
    soundToggleError.value = err?.message || '语音开关保存失败，请稍后重试'
  } finally {
    soundToggleSaving.value = false
  }
}

// 指定单徽标：目标本人看到「指定给我」，发布人/管理员（及其他可见者）看到「指定单」。
// 只比较订单上的指定人 id，不展示任何账号信息。
const currentUserId = computed(() => authStore.user?.id ?? null)

function getDesignationBadgeLabel(order) {
  if (order?.designated_booster_id == null) return ''
  const isForCurrentUser = currentUserId.value != null
    && Number(order.designated_booster_id) === Number(currentUserId.value)
  return isForCurrentUser ? '指定给我' : '指定单'
}

// ── 今日已接单（大厅底部区块） ──
// 全站开关：管理员在站点设置里控制所有人可见性（默认开）；开关关闭或未登录时不渲染。
// 数据：GET /orders/recent-claims（登录可用），挂载拉一次 + silentRefresh 节流兜底。
// 断线时大厅轮询压到 2s，这里至少 15s 才刷一次，避免双倍请求；失败静默不打扰大厅。
const hallRecentClaimsVisible = computed(
  () => siteStore.settings.hall_recent_claims_enabled !== false && isAuthenticated.value,
)
// 收起时完全隐藏列表，只保留标题/查看按钮；查询 1 条即可拿 total。
// 查看后最多展示 100 条，避免把“收起”做成仍残留多行的假收起。
const RECENT_CLAIMS_COLLAPSED_LIMIT = 1
const RECENT_CLAIMS_MAX = 100
const RECENT_CLAIMS_REFRESH_INTERVAL = 15_000
const recentClaims = ref([])
const recentClaimsTotal = ref(0)
const recentClaimsExpanded = ref(false)
const recentClaimsLoading = ref(false)
let lastRecentClaimsRefreshAt = 0

const visibleRecentClaims = computed(() => (
  recentClaimsExpanded.value ? recentClaims.value : []
))
const recentClaimsCanExpand = computed(() => recentClaimsTotal.value > 0)

function recentClaimsThrottleReady() {
  const nowTs = Date.now()
  if (nowTs - lastRecentClaimsRefreshAt < RECENT_CLAIMS_REFRESH_INTERVAL) return false
  lastRecentClaimsRefreshAt = nowTs
  return true
}

async function fetchRecentClaims(limit = RECENT_CLAIMS_COLLAPSED_LIMIT) {
  if (!hallRecentClaimsVisible.value) return
  recentClaimsLoading.value = true
  try {
    const response = await api.get('/orders/recent-claims', {
      params: { scope: 'today', limit },
      timeout: 10000,
    })
    recentClaims.value = response.data?.items ?? []
    recentClaimsTotal.value = Number(response.data?.total ?? 0)
  } catch {
    // 失败静默：区块是附加信息，下一轮兜底刷新再试
  } finally {
    recentClaimsLoading.value = false
  }
}

// 「查看」展开完整列表（最多 100 条）；「收起」后列表完全隐藏，只保留标题栏。
async function toggleRecentClaims() {
  if (recentClaimsExpanded.value) {
    recentClaimsExpanded.value = false
    return
  }
  recentClaimsExpanded.value = true
  if (recentClaims.value.length < recentClaimsTotal.value && recentClaims.value.length < RECENT_CLAIMS_MAX) {
    await fetchRecentClaims(RECENT_CLAIMS_MAX)
  }
}

function getRecentClaimMeta(claim) {
  // 简介选填，没填就整段省略——占位文案「未补充需求」会被用户当成异常数据
  const pieces = [claim.booster.username, `已完成 ${formatCount(claim.booster.total_completed)} 单`]
  if (claim.order.intro) {
    pieces.push(claim.order.intro.length > 40 ? `${claim.order.intro.slice(0, 40)}...` : claim.order.intro)
  }
  pieces.push(formatShortDate(claim.created_at))
  return pieces.join(' · ')
}

const unreadMap = computed(() => {
  return chatStore.conversations.reduce((result, conversation) => {
    const orderId = Number(conversation.order?.id || conversation.order_id || 0)
    if (!orderId) {
      return result
    }
    result[orderId] = Number(result[orderId] || 0) + Number(conversation.unread_count || 0)
    return result
  }, {})
})

// 顶部统计条：大数字（24px semibold tabular-nums，文档 5 节统计卡标准）。
//
// 数字一律取服务端全量口径（/orders/hall-digest 随摘要下发），**不能**在
// 当前页数组上 filter：大厅一页只有 20 条，翻页/筛选都会让数字跳变，
// 而且「进行中」会把手上的待审核交付一起算进去（老板 2026-10-19 报的就是这个）。
// 摘要还没回来时显示「—」，绝不显示 0 冒充真实数字。
const hallStats = computed(() => {
  const stats = ordersStore.hallStats
  const pick = (value) => (value == null ? '—' : formatCount(value))
  return [
    { key: 'pending', label: '待接单', value: pick(stats?.pending_count), tone: 'text-ink-1' },
    { key: 'locked', label: '进行中', value: pick(stats?.active_count), tone: 'text-primary' },
    { key: 'review', label: '待审核', value: pick(stats?.pending_review_count), tone: 'text-warning' },
    { key: 'done', label: '今日完成', value: pick(stats?.completed_today), tone: 'text-success' },
  ]
})

function getOrderUnreadCount(orderId) {
  return Number(unreadMap.value[orderId] || 0)
}

function getPriceLabel(order) {
  // 固定价展示：只显示 ¥price（区间价格已下线）
  return formatPrice(order?.price)
}

function getClaimMeta(order) {
  const claimed = Number(order.claimed_count ?? order.accepted_count ?? 0)
  const max = Number(order.max_claims ?? order.max_boosters ?? 0)
  const safeClaimed = Number.isNaN(claimed) ? 0 : claimed
  const safeMax = Number.isNaN(max) ? 0 : max
  return { claimed: safeClaimed, max: safeMax, remaining: safeMax ? Math.max(0, safeMax - safeClaimed) : null }
}

function getAttachment(order) {
  const attachments = order.attachments || order.attachment_urls || []
  const first = Array.isArray(attachments) ? attachments[0] : attachments
  const url = typeof first === 'string' ? first : first?.url || ''
  return typeof url === 'string' && url.startsWith('/uploads/orders/') ? url : ''
}

// 元信息拆成独立 chip：炸单赔偿 / 到账时效 / 当前情况各自换行也不互相截断。
// tone 只影响底色，文案与卡片原先单行拼接的片段一一对应。
function getMetaChips(order) {
  const chips = []
  if (order.compensation_amount) {
    chips.push({
      key: 'compensation',
      label: `炸单赔偿 ${formatPrice(order.compensation_amount)}`,
      tone: 'compensation',
    })
  }
  const payoutText = formatPayoutDelay(order)
  if (payoutText) {
    chips.push({ key: 'payout', label: `${payoutText}到账`, tone: 'payout' })
  }
  const { claimed, max } = getClaimMeta(order)
  if (max > 0) {
    chips.push({ key: 'claims', label: `当前情况 ${claimed}/${max}`, tone: 'claims' })
  }
  // 老板 2026-12-11：发单人设了最低保证金要求时，卡片上明示门槛（需有1000保证金），
  // 让不达标的打手在大厅就知道接不了，不必点进详情才被拦。
  const minDeposit = Number(order.min_deposit_required || 0)
  if (minDeposit > 0) {
    chips.push({
      key: 'min-deposit',
      label: `需有${formatPrice(minDeposit)}保证金`,
      tone: 'min-deposit',
    })
  }
  return chips
}

function getMetaChipClass(chip) {
  // 当前情况是接单决策的关键数字，用更实的底色；其余两条保持中性，避免卡片内颜色过多。
  if (chip?.tone === 'claims') return 'tag tabular-nums !bg-surface-3 !text-ink-1'
  // 保证金门槛是「能不能接」的硬条件，用警告色区分，与赔偿金/到账时效的中性色拉开。
  if (chip?.tone === 'min-deposit') return 'tag tabular-nums !bg-warning-soft !text-warning font-semibold'
  return 'tag tabular-nums !bg-surface-3 !text-ink-2'
}

function isFullOrder(order) {
  const { claimed, max } = getClaimMeta(order)
  if (order.claim_status === 'FULL') return true
  if (max > 0 && claimed >= max) return true
  return false
}

// 摘要块：多行描述压成一行规范空白，超长按字符截断补「…」。
// 卡片上再用 2 行 line-clamp 收尾，保证摘要最多占两行、不与相邻元素相挤。
const SUMMARY_MAX_CHARS = 88

function clampSummary(text) {
  const normalized = String(text || '').replace(/\s+/g, ' ').trim()
  if (!normalized) return ''
  if (normalized.length <= SUMMARY_MAX_CHARS) return normalized
  return `${normalized.slice(0, SUMMARY_MAX_CHARS).trimEnd()}…`
}

function buildSummary(order) {
  if (order.intro) {
    return clampSummary(order.intro)
  }
  const detail = order.ai_tags?.detail || {}
  const requirements = Array.isArray(detail.requirements) ? detail.requirements.filter(Boolean) : []
  const pieces = [
    order.service_type,
    requirements[0],
  ].filter(Boolean)

  if (pieces.length) {
    return clampSummary(pieces.join(' · '))
  }

  return clampSummary(order.description_raw)
}

async function fetchOrders() {
  ordersStore.setOrdersContext('hall', {
    page: 1,
    pageSize: 100,
    slim: true,
  })
  ordersStore.setFilters({
    // 大厅与“我的派单”共用 Pinia 筛选状态，切换页面时必须清掉另一页的游戏/老板筛选；
    // status 固定传 ''，否则会继承 OrderList 页残留的状态筛选。
    gameName: '',
    bossContact: '',
    status: '',
  })
  // 底部分页控件已下线：可抢订单集合很小，一次性拉全（pageSize=100，后端上限），
  // 省掉翻页状态与额外请求。
  await ordersStore.refreshOrdersContext('hall', { slim: true, page: 1, pageSize: 100 })
}

function goToOrder(orderId) {
  router.push({ name: 'order-detail', params: { id: orderId } })
}

watch(isAuthenticated, (loggedIn) => {
  if (loggedIn) {
    startHallLifecycle()
  }
})

// 大厅以 WebSocket 新订单/订单状态事件为主，收到事件后立即同步；
// 轮询只作为断线、事件丢失或移动端 WS 被系统挂起时的兜底。
// 移动端注意：息屏/切后台时浏览器会冻结定时器并挂断 WebSocket，微信内置
// 浏览器也可能拦截 WSS——只靠长间隔对账会让手机用户比桌面用户晚几十秒
// 才看到新订单（老板实测「电脑端没延迟、手机端有延迟」，以及 WS 断时
// 「有提示音但不出单」）。因此对账间隔压到秒级，WS 不可用更短。
// 成本侧：slim 响应 + noload 查询后单次列表请求 ~30ms，秒级轮询可承受。
// 2026-09-27：WS 兜底从 5s 收到 2s。手机端长连接反复被冻结/杀掉后大部分时间
// 走的就是这条兜底，5s 就是老板实测的「起码五秒」来源；2s 把最坏延迟压到 2s。
const HALL_RECONCILE_INTERVAL = 10_000
const HALL_FALLBACK_INTERVAL = 2_000
// 兜底轮询退避：WS 断线时 2 秒一次的全量列表在服务器拥塞期会自激
// （2026-10-14 生产事故：单 worker CPU 打满 → WS 掉线 → 全员 2s 轮询 →
// 更拥塞，三分钟内全站 970 个 504）。单次兜底刷新过慢或失败就临时降频，
// 服务器健康（成功且够快）立刻回到 2s，不牺牲正常时的秒级延迟。
const HALL_FALLBACK_SLOW_MS = 2_500
const HALL_FALLBACK_MAX_INTERVAL = 10_000
let hallFallbackInterval = HALL_FALLBACK_INTERVAL
let hallRefreshTimer = null
let hallUnmounted = false
// 「摘要优先」轮询（2026-10-14 事故的正面修复）：WS 正常时的 10s 对账与断线
// 2s 兜底都先拉极轻量的 hall-digest（count / max_updated_at / earliest_deadline），
// 摘要与基线一致就跳过全量列表，把列表请求量降一个数量级。断线期（事故压力
// 全部来自 2s 一次的全量列表）收益最大；WS 正常时也省掉一次必然无变化的对账。
const HALL_FORCED_FULL_INTERVAL = 30_000
// 大厅 P1b：顶部统计（四个数字）单独按 30 秒刷新。2 秒兜底轮询默认
// include_stats=false（后端跳过较重的统计聚合），只有到期的那一轮才带
// include_stats=true；即使 WS 长时间断开，统计也不会一直停在首屏数字。
const HALL_STATS_REFRESH_INTERVAL = 30_000
// 429 专用退避：摘要/全量被限流时按 Retry-After 暂停大厅请求（不把限流
// 当成「摘要不可用」升级成每轮全量），但页面不能因此永久停在旧数据上：
// 距上次成功全量超过 60 秒时允许一次强制全量对账。
const HALL_DIGEST_MAX_STALE_MS = 60_000
// 后端 429 一定会带 Retry-After；缺失/非法时用保守默认值兜底，避免立即重试。
const HALL_DIGEST_DEFAULT_RETRY_MS = 5_000
// 启动静默窗口：startHallLifecycle 已经拉了一次全量列表 + 摘要；WS 连接、
// 通知 watcher 往往在同一瞬间再触发 silentRefresh，两条请求会落在后端
// 1.5s 限流窗口里自己撞 429。窗口内的刷新合并成一次延迟补拉，既避开限流，
// 又不漏掉启动后 2 秒内到达的新单事件。
const HALL_STARTUP_GRACE_MS = 2_000
// 摘要一致时最多只跳过这么久：摘要是聚合信号，可能有盲区（列表与摘要的批次差、
// 后端摘要聚合缓存延迟），30 秒强制一次全量兜住盲区，保证最坏延迟有上界。
// null = 基线未知（刚断线/刚挂载），此时必须全量，没有摘要可对比。
let hallDigestBaseline = null
// 上次全量刷新成功的时刻；0 = 本页生命周期内还没成功刷过（强制先全量一次）。
let lastHallFullRefreshAt = 0
// hall-digest 路由不存在（404，老后端）时，本页生命周期直接退回旧版全量兜底，
// 不为一个不存在的接口每轮多打一个注定失败的探测请求。
let hallDigestUnavailable = false
// 摘要 429 的退避到期时刻（0 = 不在退避）。与 hallDigestUnavailable 严格分开：
// 限流只是暂时不能探测，到期会自动恢复，绝不能升级成「摘要不可用 → 每轮全量」。
let hallDigestRetryAt = 0
// 上次带 stats 的摘要刷新（发起）时刻；2 秒兜底连续跑时也每 30 秒补一次
// include_stats=true，避免顶部统计一直停在首屏数字。
let lastHallStatsRefreshAt = 0
// 抢单倒计时：独立 1 秒计时器，仅驱动 now 变化
let countdownTimer = null
// 切回页面时 focus 与 visibilitychange 几乎同时触发；两次都立刻发请求会让
// 在飞保护把第二次排进队列再补拉一轮，白跑一次全量列表。用短 debounce 合并为
// 一次网络刷新；时钟校准与轮询重启仍即时执行（纯本地操作，无请求成本）。
const HALL_RESUME_REFRESH_DEBOUNCE = 150
let hallResumeRefreshTimer = null
// 合并刷新期间到达的通知，当前请求结束后补拉一次，避免「有声音但没新单」
//（通知恰好撞上轮询在飞时，旧版直接丢弃刷新信号）。
let hallRefreshQueued = false
// 启动静默窗口结束时刻；窗口内到达的刷新信号合并成一个延迟补拉，避免
// 与 startHallLifecycle 的首屏列表请求在限流窗口内相撞。
let hallStartupUntil = 0
let hallStartupRefreshTimer = null
// 在飞保护：弱网下一轮没跑完就不开新一轮，避免请求堆积占满浏览器连接
let hallRefreshing = false

function hallPollInterval() {
  return chatStore.socketStatus === 'connected'
    ? HALL_RECONCILE_INTERVAL
    : hallFallbackInterval
}

// 兜底节奏自适应：健康回到 2s，拥塞/失败翻倍退避（上限 10s）。
// 只在 WS 断开时生效；WS 健康时重置参数，下一次断线仍从 2s 起步。
function adjustHallFallbackInterval(succeeded, elapsedMs) {
  if (hallUnmounted) return
  if (chatStore.socketStatus === 'connected') {
    if (hallFallbackInterval !== HALL_FALLBACK_INTERVAL) {
      hallFallbackInterval = HALL_FALLBACK_INTERVAL
      restartHallTimer()
    }
    return
  }
  const healthy = succeeded && elapsedMs < HALL_FALLBACK_SLOW_MS
  const next = healthy
    ? HALL_FALLBACK_INTERVAL
    : Math.min(hallFallbackInterval * 2, HALL_FALLBACK_MAX_INTERVAL)
  if (next !== hallFallbackInterval) {
    hallFallbackInterval = next
    restartHallTimer()
  }
}

function restartHallTimer() {
  if (hallUnmounted || !isAuthenticated.value) return
  if (hallRefreshTimer) {
    window.clearInterval(hallRefreshTimer)
    hallRefreshTimer = null
  }
  hallRefreshTimer = window.setInterval(silentRefresh, hallPollInterval())
}

// 摘要 → 基线键。缺字段用空串占位，保证同一份摘要永远得到同一个键。
// 排序模式必须计入：管理员切换 NEWEST/OLDEST 后订单顺序整批变化，但摘要
// 三个聚合数字可能完全一致；不带模式的键会让「摘要没变」误判跳过全量对账。
function hallDigestKey(digest) {
  if (!digest) return null
  return `${digest.count ?? ''}|${digest.max_updated_at ?? ''}|${digest.earliest_deadline ?? ''}|${ordersStore.hallSortMode}`
}

// 429 的 Retry-After → 退避毫秒数；缺失/非法时用保守默认值，绝不立即重试。
function hallDigestRetryDelayMs(retryAfter) {
  const seconds = Number(retryAfter)
  const safeSeconds = Number.isFinite(seconds) && seconds > 0
    ? seconds
    : HALL_DIGEST_DEFAULT_RETRY_MS / 1000
  return safeSeconds * 1000
}

// 统计刷新是否到期：2 秒兜底轮询平时不带统计，只有到期的那一轮才 include_stats=true。
function hallStatsRefreshDue() {
  return Date.now() - lastHallStatsRefreshAt >= HALL_STATS_REFRESH_INTERVAL
}

// 所有摘要请求统一在这里记账：
// - 成功（且未被后续探测作废）说明限流已恢复，立即解除退避；
// - 429 记下 Retry-After 到期时刻，到期前不再探测（调用方负责早退）；
// - 带统计的请求按发起时刻记时，失败也不会在 2 秒下一轮重复触发重聚合。
async function requestHallDigest(options = {}) {
  const includeStats = options.includeStats === true
  if (includeStats) lastHallStatsRefreshAt = Date.now()
  const result = await ordersStore.fetchHallDigest({ includeStats })
  if (result.success && !result.stale) {
    hallDigestRetryAt = 0
    if (includeStats) lastHallStatsRefreshAt = Date.now()
  } else if (!result.stale && result.status === 429) {
    hallDigestRetryAt = Date.now() + hallDigestRetryDelayMs(result.retryAfter)
  }
  return result
}

// 摘要探测：失败/不可用一律返回 null，调用方必须退回全量——兜底路径宁可多拉
// 一次全量，也不能因为摘要故障漏掉新单。429 例外：它只设置退避，由调用方
// 判断「本轮不退回全量」，避免限流被误判成摘要不可用。
// includeStats 缺省按统计是否到期决定：2 秒兜底平时 false，到期那轮 true。
async function probeHallDigestKey(options = {}) {
  const includeStats = options.includeStats ?? hallStatsRefreshDue()
  const result = await requestHallDigest({ includeStats })
  if (!result.success) {
    if (result.status === 404) hallDigestUnavailable = true
    return null
  }
  if (result.stale) return null
  return hallDigestKey(result.data)
}

// 距上次全量成功是否还在强制全量窗口内：超出窗口无条件全量（防摘要盲区）。
function hallFullRefreshWithinWindow() {
  return Date.now() - lastHallFullRefreshAt < HALL_FORCED_FULL_INTERVAL
}

// 「今日已接单」兜底刷新：与订单同源节流（≥15s），失败静默。
// 被摘要跳过的轮次也保留它（节流窗口 15s 远长于轮询间隔，不会因此多发请求）。
function refreshHallRecentClaimsIfDue() {
  if (hallRecentClaimsVisible.value && recentClaimsThrottleReady()) {
    fetchRecentClaims(recentClaimsExpanded.value ? RECENT_CLAIMS_MAX : RECENT_CLAIMS_COLLAPSED_LIMIT).catch(() => {})
  }
}

// 全量刷新成功后：记录时刻（强制窗口基准），并重建摘要基线。
// 基线首选列表响应随带的 hall_* 字段（零额外请求，见 orders store），列表没带
// 才兜底探一次摘要，否则下一轮基线仍是 null、会被迫每轮全量（退回旧行为）。
// 无论 WS 是否正常都建基线：WS 正常时的 10s 对账也要先探摘要，基线必须持续维护。
async function recordHallFullRefreshSuccess() {
  lastHallFullRefreshAt = Date.now()
  // 全量成功说明服务端限流已经恢复：立即解除 429 退避，恢复正常的摘要优先路径。
  hallDigestRetryAt = 0
  const fromList = hallDigestKey(ordersStore.hallDigest)
  if (fromList !== null) {
    hallDigestBaseline = fromList
    // 列表响应不带顶部统计数字：统计到期时补一次 include_stats=true 的摘要，
    // 保证即使轮询连续走「全量对账」轮次，顶部统计也按 30 秒刷新。
    // 摘要接口 404（老后端）不再打注定失败的探测。
    if (!hallDigestUnavailable && hallStatsRefreshDue()) {
      await probeHallDigestKey()
    }
    return
  }
  hallDigestBaseline = await probeHallDigestKey()
}

// 页面重新可见（手机解锁/切回应用）：先校准倒计时基准并重启轮询，
// 再把 focus/visibilitychange 触发的网络刷新用短 debounce 合并成一次，
// 不让用户对着刚解冻的陈旧页面干等，也不为同一次恢复跑两遍全量列表。
function handleHallVisibility() {
  if (hallUnmounted || document.visibilityState !== 'visible') return
  now.value = serverNow()
  restartHallTimer()
  if (hallResumeRefreshTimer) window.clearTimeout(hallResumeRefreshTimer)
  hallResumeRefreshTimer = window.setTimeout(() => {
    hallResumeRefreshTimer = null
    silentRefresh().catch(() => {})
  }, HALL_RESUME_REFRESH_DEBOUNCE)
}

async function silentRefresh() {
  if (hallUnmounted || !isAuthenticated.value || document.visibilityState !== 'visible') return
  // 启动窗口内不立即发请求：首屏已经在拉列表/摘要，WS 连接等 watcher 的
  // 立即刷新先合并成一次 2s 后的补拉，避免同一条限流窗口内自撞 429。
  if (Date.now() < hallStartupUntil) {
    if (hallStartupRefreshTimer === null) {
      hallStartupRefreshTimer = window.setTimeout(() => {
        hallStartupRefreshTimer = null
        silentRefresh().catch(() => {})
      }, hallStartupUntil - Date.now() + 50)
    }
    return
  }
  if (hallRefreshing) {
    hallRefreshQueued = true
    return
  }
  // 429 专用退避：到期前既不探摘要，也不发全量列表（避免在限流窗口里反复
  // 撞墙）。但页面不能永久停在旧数据上：距上次成功全量超过 60 秒时，即使
  // 仍在退避期也放行一次强制全量对账；全量若再被 429，同样按 Retry-After
  // 续期退避，不会立即重试。
  const nowMs = Date.now()
  const digestBackoffActive = nowMs < hallDigestRetryAt
  const forcedFullReconcile = digestBackoffActive
    && nowMs - lastHallFullRefreshAt >= HALL_DIGEST_MAX_STALE_MS
  if (digestBackoffActive && !forcedFullReconcile) return
  hallRefreshing = true
  let succeeded = false
  // 只给全量刷新计时：null = 本轮被摘要跳过、没有全量，finally 里就不喂退避判定。
  // 摘要探测的耗时/成败一律不计入退避——退避语义仍只看全量列表。
  let fullRefreshElapsedMs = null
  // 全量列表被 429 时走单独的 Retry-After 退避，不能算进「慢请求」判定。
  let fullRateLimited = false
  // 只有真正成功的全量才算「成功全量」，用于 60 秒最大陈旧窗口判定。
  let fullRefreshConfirmed = false
  try {
    // 摘要优先：WS 正常时的 10s 对账与断线 2s 兜底都先探摘要——摘要可用、
    // 基线已知、还在强制窗口内，才值得先探测；任一不满足（首次、基线未知、
    // 超过 30s、老后端）都直接走原来的全量。
    // 429 退避超时后的强制对账跳过摘要探测，直接全量。
    if (
      !forcedFullReconcile
      && !hallDigestUnavailable
      && hallDigestBaseline !== null
      && hallFullRefreshWithinWindow()
    ) {
      // 2 秒兜底默认 include_stats=false；统计到期的那一轮才带 true（由 probe 判定）。
      const digestKey = await probeHallDigestKey()
      if (digestKey === hallDigestBaseline) {
        // 摘要没变：跳过全量，本轮的兜底心跳只花在一次摘要请求上；
        // 「今日已接单」保留原节流刷新，在飞/排队逻辑也保持不变。
        refreshHallRecentClaimsIfDue()
        return
      }
      // 摘要 429：只进限流退避，本轮绝不能退回全量（限流 ≠ 摘要不可用）。
      if (Date.now() < hallDigestRetryAt) return
    }

    const fullRefreshStartedAt = performance.now()
    try {
      const fullResult = await measureOrderFlowStage(
        'hall_refresh',
        'hall_list_refresh',
        () => ordersStore.refreshOrdersContext('hall', { silent: true, slim: true, page: 1, pageSize: 100 }),
      )
      fullRateLimited = fullResult?.status === 429
      fullRefreshConfirmed = fullResult?.success !== false
      // 保持原有退避语义：非 429 的完成轮次照旧交给耗时判定（429 单独退避）。
      if (!fullRateLimited) succeeded = true
      if (fullRateLimited) {
        // 全量 429：按 Retry-After 续期，退避期内不再探测/全量；恢复后再重置。
        hallDigestRetryAt = Math.max(
          hallDigestRetryAt,
          Date.now() + hallDigestRetryDelayMs(fullResult.retryAfter),
        )
      }
    } finally {
      // 先定格全量耗时：基线同步可能带一次摘要兜底请求，不能算进全量节奏
      fullRefreshElapsedMs = performance.now() - fullRefreshStartedAt
    }
    if (!fullRateLimited) {
      refreshHallRecentClaimsIfDue()
      // 只有真正成功的全量才推进 60 秒最大陈旧窗口基准。
      if (fullRefreshConfirmed) await recordHallFullRefreshSuccess()
    }
  } catch {
    // 静默失败等下一轮
  } finally {
    hallRefreshing = false
    if (!hallUnmounted && fullRefreshElapsedMs !== null) {
      // 429 是限流不是慢请求：单独按 Retry-After 退避，不喂全量节奏判定。
      if (!fullRateLimited) {
        adjustHallFallbackInterval(succeeded, fullRefreshElapsedMs)
      }
    }
    if (hallRefreshQueued && !hallUnmounted) {
      hallRefreshQueued = false
      window.setTimeout(() => silentRefresh().catch(() => {}), 0)
    }
  }
}

// 管理员切换大厅排序（WS hall_sort_changed）：整批顺序已失效，但摘要聚合
// 数字可能完全没变，必须先作废旧基线再做一次全量对账；同时强制重拉站点设置，
// 让后台设置卡片和其它依赖设置的界面立即反映新值。
function refreshHallAfterSortChange() {
  hallDigestBaseline = null
  silentRefresh().catch(() => {})
  siteStore.fetchSettings(true)
}

// 新订单通知到达时立即更新可见大厅；若已有刷新在飞，排队补一次。
watch(() => notificationsStore.newOrderNotificationVersion, () => {
  silentRefresh().catch(() => {})
})

// 接单、取消、派单、抢单控制等状态变化会广播给所有在线大厅，
// 避免其他打手继续看到已经失效的订单卡片。
// 已在大厅当前 orders 缓存里的订单：applyOrderStateChange 已同步
// status/claim_status/claimed_count 三个决定大厅可见性的字段，卡片与统计
// 立即重算，不再发全量列表请求（高并发抢单时能省掉大量重复拉取）。
// 未知订单（别人刚发布、尚未加载进本页缓存）无法本地判断可见性，
// 保留 silentRefresh 兜底，避免漏掉新出现的可抢订单。
watch(() => chatStore.lastOrderStateChange, (change) => {
  if (!change) return
  // 大厅排序模式被管理员改动（WS hall_sort_changed）：本地缓存里的整批顺序
  // 已经失效，摘要聚合数字却可能毫无变化，必须作废旧基线并强制一次全量列表；
  // 同时强制刷新站点设置，保证后台设置卡片（以及其它可见开关）拿到最新值。
  if (change.hall_sort_changed) {
    refreshHallAfterSortChange()
    return
  }
  const knownInHall = orders.value.some((order) => Number(order.id) === Number(change.order_id))
  ordersStore.applyOrderStateChange(change)
  if (knownInHall) return
  silentRefresh().catch(() => {})
})

// 重连成功后补一次同步，覆盖断线期间错过的状态事件。
// 同时按 WS 状态切换轮询节奏：断了走秒级短兜底（拥塞时自动退避），恢复后回到对账间隔。
watch(() => chatStore.socketStatus, (status, previousStatus) => {
  if (status === 'connected' && previousStatus !== 'connected') {
    hallFallbackInterval = HALL_FALLBACK_INTERVAL
    silentRefresh().catch(() => {})
  }
  restartHallTimer()
})

// 登录后的大厅启动：拉订单、拉站点开关与今日已接单、拉聊天摘要、开自动刷新。
// 身份可能在挂载后才由后台 /auth/me 补全（守卫已不阻塞），挂载和补全两条路径都走这里。
async function startHallLifecycle() {
  if (hallUnmounted) return
  // 摘要基线/强制窗口/探测可用性/429 退避按本次挂载重建：旧挂载的状态与
  // 当前列表无关，不能把上一次的限流退避带进新首屏。
  hallDigestBaseline = null
  lastHallFullRefreshAt = 0
  hallDigestUnavailable = false
  hallDigestRetryAt = 0
  lastHallStatsRefreshAt = 0
  // 首屏这两条请求（列表 + 摘要）先发；2 秒内 watcher 的刷新请求合并到窗口后。
  hallStartupUntil = Date.now() + HALL_STARTUP_GRACE_MS
  hallRefreshQueued = false
  if (hallStartupRefreshTimer !== null) {
    window.clearTimeout(hallStartupRefreshTimer)
    hallStartupRefreshTimer = null
  }
  fetchOrders()
  // 顶部统计条全量数字：随摘要接口一起回来。首屏必须 include_stats=true；
  // 后续 2 秒兜底只在对账字段够用时 include_stats=false，按 30 秒补统计。
  requestHallDigest({ includeStats: true }).catch(() => {})
  // 站点设置决定「今日已接单」区块是否渲染；App 启动时已预取，这里基本直接命中缓存
  await siteStore.fetchSettings()
  if (hallRecentClaimsVisible.value) {
    lastRecentClaimsRefreshAt = Date.now()
    fetchRecentClaims().catch(() => {})
  }
  // 两个聊天请求互不依赖，并行发出，别串行拖慢大厅。
  // 会话列表只为订单卡片/大厅徽章服务，20 条即可（100 条服务端 ~310ms、
  // 20 条 ~76ms，跨境链路上白拿一截首屏时间）。
  await Promise.allSettled([
    chatStore.fetchConversations({ pageSize: 20 }),
    chatStore.fetchUnreadSummary(),
  ])
  // 页面可能在上面的弱网请求完成前已被卸载；卸载后绝不能复活大厅轮询，
  // 否则它会在“我的派单”继续拉全量订单并覆盖搜索结果。
  restartHallTimer()
}

onMounted(() => {
  hallUnmounted = false
  if (!countdownTimer) {
    countdownTimer = window.setInterval(() => {
      now.value = serverNow()
    }, 1000)
  }
  document.addEventListener('visibilitychange', handleHallVisibility)
  window.addEventListener('focus', handleHallVisibility)
  if (isAuthenticated.value) {
    startHallLifecycle()
  }
})

onUnmounted(() => {
  hallUnmounted = true
  // 基线一并作废：卸载后不许任何残留状态影响下一次挂载的兜底判断
  hallDigestBaseline = null
  lastHallFullRefreshAt = 0
  hallDigestUnavailable = false
  hallDigestRetryAt = 0
  lastHallStatsRefreshAt = 0
  if (countdownTimer) {
    window.clearInterval(countdownTimer)
    countdownTimer = null
  }
  if (hallResumeRefreshTimer) {
    window.clearTimeout(hallResumeRefreshTimer)
    hallResumeRefreshTimer = null
  }
  if (hallStartupRefreshTimer) {
    window.clearTimeout(hallStartupRefreshTimer)
    hallStartupRefreshTimer = null
  }
  hallStartupUntil = 0
  document.removeEventListener('visibilitychange', handleHallVisibility)
  window.removeEventListener('focus', handleHallVisibility)
  if (hallRefreshTimer) {
    window.clearInterval(hallRefreshTimer)
    hallRefreshTimer = null
  }
})
</script>

<template>
  <div class="page-shell order-hall-shell space-y-4 sm:space-y-5">
    <!-- 桌面：统计卡 + 发布 + 语音开关同一行。
         窄屏：统计卡独占一行；发布与语音开关在下一行两端对齐（justify-between），
         不再各占半行显得松散（老板 2026-12-12 反馈）。 -->
    <section class="flex flex-wrap items-stretch gap-2 sm:gap-3">
      <div class="hall-summary min-w-0 basis-full sm:basis-0 sm:flex-1" aria-label="大厅统计">
        <article v-for="item in hallStats" :key="item.key" class="hall-summary__item"><strong :class="item.tone">{{ item.value }}</strong><span>{{ item.label }}</span></article>
      </div>
      <!-- 窄屏按钮行容器：w-full + justify-between；sm 起改为内容宽度、回到统计卡右侧 -->
      <div class="flex w-full items-center justify-between gap-2 sm:w-auto sm:justify-end sm:gap-3">
        <router-link
          v-if="isAuthenticated && canPublish"
          :to="{ name: 'order-create' }"
          class="btn-primary flex shrink-0 items-center !px-5"
        >发布</router-link>
        <router-link
          v-else-if="isAuthenticated && publishApplyEnabled"
          :to="{ name: 'publish-permission' }"
          class="btn-secondary flex shrink-0 items-center !px-4 text-center text-xs leading-5 sm:!px-5 sm:text-sm"
        >申请发单权限</router-link>
        <span
          v-else-if="isAuthenticated"
          class="min-w-0 shrink rounded-tile border border-line-1 bg-surface-2 px-2 py-1 text-center text-[11px] leading-4 text-ink-2 sm:px-3 sm:text-xs"
        >发单权限未开通，请联系管理员</span>
      <!-- 新单播报语音开关：只静音新订单提示音，通知与卡片不受影响。
           老板 2026-12-12：去掉文字，做成圆形图标按钮，省下横向空间给统计卡。 -->
      <button
        v-if="isAuthenticated"
        type="button"
        class="hall-sound-toggle shrink-0"
        :class="newOrderSoundOn ? 'hall-sound-toggle--on' : 'hall-sound-toggle--off'"
        :aria-pressed="newOrderSoundOn ? 'true' : 'false'"
        :aria-label="newOrderSoundOn ? '新单语音播报：已开启，点击关闭' : '新单语音播报：已关闭，点击开启'"
        :title="newOrderSoundOn
          ? '新单语音播报：开（点击关闭）'
          : '新单语音播报：关（点击开启）'"
        :disabled="soundToggleSaving"
        data-test="hall-new-order-sound-toggle"
        @click="toggleNewOrderSound"
      >
        <svg
          v-if="newOrderSoundOn"
          class="h-5 w-5"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="1.9"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <path d="M11 5 6 9H3v6h3l5 4V5Z" />
          <path d="M15.5 8.5a5 5 0 0 1 0 7" />
          <path d="M18.5 6a8.5 8.5 0 0 1 0 12" />
        </svg>
        <svg
          v-else
          class="h-5 w-5"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="1.9"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <path d="M11 5 6 9H3v6h3l5 4V5Z" />
          <path d="m16 9 5 6" />
          <path d="m21 9-5 6" />
        </svg>
      </button>
      </div><!-- /窄屏按钮行 -->
    </section>

    <div v-if="error" class="message-error">{{ error }}</div>
    <div v-if="soundToggleError" class="message-error">{{ soundToggleError }}</div>

    <!-- 订单卡网格：桌面宽屏 3 列、中等屏幕 2 列、移动 1 列 -->
    <section
      v-if="loading && isAuthenticated && !hasHallOrders"
      class="grid grid-cols-1 gap-4 md:gap-3 md:grid-cols-2 xl:grid-cols-3"
      aria-busy="true"
    >
      <div v-for="n in 4" :key="`hall-skeleton-${n}`" class="skeleton-row">
        <div class="flex-1 space-y-3">
          <div class="skeleton-line h-6 w-28"></div>
          <div class="skeleton-line h-4 w-2/5"></div>
          <div class="skeleton-line h-3 w-3/5"></div>
        </div>
        <div class="space-y-3">
          <div class="skeleton-line ml-auto h-8 w-24"></div>
          <div class="skeleton-line ml-auto h-9 w-24"></div>
        </div>
      </div>
    </section>

    <section
      v-else-if="isAuthenticated && visibleOrders.length"
      class="grid grid-cols-1 gap-4 md:gap-3 md:grid-cols-2 xl:grid-cols-3"
      :aria-busy="loading"
    >
      <article
        v-for="order in visibleOrders"
        :key="order.id"
        :class="['catalog-card cursor-pointer hall-order-card !rounded-[12px] !p-4', { 'hall-order-card--full': isFullOrder(order) }]"
        @click="goToOrder(order.id)"
      >
        <!-- 层级：价格 + 状态徽标 → 标题（最多 2 行）→ 摘要 → 元信息 chips → 分隔线 → 归属与操作 -->
        <div class="flex flex-wrap items-start justify-between gap-x-3 gap-y-2">
          <p class="shrink-0 text-2xl font-semibold tabular-nums leading-7 text-price">{{ getPriceLabel(order) }}</p>
          <!-- 徽标组可换行：已抢空 / 拉黑限制 / 指定单 与价格并列时不互相挤 -->
          <div class="flex min-w-0 flex-wrap items-center justify-end gap-1.5">
            <span v-if="getDesignationBadgeLabel(order)" class="tag !bg-primary-soft !text-primary">{{ getDesignationBadgeLabel(order) }}</span>
            <span v-if="isFullOrder(order)" class="badge-cancelled shrink-0">已抢空</span>
            <!-- 看得见但接不了：拉黑与「保证金未达标」都走 accept_blocked，
                 但原因不同，徽标必须区分，否则会把保证金门槛误读成被拉黑。 -->
            <span v-else-if="order.accept_blocked" class="tag shrink-0 !bg-danger-soft !text-danger">{{ getAcceptBlockedBadge(order) }}</span>
            <span v-else-if="!isOrderClaimable(order)" :class="[getOrderDisplayBadgeClass(order), 'shrink-0']">{{ getOrderDisplayStatus(order) }}</span>
          </div>
        </div>

        <!-- 标题：最多 2 行；发单人统一放到卡片底部 chip 区，避免同一信息出现两次 -->
        <p v-if="order.title" class="mt-3 line-clamp-2 break-words text-base font-semibold leading-6 text-ink-1">{{ order.title }}</p>

        <!-- 摘要：2 行 line-clamp，13px 次要色，不截字导致句子断在半截 -->
        <p v-if="buildSummary(order)" class="mt-3 line-clamp-2 break-words text-[13px] leading-5 text-ink-2">{{ buildSummary(order) }}</p>

        <!-- 炸单赔偿 / 到账时效 / 当前情况：独立 chip 自动换行 -->
        <div v-if="getMetaChips(order).length" class="mt-3 flex flex-wrap items-center gap-1.5">
          <span v-for="chip in getMetaChips(order)" :key="chip.key" :class="getMetaChipClass(chip)">{{ chip.label }}</span>
        </div>

        <!-- 抢单倒计时：pending 显示「加载中」（服务端下一轮对账补精确倒计时），
             有剩余秒数时明确区分当前剩余与配置的总等待时长 -->
        <div v-if="getAcceptWaitView(order).pending" class="mt-2">
          <span class="tag !bg-surface-3 !text-ink-2">等待时间加载中</span>
        </div>
        <div v-else-if="getAcceptWaitView(order).label" class="mt-2">
          <span class="tag !bg-warning-soft !text-warning tabular-nums">{{ getAcceptWaitView(order).label }}</span>
        </div>

        <div v-if="getAttachment(order)" class="mt-3 overflow-hidden rounded-tile"><SignedImage :raw-url="getAttachment(order)" alt="订单附件" class="max-h-40 w-full rounded object-cover" /></div>

        <!-- 底栏：分隔线以上是订单主体信息，以下拆成「归属 chips」与「编号 + 时间 + 操作」两行 -->
        <div class="mt-4 border-t border-line-1 pt-3">
          <div class="flex flex-wrap items-center gap-2 text-[13px]">
            <span class="tag min-w-0 max-w-full !bg-surface-3 font-medium !text-ink-1 truncate">{{ order.game_name }}</span>
            <span
              v-if="getPublisherNickname(order)"
              class="tag min-w-0 max-w-full truncate !bg-info-soft !text-info"
              :title="getPublisherNickname(order)"
            >发单人 · {{ getPublisherNickname(order) }}</span>
            <span v-if="getOrderUnreadCount(order.id)" class="tag shrink-0 !bg-warning-soft !text-warning">
              消息 {{ getOrderUnreadCount(order.id) }}
            </span>
          </div>
          <div class="mt-3 flex items-center justify-between gap-3">
            <div class="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[12px] tabular-nums text-ink-3">
              <span class="shrink-0 whitespace-nowrap">#{{ order.id }}</span>
              <span class="shrink-0" aria-hidden="true">·</span>
              <span class="shrink-0 whitespace-nowrap">发布于 {{ formatShortDate(order.created_at) }}</span>
            </div>
            <button
              type="button"
              class="btn-ghost shrink-0 !min-h-[36px] !px-4 !py-1.5"
              @click.stop="goToOrder(order.id)"
            >
              查看详情 →
            </button>
          </div>
        </div>
      </article>
    </section>

    <!-- 空态：登录引导（大厅订单仅登录可见，GET /orders 需要登录） / 无订单 -->
    <section v-else-if="!isAuthenticated" class="surface-card">
      <div class="empty-state py-16">
        <div class="empty-state__icon" aria-hidden="true">
          <svg class="h-8 w-8" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">
            <rect x="4" y="10.5" width="16" height="9.5" rx="2.5" />
            <path d="M8 10.5V7.5a4 4 0 0 1 8 0v3" />
          </svg>
        </div>
        <h2 class="empty-state__title">登录后查看可抢订单</h2>
        <p class="empty-state__copy">大厅的实时订单仅对平台用户开放：登录后即可浏览全部待接订单，打手可直接抢单。</p>
        <div class="mt-5 flex gap-3">
          <router-link to="/login" class="btn-primary !px-6">登录</router-link>
          <router-link to="/register" class="btn-secondary !px-6">注册</router-link>
        </div>
      </div>
    </section>

    <section v-else class="empty-state">
      <div class="empty-state__icon" aria-hidden="true">🗂️</div>
      <h2 class="empty-state__title">暂无匹配的订单</h2>
      <p class="empty-state__copy">大厅当前只展示可抢订单，稍后回来看看新需求。</p>
    </section>

    <!-- 今日已接单（原分页位置）：收起时只留标题栏，查看后最多展开 100 条 -->
    <section v-if="hallRecentClaimsVisible" class="surface-card p-4 sm:p-5" aria-label="今日已接单">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <h2 class="text-base font-semibold text-ink-1">
          今日已接单
          <span class="tabular-nums text-ink-2">({{ formatCount(recentClaimsTotal) }})</span>
        </h2>
        <button
          type="button"
          class="btn-ghost !min-h-[36px] shrink-0 !px-4 !py-1.5"
          :disabled="!recentClaimsExpanded && !recentClaimsCanExpand"
          :aria-expanded="recentClaimsExpanded"
          @click="toggleRecentClaims"
        >
          {{ recentClaimsExpanded ? '收起' : '查看' }}
        </button>
      </div>

      <div v-if="recentClaimsExpanded && recentClaimsLoading && !recentClaims.length" class="mt-4 space-y-3" aria-busy="true">
        <div v-for="n in 3" :key="`recent-claim-skeleton-${n}`" class="skeleton-line h-10 w-full"></div>
      </div>
      <div v-else-if="recentClaimsExpanded && visibleRecentClaims.length" class="mt-4">
        <article
          v-for="claim in visibleRecentClaims"
          :key="claim.id"
          class="cursor-pointer border-t border-line-1 py-3 first:border-t-0 first:pt-0"
          @click="goToOrder(claim.order.id)"
        >
          <div class="flex items-start justify-between gap-3">
            <div class="min-w-0 flex-1">
              <div class="flex min-w-0 items-center gap-2">
                <p class="truncate text-[15px] font-semibold text-ink-1">{{ claim.order.title || `订单 #${claim.order.id}` }}</p>
                <span v-if="claim.order.is_designated" class="tag shrink-0 !bg-primary-soft !text-primary">指定单</span>
              </div>
              <p class="mt-1 truncate text-[13px] text-ink-2">{{ getRecentClaimMeta(claim) }}</p>
            </div>
            <div class="shrink-0 text-right">
              <p class="text-[15px] font-semibold tabular-nums text-price">{{ formatPrice(claim.order.price) }}</p>
              <p class="mt-1 text-xs tabular-nums text-ink-3" :title="`打手 ${claim.booster.username} 的保证金余额`">保证金 {{ formatPrice(claim.deposit_balance) }}</p>
            </div>
          </div>
        </article>
      </div>
      <p v-else-if="recentClaimsExpanded && !recentClaimsLoading" class="mt-4 text-[13px] text-ink-3">今天暂无接单记录</p>
    </section>

    <!-- 每日排行榜：可拖动悬浮球，点开看前 30 名与自己的名次/差额 -->
    <LeaderboardWidget v-if="isAuthenticated" />
  </div>
</template>

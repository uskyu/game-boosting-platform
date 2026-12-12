const priceFormatter = new Intl.NumberFormat('zh-CN', {
  style: 'currency',
  currency: 'CNY',
  minimumFractionDigits: 0,
  maximumFractionDigits: 2,
})

const fixedPriceFormatter = new Intl.NumberFormat('zh-CN', {
  style: 'currency',
  currency: 'CNY',
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
})

const DISPLAY_TIME_ZONE = 'Asia/Shanghai'

const shortDateFormatter = new Intl.DateTimeFormat('zh-CN', {
  timeZone: DISPLAY_TIME_ZONE,
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
})

const fullDateFormatter = new Intl.DateTimeFormat('zh-CN', {
  timeZone: DISPLAY_TIME_ZONE,
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
})

const dateFormatter = new Intl.DateTimeFormat('zh-CN', {
  timeZone: DISPLAY_TIME_ZONE,
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
})

const countFormatter = new Intl.NumberFormat('zh-CN')

export function parseDate(value) {
  if (!value) {
    return null
  }

  const raw = String(value).trim()
  // MySQL DATETIME API 值没有 offset，当前数据库约定保存上海墙钟时间；
  // 先按 Asia/Shanghai 解释，再交给 Intl 的上海时区 formatter，避免少/多 8 小时。
  const hasExplicitZone = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw)
  const parsed = hasExplicitZone
    ? new Date(raw)
    : /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?$/.test(raw)
      ? new Date(`${raw.replace(' ', 'T')}+08:00`)
      : new Date(raw)
  return Number.isNaN(parsed.getTime()) ? null : parsed
}

export function formatPrice(value) {
  const numericValue = Number(value ?? 0)
  return priceFormatter.format(Number.isNaN(numericValue) ? 0 : numericValue)
}

/**
 * 订单价格统一展示：仅当 price_min 与 price_max 都存在且不相等时显示区间，
 * 否则显示单一价 price（后端单一价会把 min/max 冗余存成同值，需按单一价显示）。
 */
export function formatOrderPrice(order) {
  if (!order) return formatPrice(0)
  const min = order.price_min ?? order.min_price
  const max = order.price_max ?? order.max_price
  if (min != null && max != null && Number(min) !== Number(max)) {
    return `${formatPrice(min)} ~ ${formatPrice(max)}`
  }
  return formatPrice(order.price ?? min ?? max ?? 0)
}

export function formatShortDate(value) {
  const parsed = parseDate(value)
  return parsed ? shortDateFormatter.format(parsed) : '未记录'
}

export function formatDateTime(value) {
  const parsed = parseDate(value)
  return parsed ? fullDateFormatter.format(parsed) : '未记录'
}

export function formatDate(value) {
  const parsed = parseDate(value)
  return parsed ? dateFormatter.format(parsed) : '未记录'
}

/**
 * 接单等待剩余秒数：基于 accept_available_at（ISO 8601 UTC）与当前时间求差。
 * 返回 0 表示可立即接单（字段为空 / 非法 / 已过期）；否则返回向上取整的剩余秒数。
 * 必须用服务器时间，接单闸门以服务端时钟为准，设备时钟偏差会误导用户。
 */
export function getAcceptWaitSeconds(availableAt, now = serverNow()) {
  if (!availableAt) return 0
  const target = new Date(availableAt)
  if (Number.isNaN(target.getTime())) return 0
  const diff = target.getTime() - now
  return diff > 0 ? Math.ceil(diff / 1000) : 0
}

/**
 * 订单接单等待展示状态：等待中、等待已结束、无需等待，或等待时间尚未计算。
 * ``pending`` 表示服务端还没按当前查看者算好等待时间（如 WS 新单卡片、详情预填
 * 的快照），此时字段缺失 **不能**当成「无需等待」；该状态只用于前端文案，
 * 接单权限仍由服务端校验。
 */
export function getAcceptWaitMeta(order, now = serverNow()) {
  if (order?.accept_window_pending) {
    return { remaining: 0, total: 0, state: 'pending' }
  }
  const configuredWait = Number(order?.accept_wait_seconds)
  const total = Number.isFinite(configuredWait) && configuredWait > 0 ? Math.floor(configuredWait) : 0
  const remaining = getAcceptWaitSeconds(order?.accept_available_at, now)
  const state = remaining > 0 ? 'waiting' : total > 0 ? 'ready' : 'available'
  return { remaining, total, state }
}

// ── 服务器时钟校准 ──
// 设备本地时钟可能偏差数秒（老板反馈配置 25 秒却显示 20 秒即此原因）。
// 每个响应的 HTTP Date 头是服务器当前时间（仅到秒），用它与本机时间求偏移，
// 倒计时统一以 serverNow() 为准。Date 头按半秒取中，误差 ≤0.5 秒。
let serverClockOffsetMs = 0
let lastServerSyncAt = 0

export function syncServerTime(dateHeader) {
  if (!dateHeader) return false
  const serverMs = Date.parse(dateHeader)
  if (!Number.isFinite(serverMs)) return false
  const localMs = Date.now()
  if (localMs - lastServerSyncAt < 1000) return false
  lastServerSyncAt = localMs
  serverClockOffsetMs = serverMs + 500 - localMs
  return true
}

export function serverNow() {
  return Date.now() + serverClockOffsetMs
}

// 仅供单测复位时钟偏移
export function resetServerClock() {
  serverClockOffsetMs = 0
  lastServerSyncAt = 0
}

/**
 * 距离目标时间的倒计时分解（小时/分/秒），供「x 自动入账」倒计时展示。
 * 返回 null 表示已到点或时间无效，调用方回落到普通文案。
 */
export function getDueCountdownParts(dueAt, now = serverNow()) {
  if (!dueAt) return null
  const target = new Date(dueAt)
  if (Number.isNaN(target.getTime())) return null
  const diffMs = target.getTime() - now
  if (diffMs <= 0) return null
  const totalSeconds = Math.ceil(diffMs / 1000)
  const hours = Math.floor(totalSeconds / 3600)
  const minutes = Math.floor((totalSeconds % 3600) / 60)
  const seconds = totalSeconds % 60
  return { hours, minutes, seconds }
}

/**
 * 格式化「距离自动结算还剩多久」：1小时03分 / 5分08秒 / 45秒；到点返回 null。
 */
export function formatDueCountdown(dueAt, now = serverNow()) {
  const parts = getDueCountdownParts(dueAt, now)
  if (!parts) return null
  if (parts.hours > 0) return `${parts.hours}小时${String(parts.minutes).padStart(2, '0')}分`
  if (parts.minutes > 0) return `${parts.minutes}分${String(parts.seconds).padStart(2, '0')}秒`
  return `${parts.seconds}秒`
}

export function formatCount(value) {
  const numericValue = Number(value ?? 0)
  return countFormatter.format(Number.isNaN(numericValue) ? 0 : numericValue)
}

/**
 * 结账时效展示（如 1天 / 12小时 / 立即结算）。
 *
 * ``null`` / ``undefined`` / ``''`` = 该档留空 → 返回空串（调用方自行显示
 * 「按订单时效」）。**不能**让 null 走 Number() —— ``Number(null) === 0``
 * 会被判成「立即结算」，把留空档位错显成立即结算（老板 2026-10-18 报的 bug）。
 */
export function formatSettlementDelay(hoursRaw) {
  if (hoursRaw === null || hoursRaw === undefined || hoursRaw === '') return ''
  const hours = Number(hoursRaw)
  if (!Number.isFinite(hours) || hours < 0) return ''
  if (hours === 0) return '立即结算'
  const days = Math.floor(hours / 24)
  const remainingHours = hours % 24
  if (days > 0 && remainingHours > 0) return `${days}天${remainingHours}小时`
  if (days > 0) return `${days}天`
  return `${hours}小时`
}

/**
 * 到账时效展示：X天Y小时（如 1天 / 12小时 / 1天12小时 / 3天）。
 *
 * 两个字段都为空 = **发布时没填**，此时按默认 3 天展示，而不是返回空串：
 * 返回空串会让「到账时效」整块被 v-if 隐藏，用户看到的是"这个订单没有到账
 * 时间"（老板 2026-10-18 反馈的正是这个）。后端 ``DEFAULT_PAYOUT_DELAY_DAYS``
 * 对同样输入做兜底，两处口径必须一致。
 *
 * 需要区分"显式填了 3 天"和"没填按默认 3 天"时用 ``payoutDelayInfo``。
 */
export function formatPayoutDelay(order) {
  return payoutDelayInfo(order).text
}

/**
 * 到账时效明细：``{ text, isDefault }``。
 *
 * ``isDefault=true`` 表示订单两个字段都为空、展示的是默认 3 天（供界面标注
 * 「默认」）。显式填写时按填写值展示。
 */
export function payoutDelayInfo(order) {
  const days = Number(order?.payout_delay_days)
  const hours = Number(order?.payout_delay_hours)
  const hasDays = Number.isFinite(days) && days > 0
  const hasHours = Number.isFinite(hours) && hours > 0
  if (!hasDays && !hasHours) {
    return { text: `${DEFAULT_PAYOUT_DELAY_DAYS}天`, isDefault: true }
  }
  const daysText = hasDays ? `${days}天` : ''
  const hoursText = hasHours ? `${hours}小时` : ''
  return { text: `${daysText}${hoursText}`, isDefault: false }
}

/**
 * 到账时效默认值（天）：发布/编辑订单时两端都留空即采用该默认。
 *
 * 老板 2026-10-18：发单不填到账时效按 3 天算。前端预填这个值让发布人看得见，
 * 后端 `DEFAULT_PAYOUT_DELAY_DAYS` 对同样输入做兜底（两处必须保持一致）。
 */
export const DEFAULT_PAYOUT_DELAY_DAYS = 3

/**
 * 到账时效表单解析：两个 number input（天 0-30，小时 0-23）→ payload。
 * 返回 { days, hours }（null = 未设置，由后端回落到默认 3 天）或 { error }。
 */
export function parsePayoutDelay(daysRaw, hoursRaw) {
  const daysEmpty = daysRaw === '' || daysRaw == null
  const hoursEmpty = hoursRaw === '' || hoursRaw == null
  if (daysEmpty && hoursEmpty) return { days: null, hours: null }
  const days = daysEmpty ? 0 : Number(daysRaw)
  const hours = hoursEmpty ? 0 : Number(hoursRaw)
  if (!Number.isInteger(days) || days < 0 || days > 30) {
    return { error: '到账天数需为 0-30 的整数' }
  }
  if (!Number.isInteger(hours) || hours < 0 || hours > 23) {
    return { error: '到账小时需为 0-23 的整数' }
  }
  if (days === 0 && hours === 0) {
    return { error: `到账时效需至少设置天数或小时数（不填按默认 ${DEFAULT_PAYOUT_DELAY_DAYS} 天）` }
  }
  return { days: daysEmpty ? null : days, hours: hoursEmpty ? null : hours }
}

/** 固定两位小数的金额展示（¥138.00）：服务费三段拆分场景使用。 */
export function formatMoneyFixed(value) {
  const numericValue = Number(value ?? 0)
  return fixedPriceFormatter.format(Number.isNaN(numericValue) ? 0 : numericValue)
}

/**
 * 秒数 → 人话耗时。后台嫌疑排查用：老板要一眼看懂每段花了多久，
 * 不接受 "3725s" 这种裸秒数。
 *
 *   45     → 45秒
 *   95     → 1分35秒
 *   3725   → 1小时2分
 *   90000  → 1天1小时
 *
 * 精度按量级递减：超过 1 小时不再给秒（噪声），超过 1 天不再给分。
 * ``null`` / 非法 / 负数返回 ``—``，调用方不必自己判空。
 */
export function formatDurationSeconds(seconds) {
  if (seconds == null || seconds === '') return '—'
  const total = Number(seconds)
  if (!Number.isFinite(total) || total < 0) return '—'
  const rounded = Math.round(total)
  if (rounded < 60) return `${rounded}秒`

  const minutes = Math.floor(rounded / 60)
  const restSeconds = rounded % 60
  if (minutes < 60) {
    return restSeconds ? `${minutes}分${restSeconds}秒` : `${minutes}分`
  }

  const hours = Math.floor(minutes / 60)
  const restMinutes = minutes % 60
  if (hours < 24) {
    return restMinutes ? `${hours}小时${restMinutes}分` : `${hours}小时`
  }

  const days = Math.floor(hours / 24)
  const restHours = hours % 24
  return restHours ? `${days}天${restHours}小时` : `${days}天`
}

/**
 * 时间轴上两个节点之间的等待时长，附带语义提示。
 * 只在「间隔明显异常」时给提示语，避免每段都堆标签。
 */
export function timelineGapHint(key, gapSeconds) {
  if (gapSeconds == null) return ''
  const seconds = Number(gapSeconds)
  if (!Number.isFinite(seconds)) return ''
  if (key === 'claimed') {
    // 发布→接单：秒接说明是盯着大厅抢单，也可能是脚本
    if (seconds <= 5) return '秒接'
    return ''
  }
  if (key === 'delivered') {
    if (seconds <= 300) return '极快交付'
    if (seconds <= 1800) return '很快'
    return ''
  }
  if (key === 'settled') {
    if (seconds <= 60) return '秒结'
    return ''
  }
  return ''
}

/** 费率百分比展示：8 → "8%"，8.5 → "8.5%"；0 / 非法 → 空串。 */
export function formatFeeRate(ratePercent) {
  const rate = Number(ratePercent)
  if (!Number.isFinite(rate) || rate <= 0) return ''
  return `${Number(rate.toFixed(2))}%`
}

/**
 * 服务费拆分预览（仅创建/编辑页实时预览用）。
 * 权威数字以后端 OrderResponse.service_fee_amount / net_amount 为准
 * （后端同为分位四舍五入，与本函数口径一致）。ratePercent 为百分数（8 = 8%）。
 */
export function serviceFeeBreakdown(price, ratePercent) {
  const amount = Number(price)
  const rate = Number(ratePercent)
  if (!Number.isFinite(amount) || amount <= 0) {
    return { ratePercent: 0, fee: 0, net: 0 }
  }
  if (!Number.isFinite(rate) || rate <= 0) {
    return { ratePercent: 0, fee: 0, net: amount }
  }
  const fee = Math.round(((amount * rate) / 100) * 100) / 100
  const net = Math.round((amount - fee) * 100) / 100
  return { ratePercent: rate, fee, net }
}

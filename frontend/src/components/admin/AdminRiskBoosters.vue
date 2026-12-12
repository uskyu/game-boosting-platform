<script setup>
/**
 * 嫌疑打手 / 订单反查（老板 2026-12-11 提需求，2026-12-12 重构）。
 *
 * 老板的真实用法只有两种：
 *   1. 拿到一个订单号 → 这单谁接的、他有没有问题、每一步花了多久；
 *   2. 拿到一个打手 ID → 他接过哪些单、每单节奏如何。
 *
 * 所以界面只留一个搜索框 + 一处结果，**不暴露阈值参数**：撤销率/样本数/
 * 扣款次数这些是算法口径，老板看不懂也用不上（2026-12-12 明确要求删掉）。
 * 阈值全部使用后端默认值，只保留「统计窗口」一个可调项。
 *
 * 结果区核心是时间轴：发布 → 接单 → 交付 → 审核 → 结算，每个节点给绝对
 * 时间，节点之间给耗时（formatDurationSeconds 转成人话）。异常节奏（秒接、
 * 极快交付）直接标红标出来，不再让管理员自己拿时间戳相减。
 *
 * 设计取向（刻意为之，改前先看）：
 * - 只读：本页不做任何封禁操作，处置跳转到用户管理手动确认，避免误判掐断
 *   真实打手收入。
 * - 规则分开列、不合成总分：极快交付（疑似假交付）与撤销/扣款密集（履约
 *   质量差）是两类问题，合成一个分数会互相稀释。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import api from '@/utils/api'
import { formatDateTime, formatDurationSeconds, formatMoneyFixed, timelineGapHint } from '@/utils/display'

const router = useRouter()

const DAY_OPTIONS = [
  { value: 7, label: '近 7 天' },
  { value: 30, label: '近 30 天' },
  { value: 90, label: '近 90 天' },
]

const days = ref(30)
const onlyHits = ref(true)
const items = ref([])
const loading = ref(false)
const error = ref('')
const meta = ref({
  scanned_boosters: 0,
  total: 0,
  rule_labels: {},
  fast_delivery_seconds: 300,
})

// ── 统一搜索：一个输入框，自动识别「订单号」还是「打手 ID」──
// 输入约定：
//   120 / 订单120 / O120  → 按订单号查
//   B22 / 打手22          → 按打手 ID 查
const lookupInput = ref('')
const lookupLoading = ref(false)
const lookupError = ref('')
const lookupResult = ref(null)
// 'order' | 'booster' | null
const lookupKind = ref(null)

// 打手反查的接单列表：状态筛选与分页
const boosterClaimFilter = ref('')
const boosterClaimPage = ref(1)
const BOOSTER_CLAIM_PAGE_SIZE = 20

const BOOSTER_STATUS_OPTIONS = [
  { value: '', label: '全部状态' },
  { value: 'CLAIMED', label: '进行中' },
  { value: 'DELIVERED', label: '已交付待审核' },
  { value: 'SETTLED', label: '已结算' },
  { value: 'CANCELLED', label: '已撤销' },
]

async function runLookup() {
  const rawInput = String(lookupInput.value || '').trim()
  if (!rawInput) return

  let forced = null
  let raw = rawInput
  const boosterPrefix = rawInput.match(/^(?:b|B|打手)\s*#?(\d+)$/)
  const orderPrefix = rawInput.match(/^(?:o|O|订单)\s*#?(\d+)$/)
  if (boosterPrefix) {
    forced = 'booster'
    raw = boosterPrefix[1]
  } else if (orderPrefix) {
    forced = 'order'
    raw = orderPrefix[1]
  } else {
    raw = rawInput.replace(/^#/, '')
  }

  if (!/^\d+$/.test(raw)) {
    lookupError.value = '请输入数字：订单号直接输（如 120），查打手加前缀（如 B22）'
    lookupResult.value = null
    lookupKind.value = null
    return
  }

  const kind = forced || 'order'
  lookupLoading.value = true
  lookupError.value = ''
  lookupResult.value = null
  lookupKind.value = null
  boosterClaimPage.value = 1
  try {
    if (kind === 'booster') {
      const response = await api.get('/admin/risk/booster-lookup', {
        params: {
          booster_id: Number(raw),
          days: days.value,
          status: boosterClaimFilter.value || undefined,
          page: 1,
          page_size: BOOSTER_CLAIM_PAGE_SIZE,
        },
      })
      lookupResult.value = response.data
      lookupKind.value = 'booster'
    } else {
      const response = await api.get('/admin/risk/order-lookup', {
        params: { order_id: Number(raw), days: days.value },
      })
      lookupResult.value = response.data
      lookupKind.value = 'order'
    }
  } catch (err) {
    const code = err?.response?.status
    if (code === 404) {
      lookupError.value = kind === 'booster'
        ? `用户 #${raw} 不存在`
        : `订单 #${raw} 不存在`
    } else {
      lookupError.value = err?.message || '查询失败，请稍后重试'
    }
  } finally {
    lookupLoading.value = false
  }
}

// 打手结果里切状态 / 翻页：只重拉列表，不重复算画像
async function reloadBoosterClaims(page = 1) {
  if (lookupKind.value !== 'booster' || !lookupResult.value) return
  lookupLoading.value = true
  try {
    const response = await api.get('/admin/risk/booster-lookup', {
      params: {
        booster_id: lookupResult.value.booster_id,
        days: days.value,
        status: boosterClaimFilter.value || undefined,
        page,
        page_size: BOOSTER_CLAIM_PAGE_SIZE,
      },
    })
    lookupResult.value = response.data
    boosterClaimPage.value = page
  } catch (err) {
    lookupError.value = err?.message || '加载接单列表失败'
  } finally {
    lookupLoading.value = false
  }
}

function clearLookup() {
  lookupInput.value = ''
  lookupResult.value = null
  lookupKind.value = null
  lookupError.value = ''
  boosterClaimFilter.value = ''
  boosterClaimPage.value = 1
}

function goOrderDetail(orderId) {
  if (!orderId) return
  router.push({ name: 'order-detail', params: { id: orderId } })
}

// 反查结果里"值得注意"的信号
function lookupFlags(claim) {
  const flags = []
  if (claim.hit_rules?.length) flags.push('命中风险规则')
  if (Number(claim.penalty_on_this_order || 0) > 0) flags.push('本单已扣款')
  if (claim.delivery_rejection_reason) flags.push('交付被驳回')
  if (claim.claim_status === 'CANCELLED') flags.push('名额已撤销')
  const secs = claim.claim_to_deliver_seconds
  if (secs != null && secs <= meta.value.fast_delivery_seconds) flags.push('极快交付')
  return flags
}

// 时间轴节点：未到达的节点灰显，异常间隔标红
function timelineSteps(timeline) {
  return timeline?.steps || []
}

// 该步耗时是否要标红（异常快）
function isSuspiciousGap(step) {
  if (step.gap_seconds == null) return false
  return Boolean(timelineGapHint(step.key, step.gap_seconds))
}

// 时间倒流（人工修过 created_at 的老单）：显式提示，不要让人以为是没数据
function isAnomalousStep(step) {
  return Boolean(step.anomalous)
}

// 请求序号：快速切换条件时，旧响应的慢返回不能覆盖新结果。
let requestSeq = 0

// 展开中的打手（证据下钻）：key 是 booster_id
const expanded = ref(new Set())
const evidence = ref({})
const evidenceLoading = ref({})

const ruleLabels = computed(() => meta.value.rule_labels || {})

async function fetchList() {
  const seq = (requestSeq += 1)
  loading.value = true
  error.value = ''
  try {
    // 阈值全部走后端默认口径，界面不再暴露（老板 2026-12-12 要求）。
    const response = await api.get('/admin/risk/boosters', {
      params: {
        days: days.value,
        only_hits: onlyHits.value,
        limit: 100,
      },
    })
    if (seq !== requestSeq) return
    const data = response.data || {}
    items.value = Array.isArray(data.items) ? data.items : []
    meta.value = {
      scanned_boosters: Number(data.scanned_boosters || 0),
      total: Number(data.total || 0),
      rule_labels: data.rule_labels || {},
      fast_delivery_seconds: Number(data.fast_delivery_seconds || 300),
    }
  } catch (err) {
    if (seq !== requestSeq) return
    // 失败不保留上一批数据，避免把旧结果误当新条件的结论
    items.value = []
    error.value = err?.message || '嫌疑列表加载失败'
  } finally {
    if (seq === requestSeq) loading.value = false
  }
}

async function toggleEvidence(row) {
  const id = row.booster_id
  if (expanded.value.has(id)) {
    expanded.value.delete(id)
    expanded.value = new Set(expanded.value)
    return
  }
  expanded.value = new Set(expanded.value).add(id)
  if (evidence.value[id]) return
  evidenceLoading.value = { ...evidenceLoading.value, [id]: true }
  try {
    const response = await api.get(`/admin/risk/boosters/${id}/evidence`, {
      params: { days: days.value },
    })
    evidence.value = { ...evidence.value, [id]: response.data?.items || [] }
  } catch (err) {
    evidence.value = { ...evidence.value, [id]: [] }
    error.value = err?.message || '证据明细加载失败'
  } finally {
    evidenceLoading.value = { ...evidenceLoading.value, [id]: false }
  }
}

function evidenceFor(row) {
  return evidence.value[row.booster_id] || []
}

function hitRuleLabel(key) {
  return ruleLabels.value[key] || key
}

function rateLabel(value) {
  return `${Math.round(Number(value || 0) * 1000) / 10}%`
}

function goUserDetail(row) {
  // 处置走既有用户管理：不在这里直接封禁，避免误判误伤。
  router.push({ name: 'admin', query: { tab: 'users', query: row.username } })
}

onMounted(fetchList)
</script>

<template>
  <section class="surface-card p-4 sm:p-5">
    <!-- 工具条：搜索 + 时间窗 + 只看命中，一行装下。 -->
    <div class="flex flex-wrap items-center gap-2">
      <div class="flex min-w-0 flex-1 items-center gap-2">
        <input
          id="risk-lookup"
          v-model="lookupInput"
          type="text"
          class="input min-h-[38px] min-w-0 flex-1 sm:max-w-[18rem]"
          placeholder="订单号，或 B+打手ID（如 B22）"
          @keyup.enter="runLookup"
        />
        <button
          type="button"
          class="btn-primary shrink-0 !px-4 !py-1.5 text-xs"
          :disabled="lookupLoading || !lookupInput.trim()"
          @click="runLookup"
        >{{ lookupLoading ? '查询中' : '查询' }}</button>
        <button
          v-if="lookupResult || lookupError"
          type="button"
          class="btn-ghost shrink-0 !px-2 !py-1.5 text-xs"
          @click="clearLookup"
        >清空</button>
      </div>
      <select v-model.number="days" class="input min-h-[38px] shrink-0 text-xs sm:w-28" aria-label="统计窗口" @change="fetchList">
        <option v-for="option in DAY_OPTIONS" :key="option.value" :value="option.value">{{ option.label }}</option>
      </select>
      <button
        type="button"
        :class="onlyHits ? 'filter-pill-active' : 'filter-pill'"
        class="shrink-0 text-xs"
        :aria-pressed="onlyHits"
        @click="onlyHits = !onlyHits; fetchList()"
      >{{ onlyHits ? '只看命中' : '全部' }}</button>
      <button type="button" class="btn-secondary shrink-0 !px-3 !py-1.5 text-xs" :disabled="loading" @click="fetchList">
        {{ loading ? '…' : '刷新' }}
      </button>
    </div>

    <div v-if="error" class="message-error mt-2 text-xs">{{ error }}</div>
    <div v-if="lookupError" class="message-error mt-2 text-xs">{{ lookupError }}</div>

    <!-- ============ 订单反查结果 ============ -->
    <div v-if="lookupKind === 'order' && lookupResult" class="mt-3 rounded-tile border border-line-1 bg-surface-2 p-3">
      <!-- 订单头：单号 / 标题 / 金额 / 状态 / 发单人 -->
      <div class="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs">
        <button type="button" class="tabular-nums font-semibold text-primary hover:underline" @click="goOrderDetail(lookupResult.order.id)">
          #{{ lookupResult.order.id }}
        </button>
        <span class="text-[13px] font-semibold text-ink-1">{{ lookupResult.order.title || lookupResult.order.game_name }}</span>
        <span class="tabular-nums text-ink-1">{{ formatMoneyFixed(lookupResult.order.price) }}</span>
        <span class="tag">{{ lookupResult.order.status_label }}</span>
        <span v-if="lookupResult.order.max_claims > 1" class="text-ink-3">
          名额 {{ lookupResult.order.claimed_count }}/{{ lookupResult.order.max_claims }}
        </span>
      </div>
      <div class="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] text-ink-3">
        <span>发单人 {{ lookupResult.order.publisher_name || '—' }}<template v-if="lookupResult.order.publisher_id">（ID {{ lookupResult.order.publisher_id }}）</template></span>
        <span class="tabular-nums">发布于 {{ formatDateTime(lookupResult.order.created_at) }}</span>
      </div>

      <p v-if="!lookupResult.has_claim" class="mt-2 text-xs text-ink-3">该订单还没有人接单。</p>

      <!-- 每个接单名额一块：时间轴 + 本单结论 + 历史画像 -->
      <div
        v-for="claim in lookupResult.claims"
        :key="claim.booster_id"
        class="mt-3 border-t border-line-1 pt-3 first:border-0 first:pt-0"
      >
        <!-- 打手 + 风险标 -->
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex min-w-0 flex-wrap items-center gap-1.5 text-xs">
            <span class="text-[13px] font-semibold text-ink-1">{{ claim.booster_name }}</span>
            <span class="text-ink-3">ID {{ claim.booster_id }}</span>
            <span class="tag">{{ claim.claim_status_label }}</span>
            <span v-for="flag in lookupFlags(claim)" :key="flag" class="tag !bg-danger-soft !text-danger">{{ flag }}</span>
          </div>
          <button type="button" class="btn-ghost btn-compact" @click="goUserDetail({ booster_id: claim.booster_id, username: claim.booster_name })">用户管理 →</button>
        </div>

        <!-- 时间轴：发布 → 接单 → 交付 → 审核 → 结算 -->
        <ol class="mt-2.5 space-y-0">
          <li
            v-for="(step, index) in timelineSteps(claim.timeline)"
            :key="step.key"
            class="flex items-start gap-2"
          >
            <!-- 左侧圆点与竖线 -->
            <div class="flex shrink-0 flex-col items-center self-stretch">
              <span
                class="mt-1 h-2 w-2 rounded-full"
                :class="step.at ? (isSuspiciousGap(step) ? 'bg-danger' : 'bg-primary') : 'bg-line-2'"
              />
              <span v-if="index < timelineSteps(claim.timeline).length - 1" class="w-px flex-1 bg-line-1" />
            </div>
            <!-- 节点内容 -->
            <div class="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2 gap-y-0 pb-2.5 text-[11px]">
              <span class="w-14 shrink-0" :class="step.at ? 'text-ink-2' : 'text-ink-3'">{{ step.label }}</span>
              <span class="tabular-nums" :class="step.at ? 'text-ink-1' : 'text-ink-3'">
                {{ step.at ? formatDateTime(step.at) : '未到达' }}
              </span>
              <span
                v-if="step.anomalous"
                class="rounded-[4px] bg-warning-soft px-1.5 py-px text-warning"
              >时间早于上一节点</span>
              <span
                v-else-if="step.gap_seconds != null"
                class="tabular-nums rounded-[4px] px-1.5 py-px"
                :class="isSuspiciousGap(step) ? 'bg-danger-soft font-semibold text-danger' : 'bg-surface-3 text-ink-2'"
              >
                +{{ formatDurationSeconds(step.gap_seconds) }}
                <template v-if="timelineGapHint(step.key, step.gap_seconds)"> · {{ timelineGapHint(step.key, step.gap_seconds) }}</template>
              </span>
            </div>
          </li>
        </ol>

        <!-- 总周期 -->
        <p v-if="claim.timeline?.total_seconds != null" class="mt-0.5 text-[11px] text-ink-3">
          全流程耗时 <span class="font-semibold tabular-nums text-ink-1">{{ formatDurationSeconds(claim.timeline.total_seconds) }}</span>
        </p>

        <!-- 本单事实：扣款 / 驳回 -->
        <div class="mt-1.5 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] tabular-nums">
          <span v-if="Number(claim.penalty_on_this_order || 0) > 0" class="font-semibold text-danger">
            本单已扣 {{ formatMoneyFixed(claim.penalty_on_this_order) }}
          </span>
          <span v-if="claim.approved_deduction && Number(claim.approved_deduction) > 0" class="text-danger">
            审核扣赔偿 {{ formatMoneyFixed(claim.approved_deduction) }}
          </span>
          <span v-if="claim.delivery_rejection_reason" class="text-warning">
            交付被驳回：{{ claim.delivery_rejection_reason }}<template v-if="claim.delivery_rejected_at">（{{ formatDateTime(claim.delivery_rejected_at) }}）</template>
          </span>
        </div>

        <!-- 历史画像 -->
        <div class="mt-1.5 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] tabular-nums text-ink-3">
          <span class="text-ink-2">近{{ lookupResult.profile_days }}天画像</span>
          <span>接单 {{ claim.total_claims }}</span>
          <span :class="claim.cancelled_claims ? 'text-danger' : ''">撤销 {{ claim.cancelled_claims }}（{{ rateLabel(claim.cancel_rate) }}）</span>
          <span :class="claim.penalty_count ? 'text-danger' : ''">扣款 {{ claim.penalty_count }}次 {{ formatMoneyFixed(claim.penalty_amount) }}</span>
          <span>售后 {{ claim.after_sale_count }}</span>
          <span>极快交付 {{ claim.fast_delivery_count }}</span>
          <span>保证金 {{ formatMoneyFixed(claim.deposit_balance) }}</span>
          <span>信用 {{ claim.credit_score ?? '—' }}</span>
          <span v-for="label in claim.hit_rule_labels" :key="`l-${label}`" class="tag !bg-danger-soft !text-danger">{{ label }}</span>
        </div>
      </div>
    </div>

    <!-- ============ 打手反查结果 ============ -->
    <div v-if="lookupKind === 'booster' && lookupResult" class="mt-3 rounded-tile border border-line-1 bg-surface-2 p-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex flex-wrap items-center gap-2 text-xs">
          <span class="text-[13px] font-semibold text-ink-1">{{ lookupResult.username }}</span>
          <span class="text-ink-3">ID {{ lookupResult.booster_id }}</span>
          <span v-for="label in lookupResult.hit_rule_labels" :key="label" class="tag !bg-danger-soft !text-danger">{{ label }}</span>
        </div>
        <button type="button" class="btn-ghost btn-compact" @click="goUserDetail({ booster_id: lookupResult.booster_id, username: lookupResult.username })">用户管理 →</button>
      </div>
      <div class="mt-1.5 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] tabular-nums text-ink-2">
        <span>近{{ lookupResult.profile_days }}天：接单 {{ lookupResult.total_claims }}</span>
        <span :class="lookupResult.cancelled_claims ? 'text-danger' : ''">撤销 {{ lookupResult.cancelled_claims }}（{{ rateLabel(lookupResult.cancel_rate) }}）</span>
        <span>扣款 {{ lookupResult.penalty_count }}次 {{ formatMoneyFixed(lookupResult.penalty_amount) }}</span>
        <span>售后 {{ lookupResult.after_sale_count }}</span>
        <span>极快 {{ lookupResult.fast_delivery_count }}</span>
        <span>保证金 {{ formatMoneyFixed(lookupResult.deposit_balance) }}</span>
        <span>信用 {{ lookupResult.credit_score ?? '—' }}</span>
      </div>

      <div class="mt-2 flex flex-wrap items-center gap-2">
        <select v-model="boosterClaimFilter" class="input min-h-[32px] w-32 text-xs" aria-label="接单状态" @change="reloadBoosterClaims(1)">
          <option v-for="o in BOOSTER_STATUS_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option>
        </select>
        <span class="text-[11px] text-ink-3">共 {{ lookupResult.claims_total }} 条（含历史，不限窗口）</span>
        <template v-if="lookupResult.claims_total > BOOSTER_CLAIM_PAGE_SIZE">
          <button type="button" class="btn-ghost btn-compact" :disabled="boosterClaimPage <= 1 || lookupLoading" @click="reloadBoosterClaims(boosterClaimPage - 1)">‹</button>
          <span class="text-[11px] tabular-nums text-ink-2">{{ boosterClaimPage }} / {{ Math.ceil(lookupResult.claims_total / BOOSTER_CLAIM_PAGE_SIZE) }}</span>
          <button type="button" class="btn-ghost btn-compact" :disabled="boosterClaimPage * BOOSTER_CLAIM_PAGE_SIZE >= lookupResult.claims_total || lookupLoading" @click="reloadBoosterClaims(boosterClaimPage + 1)">›</button>
        </template>
      </div>

      <!-- 接单列表：每条一行标题+时间轴压缩成一行横排（省纵向空间） -->
      <div v-if="lookupResult.claims?.length" class="mt-1.5 divide-y divide-line-1">
        <div v-for="item in lookupResult.claims" :key="item.order_id" class="py-2 text-xs">
          <div class="flex flex-wrap items-center gap-x-2.5 gap-y-0.5">
            <button type="button" class="tabular-nums font-semibold text-primary hover:underline" @click="goOrderDetail(item.order_id)">
              #{{ item.order_id }}
            </button>
            <span class="min-w-0 flex-1 truncate text-ink-2">{{ item.title || item.game_name || '—' }}</span>
            <span class="tabular-nums text-ink-1">{{ formatMoneyFixed(item.price) }}</span>
            <span class="tag">{{ item.claim_status_label }}</span>
          </div>
          <!-- 压缩时间轴：节点名+耗时连成一句，异常标红 -->
          <div class="mt-1 flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5 text-[11px] tabular-nums text-ink-3">
            <template v-for="(step, idx) in timelineSteps(item.timeline)" :key="step.key">
              <span v-if="step.at" :class="isSuspiciousGap(step) ? 'font-semibold text-danger' : ''">
                {{ step.label }}
                <template v-if="step.gap_seconds != null">+{{ formatDurationSeconds(step.gap_seconds) }}</template>
                <template v-else-if="step.anomalous">（时间异常）</template>
              </span>
              <span v-if="idx < timelineSteps(item.timeline).length - 1 && timelineSteps(item.timeline)[idx + 1]?.at" class="text-line-2">→</span>
            </template>
            <span v-if="item.timeline?.total_seconds != null" class="ml-1 text-ink-2">共 {{ formatDurationSeconds(item.timeline.total_seconds) }}</span>
          </div>
        </div>
      </div>
      <p v-else class="mt-2 text-[11px] text-ink-3">该筛选下没有接单记录。</p>
    </div>

    <!-- ============ 嫌疑列表 ============ -->
    <div class="mt-4 flex flex-wrap items-center gap-x-2 gap-y-1 border-t border-line-1 pt-3 text-[11px] text-ink-3">
      <span class="text-[13px] font-semibold text-ink-1">近{{ days }}天命中规则的打手</span>
      <span>扫描 {{ meta.scanned_boosters }} 人 · 命中 {{ meta.total }} 人</span>
    </div>

    <div v-if="loading" class="mt-3 space-y-1.5" aria-busy="true">
      <div v-for="n in 3" :key="`risk-skeleton-${n}`" class="skeleton h-12 !rounded-tile"></div>
    </div>

    <template v-else>
      <div v-if="!items.length" class="empty-panel mt-3 !py-6">
        <p class="text-sm text-ink-2">当前时间窗内没有命中规则的打手</p>
        <p class="mt-1 text-xs text-ink-3">可换更大的统计窗口，或点上面「全部」查看所有有接单记录的打手</p>
      </div>

      <div v-else class="mt-2 divide-y divide-line-1">
        <article v-for="row in items" :key="row.booster_id" class="py-2">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex min-w-0 flex-wrap items-center gap-1.5 text-xs">
              <span class="text-[13px] font-semibold text-ink-1">{{ row.username }}</span>
              <span class="text-ink-3">ID {{ row.booster_id }}</span>
              <span v-for="key in row.hit_rules" :key="key" class="tag !bg-danger-soft !text-danger">{{ hitRuleLabel(key) }}</span>
            </div>
            <div class="flex shrink-0 items-center gap-1">
              <button type="button" class="btn-ghost btn-compact" @click="toggleEvidence(row)">{{ expanded.has(row.booster_id) ? '收起' : '证据' }}</button>
              <button type="button" class="btn-ghost btn-compact" @click="goUserDetail(row)">处置 →</button>
            </div>
          </div>
          <div class="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] tabular-nums text-ink-2">
            <span>保证金 {{ formatMoneyFixed(row.deposit_balance) }}</span>
            <span>信用 {{ row.credit_score ?? '—' }}</span>
            <span>接单 {{ row.total_claims }}</span>
            <span :class="row.cancelled_claims ? 'text-danger' : ''">撤销 {{ row.cancelled_claims }}（{{ rateLabel(row.cancel_rate) }}）</span>
            <span :class="row.penalty_count ? 'text-danger' : ''">扣款 {{ row.penalty_count }}次 {{ formatMoneyFixed(row.penalty_amount) }}</span>
            <span v-if="row.after_sale_count">售后 {{ row.after_sale_count }}</span>
            <span v-if="row.fast_delivery_count" class="text-danger">极快交付 {{ row.fast_delivery_count }}</span>
          </div>
          <div v-if="Object.keys(row.evidence || {}).length" class="mt-1 flex flex-wrap gap-x-2.5 gap-y-0.5 text-[11px] tabular-nums">
            <button
              v-for="id in [...new Set(Object.values(row.evidence || {}).flat())]"
              :key="`ev-${id}`"
              type="button"
              class="text-primary hover:underline"
              @click="goOrderDetail(id)"
            >#{{ id }}</button>
          </div>

          <div v-if="expanded.has(row.booster_id)" class="mt-2 border-t border-line-1 pt-2">
            <div v-if="evidenceLoading[row.booster_id]" class="skeleton-line h-8 w-full"></div>
            <div v-else-if="!evidenceFor(row).length" class="text-[11px] text-ink-3">窗口内没有名额明细</div>
            <div v-else class="space-y-1.5">
              <div v-for="item in evidenceFor(row)" :key="item.order_id" class="rounded-tile bg-surface-2 px-2 py-1.5">
                <div class="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-[11px]">
                  <button type="button" class="tabular-nums font-semibold text-primary hover:underline" @click="goOrderDetail(item.order_id)">#{{ item.order_id }}</button>
                  <span class="text-ink-2">{{ item.game_name || '—' }}</span>
                  <span class="tabular-nums text-ink-1">{{ formatMoneyFixed(item.price) }}</span>
                  <span class="tag">{{ item.claim_status_label }}</span>
                </div>
                <div class="mt-0.5 flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5 text-[11px] tabular-nums text-ink-3">
                  <template v-for="(step, idx) in timelineSteps(item.timeline)" :key="step.key">
                    <span v-if="step.at" :class="isSuspiciousGap(step) ? 'font-semibold text-danger' : ''">
                      {{ step.label }}
                      <template v-if="step.gap_seconds != null">+{{ formatDurationSeconds(step.gap_seconds) }}</template>
                      <template v-else-if="step.anomalous">（时间异常）</template>
                    </span>
                    <span v-if="idx < timelineSteps(item.timeline).length - 1 && timelineSteps(item.timeline)[idx + 1]?.at" class="text-line-2">→</span>
                  </template>
                  <span v-if="item.timeline?.total_seconds != null" class="ml-1 text-ink-2">共 {{ formatDurationSeconds(item.timeline.total_seconds) }}</span>
                </div>
              </div>
            </div>
          </div>
        </article>
      </div>
    </template>
  </section>
</template>

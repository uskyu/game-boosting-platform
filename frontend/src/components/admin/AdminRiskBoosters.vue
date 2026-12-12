<script setup>
/**
 * 嫌疑打手列表（老板 2026-12-11）。
 *
 * 动机：老板发现可疑打手后要把订单号发给管理员人工排查。这里把库里既有的
 * 接单/撤销/赔付/售后/交付节奏聚合成一张表，直接看到「谁命中哪条规则、
 * 证据是哪几单」。
 *
 * 设计取向（刻意为之，改前先看）：
 * - 规则分开列、不合成总分：极快交付（疑似假交付）与撤销/扣款密集是两类
 *   不同问题，合成一个分数会互相稀释，管理员没法判断该看哪条。
 * - 只读：本页不做任何封禁/限制操作，处置一律跳到用户管理里手动确认，
 *   避免误判直接掐断真实打手收入。
 * - 阈值全部可调：默认值只是起点，调整后立刻反映在列表上，便于校准。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import api from '@/utils/api'
import { formatMoneyFixed } from '@/utils/display'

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
  thresholds: {},
})

// ── 统一搜索：一个输入框，自动识别「订单号」还是「打手 ID」──
// 老板发订单号 → 查这单谁接的、表现如何；
// 管理员想查某个打手 → 输 ID 查他的风险画像 + 全部接单记录。
// 两种查询都只读，不改任何数据。
//
// 输入约定：
//   120        → 按订单号查（老板最常用）
//   B22 / 打手22 → 按打手 ID 查
//   O120 / 订单120 → 强制按订单号查
// 阈值面板默认收起，避免默认占掉大块纵向空间
const thresholdsOpen = ref(false)

const lookupInput = ref('')
const lookupLoading = ref(false)
const lookupError = ref('')
const lookupResult = ref(null)
// 'order' | 'booster' | null —— 决定结果区渲染哪一块
const lookupKind = ref(null)

// 打手反查的接单列表：状态筛选与分页
const boosterClaimFilter = ref('')
const boosterClaimPage = ref(1)
const BOOSTER_CLAIM_PAGE_SIZE = 20

const BOOSTER_STATUS_OPTIONS = [
  { value: '', label: '全部状态' },
  { value: 'CLAIMED', label: '进行中' },
  { value: 'DELIVERED', label: '已交付' },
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

// 反查结果里"值得注意"的信号：命中规则、本单被扣款、交付驳回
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

// 可调阈值：默认值与后端一致，改动后重新查询。
const thresholds = ref({
  cancel_rate: 0.25,
  cancel_min_samples: 4,
  penalty_count: 2,
  after_sale_count: 2,
  fast_delivery_count: 2,
})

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
    const response = await api.get('/admin/risk/boosters', {
      params: {
        days: days.value,
        only_hits: onlyHits.value,
        limit: 100,
        ...thresholds.value,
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
      thresholds: data.thresholds || {},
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
    // Set 是响应式对象，删除后需重新赋值触发更新（Vue 3 对 Set 的
    // 变更追踪在 shallow 场景下不总是可靠，这里显式换新实例）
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

function fastSecondsLabel() {
  const seconds = meta.value.fast_delivery_seconds
  if (seconds % 60 === 0) return `${seconds / 60} 分钟`
  return `${seconds} 秒`
}

function hitRuleLabel(key) {
  return ruleLabels.value[key] || key
}

function orderIdsFor(row, ruleKey) {
  return row.evidence?.[ruleKey] || []
}

function rateLabel(value) {
  return `${Math.round(Number(value || 0) * 1000) / 10}%`
}

function goUserDetail(row) {
  // 处置走既有用户管理：不在这里直接封禁，避免误判误伤。
  // 用 SPA 路由而不是 window.open：同页跳转，用户可按浏览器后退回来继续看嫌疑列表。
  router.push({ name: 'admin', query: { tab: 'users', query: row.username } })
}

onMounted(fetchList)
</script>

<template>
  <section class="surface-card p-4 sm:p-5">
    <!-- 工具条：搜索 + 时间窗 + 只看命中 + 刷新，一行装下。标题由页头统一显示，这里不再重复。 -->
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
      <button
        type="button"
        class="btn-ghost shrink-0 !px-2 !py-1.5 text-xs"
        :aria-expanded="thresholdsOpen ? 'true' : 'false'"
        @click="thresholdsOpen = !thresholdsOpen"
      >阈值{{ thresholdsOpen ? ' ▲' : ' ▼' }}</button>
    </div>

    <!-- 阈值：展开才占空间 -->
    <div v-if="thresholdsOpen" class="mt-2 grid gap-2 rounded-tile border border-line-1 bg-surface-2 p-2 sm:grid-cols-2 lg:grid-cols-5">
      <div>
        <label class="text-[11px] text-ink-3" for="risk-cancel-rate">撤销率</label>
        <input id="risk-cancel-rate" v-model.number="thresholds.cancel_rate" type="number" min="0" max="1" step="0.05" class="input min-h-[34px] text-xs" @change="fetchList" />
      </div>
      <div>
        <label class="text-[11px] text-ink-3" for="risk-cancel-samples">最小样本</label>
        <input id="risk-cancel-samples" v-model.number="thresholds.cancel_min_samples" type="number" min="1" max="100" step="1" class="input min-h-[34px] text-xs" @change="fetchList" />
      </div>
      <div>
        <label class="text-[11px] text-ink-3" for="risk-penalty">扣款次数</label>
        <input id="risk-penalty" v-model.number="thresholds.penalty_count" type="number" min="1" max="100" step="1" class="input min-h-[34px] text-xs" @change="fetchList" />
      </div>
      <div>
        <label class="text-[11px] text-ink-3" for="risk-after-sale">售后次数</label>
        <input id="risk-after-sale" v-model.number="thresholds.after_sale_count" type="number" min="1" max="100" step="1" class="input min-h-[34px] text-xs" @change="fetchList" />
      </div>
      <div>
        <label class="text-[11px] text-ink-3" for="risk-fast">极快交付次数</label>
        <input id="risk-fast" v-model.number="thresholds.fast_delivery_count" type="number" min="1" max="100" step="1" class="input min-h-[34px] text-xs" @change="fetchList" />
      </div>
    </div>

    <div v-if="error" class="message-error mt-2 text-xs">{{ error }}</div>
    <div v-if="lookupError" class="message-error mt-2 text-xs">{{ lookupError }}</div>

    <!-- 订单反查结果 -->
    <div v-if="lookupKind === 'order' && lookupResult" class="mt-3 rounded-tile border border-line-1 bg-surface-2 p-3">
      <div class="flex flex-wrap items-center gap-2 text-xs">
        <span class="font-semibold text-ink-1">#{{ lookupResult.order.id }}</span>
        <span class="text-ink-2">{{ lookupResult.order.title || lookupResult.order.game_name }}</span>
        <span class="tabular-nums text-ink-1">{{ formatMoneyFixed(lookupResult.order.price) }}</span>
        <span class="text-ink-3">{{ lookupResult.order.status }}</span>
      </div>
      <p v-if="!lookupResult.has_claim" class="mt-2 text-xs text-ink-3">该订单还没有人接单。</p>
      <div v-for="claim in lookupResult.claims" :key="claim.booster_id" class="mt-2 rounded-tile bg-surface p-2.5">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex flex-wrap items-center gap-1.5 text-xs">
            <span class="font-semibold text-ink-1">{{ claim.booster_name }}</span>
            <span class="text-ink-3">ID {{ claim.booster_id }}</span>
            <span v-for="flag in lookupFlags(claim)" :key="flag" class="tag !bg-danger-soft !text-danger">{{ flag }}</span>
          </div>
          <button type="button" class="btn-ghost btn-compact" @click="goUserDetail({ booster_id: claim.booster_id, username: claim.booster_name })">用户管理 →</button>
        </div>
        <div class="mt-1.5 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] tabular-nums text-ink-2">
          <span>{{ claim.claim_status }}</span>
          <span v-if="claim.claim_to_deliver_seconds != null" :class="claim.claim_to_deliver_seconds <= meta.fast_delivery_seconds ? 'font-semibold text-danger' : ''">
            交付 {{ claim.claim_to_deliver_seconds }}s
          </span>
          <span v-else class="text-ink-3">未交付</span>
          <span v-if="Number(claim.penalty_on_this_order || 0) > 0" class="font-semibold text-danger">扣 {{ formatMoneyFixed(claim.penalty_on_this_order) }}</span>
          <span v-if="claim.delivery_rejection_reason" class="text-warning">驳回：{{ claim.delivery_rejection_reason }}</span>
        </div>
        <div class="mt-1 text-[11px] tabular-nums text-ink-3">
          近{{ lookupResult.profile_days }}天：撤销 {{ claim.cancelled_claims }}/{{ claim.total_claims }}
          · 扣款 {{ claim.penalty_count }}次 {{ formatMoneyFixed(claim.penalty_amount) }}
          · 售后 {{ claim.after_sale_count }} · 极快 {{ claim.fast_delivery_count }}
          · 保证金 {{ formatMoneyFixed(claim.deposit_balance) }}
          <span v-for="label in claim.hit_rule_labels" :key="`l-${label}`" class="tag ml-1 !bg-danger-soft !text-danger">{{ label }}</span>
        </div>
      </div>
    </div>

    <!-- 打手反查结果 -->
    <div v-if="lookupKind === 'booster' && lookupResult" class="mt-3 rounded-tile border border-line-1 bg-surface-2 p-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex flex-wrap items-center gap-2 text-xs">
          <span class="font-semibold text-ink-1">{{ lookupResult.username }}</span>
          <span class="text-ink-3">ID {{ lookupResult.booster_id }}</span>
          <span v-for="label in lookupResult.hit_rule_labels" :key="label" class="tag !bg-danger-soft !text-danger">{{ label }}</span>
        </div>
        <button type="button" class="btn-ghost btn-compact" @click="goUserDetail({ booster_id: lookupResult.booster_id, username: lookupResult.username })">用户管理 →</button>
      </div>
      <div class="mt-1.5 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] tabular-nums text-ink-2">
        <span>撤销 {{ lookupResult.cancelled_claims }}/{{ lookupResult.total_claims }}（{{ Math.round(lookupResult.cancel_rate * 100) }}%）</span>
        <span>扣款 {{ lookupResult.penalty_count }}次 {{ formatMoneyFixed(lookupResult.penalty_amount) }}</span>
        <span>售后 {{ lookupResult.after_sale_count }}</span>
        <span>极快 {{ lookupResult.fast_delivery_count }}</span>
        <span>保证金 {{ formatMoneyFixed(lookupResult.deposit_balance) }}</span>
        <span>信用 {{ lookupResult.credit_score ?? '—' }}</span>
      </div>

      <div class="mt-2 flex flex-wrap items-center gap-2">
        <select v-model="boosterClaimFilter" class="input min-h-[32px] w-28 text-xs" aria-label="接单状态" @change="reloadBoosterClaims(1)">
          <option v-for="o in BOOSTER_STATUS_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option>
        </select>
        <span class="text-[11px] text-ink-3">共 {{ lookupResult.claims_total }} 条</span>
        <template v-if="lookupResult.claims_total > BOOSTER_CLAIM_PAGE_SIZE">
          <button type="button" class="btn-ghost btn-compact" :disabled="boosterClaimPage <= 1 || lookupLoading" @click="reloadBoosterClaims(boosterClaimPage - 1)">‹</button>
          <span class="text-[11px] tabular-nums text-ink-2">{{ boosterClaimPage }} / {{ Math.ceil(lookupResult.claims_total / BOOSTER_CLAIM_PAGE_SIZE) }}</span>
          <button type="button" class="btn-ghost btn-compact" :disabled="boosterClaimPage * BOOSTER_CLAIM_PAGE_SIZE >= lookupResult.claims_total || lookupLoading" @click="reloadBoosterClaims(boosterClaimPage + 1)">›</button>
        </template>
      </div>
      <div v-if="lookupResult.claims?.length" class="mt-1.5 divide-y divide-line-1 text-xs">
        <div v-for="(item, idx) in lookupResult.claims" :key="item.order?.id ?? idx" class="flex flex-wrap items-center gap-x-3 gap-y-0.5 py-1.5">
          <a :href="`/orders/${item.order?.id}`" target="_blank" rel="noopener" class="tabular-nums text-primary hover:underline">#{{ item.order?.id }}</a>
          <span class="min-w-0 flex-1 truncate text-ink-2">{{ item.order?.title || item.order?.game_name || '—' }}</span>
          <span class="tabular-nums text-ink-1">{{ formatMoneyFixed(item.order?.price) }}</span>
          <span class="text-ink-3">{{ item.status }}</span>
        </div>
      </div>
      <p v-else class="mt-2 text-[11px] text-ink-3">该筛选下没有接单记录。</p>
    </div>

    <div v-if="loading" class="mt-3 space-y-1.5" aria-busy="true">
      <div v-for="n in 3" :key="`risk-skeleton-${n}`" class="skeleton h-12 !rounded-tile"></div>
    </div>

    <template v-else>
      <div v-if="!items.length" class="empty-panel mt-3 !py-6">
        <p class="text-sm text-ink-2">当前条件下没有命中的打手</p>
        <p class="mt-1 text-xs text-ink-3">可放宽阈值或换更大的统计窗口</p>
      </div>

      <div v-else class="mt-3 divide-y divide-line-1">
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
            <span>撤销 {{ row.cancelled_claims }}（{{ rateLabel(row.cancel_rate) }}）</span>
            <span>扣款 {{ row.penalty_count }}次 {{ formatMoneyFixed(row.penalty_amount) }}</span>
            <span v-if="row.after_sale_count">售后 {{ row.after_sale_count }}</span>
            <span v-if="row.fast_delivery_count">极快 {{ row.fast_delivery_count }}</span>
          </div>
          <div v-if="Object.keys(row.evidence || {}).length" class="mt-1 flex flex-wrap gap-x-2.5 gap-y-0.5 text-[11px] tabular-nums">
            <a
              v-for="id in [...new Set(Object.values(row.evidence || {}).flat())]"
              :key="`ev-${id}`"
              :href="`/orders/${id}`"
              target="_blank"
              rel="noopener"
              class="text-primary hover:underline"
            >#{{ id }}</a>
          </div>

          <div v-if="expanded.has(row.booster_id)" class="mt-2 border-t border-line-1 pt-2">
            <div v-if="evidenceLoading[row.booster_id]" class="skeleton-line h-8 w-full"></div>
            <div v-else-if="!evidenceFor(row).length" class="text-[11px] text-ink-3">窗口内没有名额明细</div>
            <div v-else class="scroll-x">
              <table class="data-table text-xs">
                <thead>
                  <tr><th>订单</th><th>游戏</th><th>金额</th><th>状态</th><th>接单</th><th>交付耗时</th></tr>
                </thead>
                <tbody>
                  <tr v-for="item in evidenceFor(row)" :key="item.order_id">
                    <td class="tabular-nums"><a :href="`/orders/${item.order_id}`" target="_blank" rel="noopener" class="text-primary hover:underline">#{{ item.order_id }}</a></td>
                    <td>{{ item.game_name || '—' }}</td>
                    <td class="tabular-nums">{{ formatMoneyFixed(item.price) }}</td>
                    <td>{{ item.claim_status }}</td>
                    <td class="tabular-nums text-ink-3">{{ item.claimed_at ? item.claimed_at.replace('T',' ').slice(5,19) : '—' }}</td>
                    <td class="tabular-nums" :class="item.claim_to_deliver_seconds != null && item.claim_to_deliver_seconds <= meta.fast_delivery_seconds ? 'font-semibold text-danger' : ''">
                      {{ item.claim_to_deliver_seconds != null ? item.claim_to_deliver_seconds + 's' : '未交付' }}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </article>
      </div>
    </template>
  </section>
</template>

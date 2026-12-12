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
  <section class="surface-card p-4 sm:p-6">
    <div class="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
      <div>
        <p class="eyebrow">风控</p>
        <h2 class="text-2xl font-semibold text-ink-1">嫌疑打手</h2>
        <p class="mt-1 text-sm text-ink-2">
          按窗口聚合撤销率、被扣赔付/售后款、售后次数与「接单后极快交付」。
          本页只读，处置请到用户管理里确认后操作。
        </p>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <select v-model.number="days" class="input min-h-[40px] sm:w-36" aria-label="统计窗口" @change="fetchList">
          <option v-for="option in DAY_OPTIONS" :key="option.value" :value="option.value">{{ option.label }}</option>
        </select>
        <button
          type="button"
          :class="onlyHits ? 'filter-pill-active' : 'filter-pill'"
          :aria-pressed="onlyHits"
          @click="onlyHits = !onlyHits; fetchList()"
        >{{ onlyHits ? '只看命中' : '全部打手' }}</button>
        <button type="button" class="btn-secondary !px-4" :disabled="loading" @click="fetchList">
          {{ loading ? '加载中...' : '刷新' }}
        </button>
      </div>
    </div>

    <!-- 阈值：默认值只是起点，改了立刻反映到结果上 -->
    <details class="mt-4 rounded-tile border border-line-1 bg-surface-2 p-3">
      <summary class="cursor-pointer text-sm font-semibold text-ink-1">判定阈值（可调）</summary>
      <div class="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <div>
          <label class="label" for="risk-cancel-rate">撤销率阈值</label>
          <input id="risk-cancel-rate" v-model.number="thresholds.cancel_rate" type="number" min="0" max="1" step="0.05" class="input" @change="fetchList" />
          <p class="helper-text">0.25 = 25%</p>
        </div>
        <div>
          <label class="label" for="risk-cancel-samples">撤销率最小样本</label>
          <input id="risk-cancel-samples" v-model.number="thresholds.cancel_min_samples" type="number" min="1" max="100" step="1" class="input" @change="fetchList" />
          <p class="helper-text">避免 1 单撤 1 单就报警</p>
        </div>
        <div>
          <label class="label" for="risk-penalty">扣款次数</label>
          <input id="risk-penalty" v-model.number="thresholds.penalty_count" type="number" min="1" max="100" step="1" class="input" @change="fetchList" />
        </div>
        <div>
          <label class="label" for="risk-after-sale">售后次数</label>
          <input id="risk-after-sale" v-model.number="thresholds.after_sale_count" type="number" min="1" max="100" step="1" class="input" @change="fetchList" />
        </div>
        <div>
          <label class="label" for="risk-fast">极快交付次数</label>
          <input id="risk-fast" v-model.number="thresholds.fast_delivery_count" type="number" min="1" max="100" step="1" class="input" @change="fetchList" />
          <p class="helper-text">阈值内交付 ≤ {{ fastSecondsLabel() }} 记为极快</p>
        </div>
      </div>
    </details>

    <div v-if="error" class="message-error mt-4">{{ error }}</div>

    <p v-if="!loading && !error" class="mt-4 text-xs text-ink-3">
      窗口内共有 {{ meta.scanned_boosters }} 个打手有接单记录，命中 {{ meta.total }} 个候选。
    </p>

    <div v-if="loading" class="mt-5 space-y-2" aria-busy="true">
      <div v-for="n in 4" :key="`risk-skeleton-${n}`" class="skeleton h-16 !rounded-tile"></div>
    </div>

    <template v-else>
      <div v-if="!items.length" class="empty-panel mt-5">
        <div class="empty-state">
          <div class="empty-state__icon">🛡️</div>
          <p class="empty-state__title">当前条件下没有命中的打手</p>
          <p class="empty-state__copy">可以放宽阈值或换一个更大的统计窗口再看看。</p>
        </div>
      </div>

      <div v-else class="mt-5 space-y-2">
        <article
          v-for="row in items"
          :key="row.booster_id"
          class="rounded-tile border border-line-1 bg-surface-2 p-3"
        >
          <div class="flex flex-wrap items-start justify-between gap-3">
            <div class="min-w-0 flex-1">
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-sm font-semibold text-ink-1">{{ row.username }}</span>
                <span class="tag !bg-surface-3 !text-ink-2 tabular-nums">ID {{ row.booster_id }}</span>
                <span
                  v-for="key in row.hit_rules"
                  :key="key"
                  class="tag !bg-danger-soft !text-danger"
                >{{ hitRuleLabel(key) }}</span>
              </div>
              <div class="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-2 tabular-nums">
                <span>保证金 {{ formatMoneyFixed(row.deposit_balance) }}</span>
                <span>信用分 {{ row.credit_score ?? '—' }}</span>
                <span>接单 {{ row.total_claims }}</span>
                <span>撤销 {{ row.cancelled_claims }}（{{ rateLabel(row.cancel_rate) }}）</span>
                <span>扣款 {{ row.penalty_count }} 次 / {{ formatMoneyFixed(row.penalty_amount) }}</span>
                <span>售后 {{ row.after_sale_count }}</span>
                <span>极快交付 {{ row.fast_delivery_count }} 次</span>
              </div>
            </div>
            <div class="flex shrink-0 flex-wrap items-center gap-2">
              <button type="button" class="btn-secondary btn-compact" @click="toggleEvidence(row)">
                {{ expanded.has(row.booster_id) ? '收起证据' : '查看证据' }}
              </button>
              <button type="button" class="btn-ghost btn-compact" @click="goUserDetail(row)">去用户管理 →</button>
            </div>
          </div>

          <!-- 命中规则对应的订单号：一眼能看到是哪几单 -->
          <div v-if="Object.keys(row.evidence || {}).length" class="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs text-ink-3">
            <span v-for="(ids, ruleKey) in row.evidence" :key="ruleKey" class="tabular-nums">
              {{ hitRuleLabel(ruleKey) }}：
              <a
                v-for="id in orderIdsFor(row, ruleKey)"
                :key="`${ruleKey}-${id}`"
                class="text-primary underline-offset-4 hover:underline"
                :href="`/orders/${id}`"
                target="_blank"
                rel="noopener"
              >#{{ id }}</a>
            </span>
          </div>

          <div v-if="expanded.has(row.booster_id)" class="mt-3 border-t border-line-1 pt-3">
            <div v-if="evidenceLoading[row.booster_id]" class="skeleton-line h-10 w-full"></div>
            <div v-else-if="!evidenceFor(row).length" class="text-xs text-ink-3">窗口内没有名额明细。</div>
            <div v-else class="scroll-x">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>订单号</th>
                    <th>游戏</th>
                    <th>金额</th>
                    <th>名额状态</th>
                    <th>接单时间</th>
                    <th>交付耗时</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="item in evidenceFor(row)" :key="item.order_id">
                    <td class="tabular-nums">
                      <a :href="`/orders/${item.order_id}`" target="_blank" rel="noopener" class="text-primary hover:underline">#{{ item.order_id }}</a>
                    </td>
                    <td>{{ item.game_name || '—' }}</td>
                    <td class="tabular-nums">{{ formatMoneyFixed(item.price) }}</td>
                    <td>{{ item.claim_status }}</td>
                    <td class="tabular-nums">{{ item.claimed_at ? item.claimed_at.replace('T', ' ').slice(0, 19) : '—' }}</td>
                    <td class="tabular-nums" :class="item.claim_to_deliver_seconds != null && item.claim_to_deliver_seconds <= meta.fast_delivery_seconds ? 'text-danger font-semibold' : ''">
                      {{ item.claim_to_deliver_seconds != null ? `${item.claim_to_deliver_seconds} 秒` : '未交付' }}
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

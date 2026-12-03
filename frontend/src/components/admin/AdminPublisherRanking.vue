<script setup>
import { computed, onMounted, ref } from 'vue'

import api from '@/utils/api'
import { formatMoneyFixed } from '@/utils/display'

const PERIOD_OPTIONS = [
  { value: 'day', label: '日榜' },
  { value: 'week', label: '周榜' },
  { value: 'all', label: '总榜' },
]

const period = ref('day')
const items = ref([])
const loading = ref(false)
const error = ref('')

// 请求序号：快速切换周期时，旧周期的慢响应不能覆盖新周期的数据。
let requestSeq = 0

const periodLabel = computed(
  () => PERIOD_OPTIONS.find((option) => option.value === period.value)?.label || '日榜',
)

async function fetchRanking() {
  const seq = (requestSeq += 1)
  loading.value = true
  error.value = ''
  try {
    const response = await api.get('/admin/dashboard/publisher-ranking', {
      params: { period: period.value, limit: 30 },
    })
    if (seq !== requestSeq) return
    items.value = Array.isArray(response.data?.items) ? response.data.items : []
  } catch (err) {
    if (seq !== requestSeq) return
    // 失败不保留上一周期的数据，避免把旧榜当成新周期的结果展示
    items.value = []
    error.value = err?.message || '发单榜加载失败'
  } finally {
    if (seq === requestSeq) loading.value = false
  }
}

function changePeriod(nextPeriod) {
  if (period.value === nextPeriod) return
  period.value = nextPeriod
  fetchRanking()
}

function displayName(item) {
  return item?.username || (item?.user_id != null ? `用户 #${item.user_id}` : '未知用户')
}

function avatarInitial(item) {
  return displayName(item).slice(0, 1)
}

function rankOf(item, index) {
  const rank = Number(item?.rank)
  return Number.isFinite(rank) && rank > 0 ? rank : index + 1
}

onMounted(fetchRanking)
</script>

<template>
  <section class="surface-card p-4 sm:p-6">
    <div class="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
      <div>
        <h2 class="text-2xl font-semibold text-ink-1">发单榜</h2>
        <p class="mt-2 text-sm text-ink-2">
          按发单用户统计有效订单（不含管理员发单）；金额按每张订单的单价计一次，已排除取消 / 退款单。
        </p>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <button
          v-for="option in PERIOD_OPTIONS"
          :key="option.value"
          type="button"
          class="filter-pill"
          :class="period === option.value ? 'filter-pill-active' : ''"
          :aria-pressed="period === option.value"
          @click="changePeriod(option.value)"
        >
          {{ option.label }}
        </button>
        <button type="button" class="btn-secondary !px-4 !py-2" :disabled="loading" @click="fetchRanking">
          {{ loading ? '刷新中...' : '刷新' }}
        </button>
      </div>
    </div>

    <div v-if="error" class="message-error mt-5 flex flex-wrap items-center justify-between gap-3" role="alert">
      <span>{{ error }}</span>
      <button type="button" class="btn-secondary !px-4 !py-2" @click="fetchRanking">重试</button>
    </div>

    <div v-if="loading" class="mt-5 space-y-3" aria-busy="true">
      <div v-for="n in 5" :key="`publisher-rank-skeleton-${n}`" class="skeleton h-14 !rounded-tile"></div>
    </div>

    <div v-else-if="!error && !items.length" class="empty-state mt-5">
      <div class="empty-state__icon" aria-hidden="true">🏆</div>
      <h3 class="empty-state__title">暂无发单排行</h3>
      <p class="empty-state__copy">{{ periodLabel }}还没有有效发单记录，切换周榜或总榜看看。</p>
    </div>

    <div v-else-if="!error" class="mt-5 overflow-x-auto">
      <table class="data-table">
        <thead>
          <tr>
            <th class="w-14">#</th>
            <th>发单人</th>
            <th class="text-right">发单数</th>
            <th class="text-right">发单金额</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(item, index) in items" :key="item.user_id ?? index">
            <td class="font-semibold tabular-nums" :class="rankOf(item, index) <= 3 ? 'text-price' : 'text-ink-2'">
              {{ rankOf(item, index) }}
            </td>
            <td>
              <div class="flex items-center gap-2">
                <div class="flex h-8 w-8 shrink-0 items-center justify-center rounded-tile border border-line-1 bg-primary-soft text-sm font-semibold text-primary">
                  {{ avatarInitial(item) }}
                </div>
                <span class="min-w-0 truncate text-ink-1">{{ displayName(item) }}</span>
              </div>
            </td>
            <td class="text-right tabular-nums text-ink-1">{{ item.order_count ?? 0 }}</td>
            <td class="text-right font-semibold tabular-nums text-price">{{ formatMoneyFixed(item.total_amount) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

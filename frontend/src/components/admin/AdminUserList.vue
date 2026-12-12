<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { useAdminUsersStore } from '@/stores/adminUsers'
import { useSiteStore } from '@/stores/site'
import { getTransactionTypeLabel } from '@/stores/wallet'
import { formatDateTime, formatPrice } from '@/utils/display'
import { getClaimStatusMeta } from '@/utils/order'

const router = useRouter()
const route = useRoute()
const auth = useAuthStore()
const store = useAdminUsersStore()
const siteStore = useSiteStore()

// ── 筛选（角色两态：管理员 / 打手）──

const filters = reactive({ query: '', role: '', isActive: '', restriction: '' })
const roleFilterOptions = [
  { value: '', label: '全部角色' },
  { value: 'ADMIN', label: '管理员' },
  { value: 'BOOSTER', label: '打手' },
]
const statusFilterOptions = [
  { value: '', label: '全部状态' },
  { value: true, label: '启用' },
  { value: false, label: '禁用' },
]
const restrictionFilterOptions = [
  { value: '', label: '全部限制' },
  { value: 'no_publish', label: '未开通发单' },
  { value: 'banned_publish', label: '封禁发单' },
  { value: 'no_accept', label: '禁接单' },
]

// ── 限制筛选走后端（保证分页与总数口径一致；不再本地过滤当前页）──

// ── 选择状态（批量发单权限）──
const selectedUserIds = ref([])
const pageSelectableUsers = computed(() => store.users.filter((user) => user.role !== 'ADMIN'))
const allPageSelected = computed(() => (
  pageSelectableUsers.value.length > 0
  && pageSelectableUsers.value.every((user) => selectedUserIds.value.includes(user.id))
))

function isSelectable(user) {
  return user.role !== 'ADMIN'
}

function toggleUserSelection(user) {
  if (!isSelectable(user)) return
  selectedUserIds.value = selectedUserIds.value.includes(user.id)
    ? selectedUserIds.value.filter((id) => id !== user.id)
    : [...selectedUserIds.value, user.id]
}

// 全选只作用于当前页可见的普通用户；ADMIN 永不进入选择集
function togglePageSelection() {
  if (!pageSelectableUsers.value.length) return
  if (allPageSelected.value) {
    const pageIds = new Set(pageSelectableUsers.value.map((user) => user.id))
    selectedUserIds.value = selectedUserIds.value.filter((id) => !pageIds.has(id))
    return
  }
  const union = new Set([...selectedUserIds.value, ...pageSelectableUsers.value.map((user) => user.id)])
  selectedUserIds.value = [...union]
}

// ── 批量发单权限（二次确认）──

const bulkModal = ref(null)

async function openBulkModal(scope, canPublish) {
  const user_ids = scope === 'selected' ? [...selectedUserIds.value] : []
  if (scope === 'selected' && !user_ids.length) return
  bulkModal.value = {
    scope,
    can_publish: canPublish,
    user_ids,
    error: '',
    submitting: false,
    eligible: null,
    pending: null,
    previewLoading: scope === 'all',
    previewError: '',
  }
  if (scope !== 'all') return
  // 全部普通用户：先拉受影响人数与待审核申请数，失败不阻断执行
  const requestState = bulkModal.value
  const result = await store.fetchBulkPreview()
  // 弹窗已被关闭/替换：丢弃本次预览结果，避免写进新状态
  if (bulkModal.value !== requestState) return
  requestState.previewLoading = false
  if (!result.success) {
    requestState.previewError = '人数获取失败，操作仍会作用于全部启用中的普通用户'
    return
  }
  const data = result.data || {}
  requestState.eligible = Number(data.eligible ?? 0)
  requestState.pending = Number(data.pending ?? 0)
}

function closeBulkModal() {
  if (bulkModal.value?.submitting) return
  bulkModal.value = null
}

async function confirmBulkPublish() {
  const state = bulkModal.value
  if (!state || state.submitting) return
  state.error = ''
  state.submitting = true

  const payload = { can_publish: state.can_publish }
  if (state.scope === 'selected') {
    payload.scope = 'selected'
    payload.user_ids = [...state.user_ids]
  } else {
    payload.scope = 'all_non_admin'
  }

  const result = await store.bulkPublishPermission(payload)
  state.submitting = false
  if (!result.success) {
    state.error = result.error || '批量操作失败'
    return
  }

  const updated = Number(result.data?.updated ?? 0)
  const skipped = Number(result.data?.skipped ?? 0)
  flash(
    'success',
    `批量${state.can_publish ? '开通发单权限' : '收回发单权限'}完成：更新 ${updated} 人${skipped ? `，跳过 ${skipped} 人` : ''}`,
  )
  bulkModal.value = null
  selectedUserIds.value = []
  await load(store.pagination.page)
}

// ── 通知 flash ──

const notice = ref({ type: '', text: '' })
let noticeTimer
function flash(type, text) {
  notice.value = { type, text }
  clearTimeout(noticeTimer)
  noticeTimer = setTimeout(() => { notice.value.text = '' }, 3500)
}

function load(page = 1) {
  // 翻页/筛选/重新 load 都清空跨页选择，避免上一批用户混进批量操作
  selectedUserIds.value = []
  return store.fetchUsers({
    page,
    query: filters.query.trim(),
    role: filters.role,
    isActive: filters.isActive,
    // 服务端筛选：未开通发单 = can_publish=false 且未封禁（封禁用户单独筛，
    // 避免把他们混进「未开通」后批量开通时误解除封禁）；
    // 封禁发单 = publish_banned=true，禁接单 = can_accept=false
    can_publish: filters.restriction === 'no_publish' ? false : undefined,
    publish_banned: filters.restriction === 'banned_publish'
      ? true
      : (filters.restriction === 'no_publish' ? false : undefined),
    can_accept: filters.restriction === 'no_accept' ? false : undefined,
  })
}
watch(() => [filters.role, filters.isActive, filters.restriction], () => load(1))

// ── 角色展示（ADMIN=管理员，其余一律视为打手）──

function roleLabel(role) {
  return role === 'ADMIN' ? '管理员' : '打手'
}
function roleTagClass(role) {
  return role === 'ADMIN' ? 'tag !bg-primary-soft !text-primary' : 'tag'
}
function avatarText(user) {
  return (user.username || '?').slice(0, 1).toUpperCase()
}

// ── 编辑弹窗（含角色，USER 回显为 BOOSTER）──

const editModal = ref(null)
const editRoleOptions = [
  { value: 'ADMIN', label: '管理员' },
  { value: 'BOOSTER', label: '打手' },
]

async function openEdit(user) {
  const result = await store.getUser(user.id)
  if (!result.success) flash('error', result.error)
  const detail = result.success ? result.data : user
  editModal.value = {
    id: detail.id,
    username: detail.username || '',
    phone: detail.phone || '',
    bio: detail.bio || '',
    is_verified: !!detail.is_verified,
    booster_quota: detail.booster_quota ?? 0,
    role: detail.role === 'ADMIN' ? 'ADMIN' : 'BOOSTER',
    originalRole: detail.role,
    error: '',
    submitting: false,
  }
}

async function saveEdit() {
  const state = editModal.value
  if (!state || state.submitting) return
  state.error = ''
  if (!state.username.trim()) {
    state.error = '请填写用户名'
    return
  }
  state.submitting = true
  const payload = {
    username: state.username.trim(),
    phone: state.phone.trim() || null,
    bio: state.bio.trim() || null,
    is_verified: state.is_verified,
    booster_quota: Number(state.booster_quota) || 0,
  }
  // 仅当用户改过角色、或原角色本就非 ADMIN（如 USER→BOOSTER）时提交 role
  if (state.role !== state.originalRole || state.originalRole !== 'ADMIN') payload.role = state.role
  const result = await store.updateUser(state.id, payload)
  state.submitting = false
  if (result.success) {
    editModal.value = null
    flash('success', '用户资料已更新')
    await load(store.pagination.page)
  } else {
    state.error = result.error
  }
}

// ── 重置密码（普通用户；管理员必须本人验证当前密码后修改）──

function strongPassword() {
  const chars = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'
  let value = 'Aa1'
  for (let i = 3; i < 14; i++) value += chars[Math.floor(Math.random() * chars.length)]
  return value
}

const resetModal = ref(null)

function openResetPassword(user) {
  if (user.role === 'ADMIN') return
  resetModal.value = {
    user,
    password: strongPassword(),
    submitting: false,
    error: '',
  }
}

async function confirmResetPassword() {
  const state = resetModal.value
  if (!state || state.submitting) return
  state.submitting = true
  state.error = ''
  const result = await store.resetPassword(state.user.id, state.password)
  if (resetModal.value !== state) return
  state.submitting = false
  if (result.success) {
    const password = state.password
    resetModal.value = null
    // 提示里说明"已强制该用户下线"：管理员重置密码的场景通常是账号被盗，
    // 知道旧登录已被踢掉才算真正放心。
    flash('success', `密码已重置为：${password}（该用户已退出登录）`)
  } else {
    state.error = result.error
  }
}

// ── 启用 / 禁用 ──

function isSelf(user) {
  return user.id === auth.user?.id
}

async function toggleStatus(user) {
  const result = await store.setStatus(user.id, !user.is_active)
  if (result.success) {
    flash('success', '状态已更新')
    await load(store.pagination.page)
  } else {
    flash('error', result.error)
  }
}

// ── 发单封禁 / 开通发单 ──
// 三态动作：封禁中 → 解除封禁；未开通（且未封禁）→ 开通发单；否则 → 封禁发单。
// 开通会同时清除封禁；封禁是显式限制，与「收回已开通标记」不同。
function publishAction(user) {
  if (user.publish_banned === true) return 'unban'
  if (user.can_publish === false) return 'grant'
  return 'ban'
}

function publishActionLabel(user) {
  const action = publishAction(user)
  if (action === 'unban') return '解除封禁'
  if (action === 'grant') return '开通发单'
  return '封禁发单'
}

async function togglePublish(user) {
  const action = publishAction(user)
  const payload = action === 'unban'
    ? { publish_banned: false }
    : action === 'grant'
      ? { can_publish: true }
      : { publish_banned: true }
  const result = await store.setRestrictions(user.id, payload)
  if (result.success) {
    flash('success', action === 'unban' ? '已解除发单封禁' : action === 'grant' ? '已开通发单权限' : '已封禁发单')
    await load(store.pagination.page)
  } else {
    flash('error', result.error)
  }
}

async function toggleAccept(user) {
  const next = !(user.can_accept ?? true)
  const result = await store.setRestrictions(user.id, { can_accept: next })
  if (result.success) {
    flash('success', next ? '已解除禁接单' : '已禁接单')
    await load(store.pagination.page)
  } else {
    flash('error', result.error)
  }
}

// ── 调整余额（正充值 / 负扣减）──

const balanceModal = ref(null)

function openBalance(user) {
  balanceModal.value = { user, amount: '', reason: '', error: '', submitting: false }
}

async function saveBalance() {
  const state = balanceModal.value
  if (!state || state.submitting) return
  state.error = ''
  const amount = Number(state.amount)
  if (state.amount === '' || !Number.isFinite(amount) || amount === 0) {
    state.error = '金额不能为 0（正数充值、负数扣减）'
    return
  }
  if (!state.reason.trim()) {
    state.error = '请填写调整原因'
    return
  }
  state.submitting = true
  const result = await store.adjustBalance(state.user.id, amount, state.reason.trim())
  state.submitting = false
  if (result.success) {
    balanceModal.value = null
    flash('success', `余额已调整（${amount > 0 ? '+' : ''}${formatPrice(amount)}）`)
    await load(store.pagination.page)
  } else {
    state.error = result.error
  }
}

// ── 调整保证金（正存入 / 负扣出，独立余额池）──

const depositModal = ref(null)

function openDeposit(user) {
  depositModal.value = { user, delta: '', remark: '', error: '', submitting: false }
}

async function saveDeposit() {
  const state = depositModal.value
  if (!state || state.submitting) return
  state.error = ''
  const delta = Number(state.delta)
  if (state.delta === '' || !Number.isFinite(delta) || delta === 0) {
    state.error = '金额不能为 0（正数存入、负数扣出）'
    return
  }
  if (!state.remark.trim()) {
    state.error = '请填写调整备注'
    return
  }
  state.submitting = true
  const result = await store.adjustDeposit(state.user.id, delta, state.remark.trim())
  state.submitting = false
  if (result.success) {
    depositModal.value = null
    flash('success', `保证金已调整（${delta > 0 ? '+' : ''}${formatPrice(delta)}）`)
    await load(store.pagination.page)
  } else {
    state.error = result.error
  }
}

// ── 某用户的接单记录（按打手身份拉取）──

const claimStatusFilterOptions = [
  { value: '', label: '全部状态' },
  { value: 'CLAIMED', label: '进行中' },
  { value: 'DELIVERED', label: '待确认' },
  { value: 'SETTLED', label: '已结算' },
  { value: 'CANCELLED', label: '已取消' },
]

const userOrdersModal = ref(null) // { user, status, items, page, pages, total, loading, error }

async function openUserOrders(user) {
  userOrdersModal.value = { user, status: '', items: [], page: 1, pages: 0, total: 0, loading: true, error: '' }
  await loadUserOrders(1)
}

async function loadUserOrders(page = 1) {
  const state = userOrdersModal.value
  if (!state) return
  state.loading = true
  state.error = ''
  const result = await store.fetchUserOrders(state.user.id, { status: state.status, page })
  const current = userOrdersModal.value
  if (!current || current !== state) return
  if (result.success) {
    const data = result.data || {}
    current.items = data.items || []
    current.page = data.page || 1
    current.pages = data.pages || 0
    current.total = data.total || 0
  } else {
    current.error = result.error
  }
  current.loading = false
}

function claimOrderTitle(item) {
  const order = item.order || {}
  return order.title || `${order.game_name || '订单'} ${order.current_rank || ''}→${order.target_rank || ''}`.trim()
}

// ── 余额明细弹窗 ──

const transactionsModal = ref(null) // { user, wallet, items, page, pages, total, loading, error }

async function openTransactions(user) {
  transactionsModal.value = { user, wallet: user.wallet || {}, items: [], page: 1, pages: 0, total: 0, loading: true, error: '' }
  // 拉最新详情，钱包汇总以详情为准（失败则回退列表数据）
  const detail = await store.getUser(user.id)
  if (transactionsModal.value && detail.success) transactionsModal.value.wallet = detail.data.wallet || {}
  await loadTransactions(1)
}

async function loadTransactions(page = 1) {
  const state = transactionsModal.value
  if (!state) return
  state.loading = true
  state.error = ''
  const result = await store.fetchUserTransactions(state.user.id, page)
  const current = transactionsModal.value
  if (!current || current !== state) return
  if (result.success) {
    const data = result.data || {}
    current.items = data.items || []
    current.page = data.page || 1
    current.pages = data.pages || 0
    current.total = data.total || 0
  } else {
    current.error = result.error
  }
  current.loading = false
}

// 流水类型文案统一走 store（此前这里只列了 5 种，托管/保证金/售后/充值等
// 一律原样显示英文枚举值）。方向后缀由金额正负单独渲染，这里只取名称。
function txTypeLabel(type) {
  return getTransactionTypeLabel(type)
}
function txAmountLabel(amount) {
  const value = Number(amount ?? 0)
  return value > 0 ? `+${formatPrice(value)}` : formatPrice(value)
}
function txAmountClass(amount) {
  const value = Number(amount ?? 0)
  return value > 0 ? 'text-success' : value < 0 ? 'text-danger' : 'text-ink-1'
}

function goOrder(orderId) {
  router.push(`/admin/dispatch/${orderId}`)
}

onMounted(async () => {
  // 从「嫌疑打手」页跳过来时带 ?query=用户名 预填搜索，省得管理员再手输一遍。
  // 只在挂载时读一次：之后用户在搜索框里的输入不能被地址栏旧值覆盖。
  const preset = String(route.query.query || '').trim()
  if (preset) filters.query = preset
  // 进入管理页强制刷新站点设置：顶部横幅要反映最新的全站发单管控状态
  await Promise.all([load(), siteStore.fetchSettings(true)])
})
</script>

<template>
  <section v-if="auth.isAdmin" class="surface-card p-4 sm:p-6">
    <!-- 顶部工具卡：搜索 + 角色 / 状态筛选 -->
    <div class="flex flex-col gap-3 sm:flex-row sm:items-center">
      <input
        v-model="filters.query"
        type="text"
        class="input min-h-[44px] flex-1"
        placeholder="搜索用户名或邮箱"
        @keyup.enter="load(1)"
      />
      <select v-model="filters.role" class="input min-h-[44px] sm:w-36" aria-label="角色筛选">
        <option v-for="option in roleFilterOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
      </select>
      <select v-model="filters.isActive" class="input min-h-[44px] sm:w-32" aria-label="状态筛选">
        <option v-for="option in statusFilterOptions" :key="String(option.value)" :value="option.value">{{ option.label }}</option>
      </select>
      <select v-model="filters.restriction" class="input min-h-[44px] sm:w-32" aria-label="限制筛选">
        <option v-for="option in restrictionFilterOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
      </select>
      <button type="button" class="btn-primary min-h-[44px] !px-6" :disabled="store.loading" @click="load(1)">
        {{ store.loading ? '搜索中...' : '搜索' }}
      </button>
    </div>

    <div v-if="notice.text" class="mt-4" :class="notice.type === 'success' ? 'message-success' : 'message-error'">{{ notice.text }}</div>

    <div v-if="siteStore.settings.publish_permission_required === false" class="message-info mt-4">
      全站发单管控当前已关闭：『未开通发单』用户现在也可以发单；『封禁发单』仍然生效。重新开启后未开通用户将不能发单。
    </div>

    <!-- 加载骨架 -->
    <div v-if="store.loading" class="mt-5 space-y-2" aria-busy="true">
      <div v-for="n in 5" :key="`user-skeleton-${n}`" class="skeleton h-16 !rounded-tile"></div>
    </div>

    <template v-else>
      <!-- 批量发单权限工具栏：选择只作用于当前页普通用户，ADMIN 不可选 -->
      <div class="mt-5 flex flex-col gap-2 rounded-tile border border-line-1 bg-surface-2 p-3 sm:flex-row sm:items-center sm:justify-between">
        <div class="flex flex-wrap items-center gap-3">
          <label class="inline-flex min-h-[44px] items-center gap-2 text-sm text-ink-2">
            <input
              type="checkbox"
              :checked="allPageSelected"
              :disabled="!pageSelectableUsers.length"
              @change="togglePageSelection"
            />
            全选本页
          </label>
          <span v-if="selectedUserIds.length" class="text-sm text-ink-2">已选 {{ selectedUserIds.length }} 人</span>
          <span v-else class="text-xs text-ink-3">勾选普通用户后可批量操作</span>
        </div>
        <div class="admin-bulk-actions" :class="{ 'is-empty': !selectedUserIds.length }">
          <button
            type="button"
            class="btn-secondary min-h-[44px] !px-4 !py-2"
            :disabled="!selectedUserIds.length"
            @click="openBulkModal('selected', false)"
          >批量收回发单权限</button>
          <button
            type="button"
            class="btn-secondary min-h-[44px] !px-4 !py-2"
            :disabled="!selectedUserIds.length"
            @click="openBulkModal('selected', true)"
          >批量开通发单权限</button>
        </div>
      </div>
      <div class="mt-2 flex flex-wrap items-center gap-2 text-xs text-ink-3">
        <span class="font-medium text-ink-2">全部普通用户：</span>
        <button type="button" class="filter-pill" @click="openBulkModal('all', false)">全部收回发单权限</button>
        <button type="button" class="filter-pill" @click="openBulkModal('all', true)">全部开通发单权限</button>
        <span>只影响启用中的普通用户，管理员不受影响。</span>
      </div>

      <!-- 空态 -->
      <div v-if="!store.users.length" class="empty-state mt-6">
        <div class="empty-state__icon" aria-hidden="true">👥</div>
        <h3 class="empty-state__title">暂无用户</h3>
        <p class="empty-state__copy">换个关键词或筛选条件试试。</p>
      </div>

      <template v-else>
        <!-- 桌面（sm+）：数据表 -->
        <div class="mt-5 hidden overflow-x-auto sm:block">
          <table class="data-table hidden !min-w-[1060px] sm:table">
            <thead>
              <tr>
                <th class="w-10">
                  <input
                    type="checkbox"
                    :checked="allPageSelected"
                    :disabled="!pageSelectableUsers.length"
                    aria-label="全选本页普通用户"
                    @change="togglePageSelection"
                  />
                </th>
                <th>#ID</th>
                <th>用户</th>
                <th>角色</th>
                <th>状态</th>
                <th class="text-right">可用余额</th>
                <th class="text-right">当前保证金</th>
                <th class="text-right">累计收入</th>
                <th class="text-right">累计提现</th>
                <th>注册时间</th>
                <th class="text-right">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="user in store.users" :key="user.id">
                <td>
                  <input
                    type="checkbox"
                    :checked="selectedUserIds.includes(user.id)"
                    :disabled="!isSelectable(user)"
                    :aria-label="`选择用户 ${user.username}`"
                    @change="toggleUserSelection(user)"
                  />
                </td>
                <td class="tabular-nums text-ink-3">#{{ user.id }}</td>
                <td>
                  <div class="flex items-center gap-3">
                    <span class="user-avatar">{{ avatarText(user) }}</span>
                    <div class="min-w-0">
                      <p class="truncate font-medium text-ink-1">{{ user.username }}</p>
                      <p class="truncate text-xs text-ink-3">{{ user.email }}</p>
                      <div v-if="user.publish_banned === true || user.can_publish === false || user.can_accept === false" class="mt-1 flex flex-wrap gap-1">
                        <span v-if="user.publish_banned === true" class="badge-cancelled">封禁发单</span>
                        <span v-else-if="user.can_publish === false" class="badge-cancelled">未开通发单</span>
                        <span v-if="user.can_accept === false" class="badge-cancelled">禁接单</span>
                      </div>
                    </div>
                  </div>
                </td>
                <td><span :class="roleTagClass(user.role)">{{ roleLabel(user.role) }}</span></td>
                <td><span :class="user.is_active ? 'badge-approved' : 'badge-cancelled'">{{ user.is_active ? '启用' : '禁用' }}</span></td>
                <td class="text-right"><span class="font-semibold tabular-nums text-price">{{ formatPrice(user.wallet?.available) }}</span></td>
                <td class="text-right"><span class="font-semibold tabular-nums text-warning">{{ formatPrice(user.wallet?.deposit_balance) }}</span></td>
                <td class="text-right tabular-nums text-ink-2">{{ formatPrice(user.wallet?.total_income) }}</td>
                <td class="text-right tabular-nums text-ink-2">{{ formatPrice(user.wallet?.total_withdrawn) }}</td>
                <td class="whitespace-nowrap text-ink-3">{{ formatDateTime(user.created_at) }}</td>
                <td>
                  <div class="flex flex-wrap justify-end gap-1.5">
                    <button type="button" class="btn-ghost !px-3 !py-1.5" @click="openEdit(user)">编辑</button>
                    <button type="button" class="btn-secondary !px-3 !py-1.5" @click="openTransactions(user)">明细</button>
                    <button v-if="user.role !== 'ADMIN'" type="button" class="btn-ghost !px-3 !py-1.5" @click="openResetPassword(user)">重置密码</button>
                    <button type="button" class="btn-ghost !px-3 !py-1.5" @click="toggleStatus(user)">{{ user.is_active ? '禁用' : '启用' }}</button>
                    <button
                      type="button"
                      class="btn-ghost !px-3 !py-1.5"
                      :disabled="isSelf(user) || user.role === 'ADMIN'"
                      :title="user.role === 'ADMIN' ? '管理员发单不受限制' : (isSelf(user) ? '不能给自己设置' : '')"
                      @click="togglePublish(user)"
                    >{{ publishActionLabel(user) }}</button>
                    <button
                      type="button"
                      class="btn-ghost !px-3 !py-1.5"
                      :disabled="isSelf(user)"
                      :title="isSelf(user) ? '不能给自己设置' : ''"
                      @click="toggleAccept(user)"
                    >{{ (user.can_accept ?? true) ? '禁接单' : '解除禁接单' }}</button>
                    <button type="button" class="btn-ghost !px-3 !py-1.5" @click="openBalance(user)">调余额</button>
                    <button type="button" class="btn-ghost !px-3 !py-1.5" @click="openDeposit(user)">调保证金</button>
                    <button type="button" class="btn-ghost !px-3 !py-1.5" @click="openUserOrders(user)">订单</button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <!-- 移动端（<sm）：卡片列表 -->
        <div class="mt-5 space-y-3 sm:hidden">
          <article v-for="user in store.users" :key="user.id" class="rounded-tile border border-line-1 bg-surface-2 p-4">
            <div class="flex items-center gap-3">
              <input
                type="checkbox"
                :checked="selectedUserIds.includes(user.id)"
                :disabled="!isSelectable(user)"
                :aria-label="`选择用户 ${user.username}`"
                @change="toggleUserSelection(user)"
              />
              <span class="user-avatar">{{ avatarText(user) }}</span>
              <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-2">
                  <p class="truncate font-semibold text-ink-1">{{ user.username }}</p>
                  <span :class="roleTagClass(user.role)">{{ roleLabel(user.role) }}</span>
                  <span :class="user.is_active ? 'badge-approved' : 'badge-cancelled'">{{ user.is_active ? '启用' : '禁用' }}</span>
                  <span v-if="user.publish_banned === true" class="badge-cancelled">封禁发单</span>
                  <span v-else-if="user.can_publish === false" class="badge-cancelled">未开通发单</span>
                  <span v-if="user.can_accept === false" class="badge-cancelled">禁接单</span>
                </div>
                <p class="mt-0.5 truncate text-xs text-ink-3">#{{ user.id }} · {{ user.email }}</p>
              </div>
            </div>
            <p class="mt-3 text-xl font-semibold tabular-nums text-price">{{ formatPrice(user.wallet?.available) }}</p>
            <p class="mt-1 text-sm font-semibold tabular-nums text-warning">当前保证金 {{ formatPrice(user.wallet?.deposit_balance) }}</p>
            <p class="mt-1 text-xs tabular-nums text-ink-3">
              收入 {{ formatPrice(user.wallet?.total_income) }} · 提现 {{ formatPrice(user.wallet?.total_withdrawn) }} · 注册于 {{ formatDateTime(user.created_at) }}
            </p>
            <div class="mt-3 flex flex-wrap gap-2">
              <button type="button" class="btn-secondary min-h-[44px] !px-4 !py-2" @click="openTransactions(user)">明细</button>
              <button type="button" class="btn-ghost min-h-[44px] !px-4 !py-2" @click="openEdit(user)">编辑</button>
              <button v-if="user.role !== 'ADMIN'" type="button" class="btn-ghost min-h-[44px] !px-4 !py-2" @click="openResetPassword(user)">重置密码</button>
              <button type="button" class="btn-ghost min-h-[44px] !px-4 !py-2" @click="toggleStatus(user)">{{ user.is_active ? '禁用' : '启用' }}</button>
              <button
                type="button"
                class="btn-ghost min-h-[44px] !px-4 !py-2"
                :disabled="isSelf(user) || user.role === 'ADMIN'"
                :title="user.role === 'ADMIN' ? '管理员发单不受限制' : (isSelf(user) ? '不能给自己设置' : '')"
                @click="togglePublish(user)"
              >{{ publishActionLabel(user) }}</button>
              <button
                type="button"
                class="btn-ghost min-h-[44px] !px-4 !py-2"
                :disabled="isSelf(user)"
                :title="isSelf(user) ? '不能给自己设置' : ''"
                @click="toggleAccept(user)"
              >{{ (user.can_accept ?? true) ? '禁接单' : '解除禁接单' }}</button>
              <button type="button" class="btn-ghost min-h-[44px] !px-4 !py-2" @click="openBalance(user)">调余额</button>
              <button type="button" class="btn-ghost min-h-[44px] !px-4 !py-2" @click="openDeposit(user)">调保证金</button>
              <button type="button" class="btn-ghost min-h-[44px] !px-4 !py-2" @click="openUserOrders(user)">订单</button>
            </div>
          </article>
        </div>

        <!-- 分页 -->
        <div class="mt-5 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <p class="text-sm tabular-nums text-ink-2">
            第 {{ store.pagination.page }} / {{ store.pagination.pages || 1 }} 页，共 {{ store.pagination.total }} 人
          </p>
          <div class="flex gap-2">
            <button
              type="button"
              class="btn-secondary min-h-[44px] !px-4"
              :disabled="store.pagination.page <= 1"
              @click="load(store.pagination.page - 1)"
            >
              上一页
            </button>
            <button
              type="button"
              class="btn-secondary min-h-[44px] !px-4"
              :disabled="store.pagination.page >= store.pagination.pages"
              @click="load(store.pagination.page + 1)"
            >
              下一页
            </button>
          </div>
        </div>
      </template>
    </template>

    <!-- 批量发单权限二次确认 -->
    <div v-if="bulkModal" class="modal-scrim modal-scrim--sheet">
      <div class="absolute inset-0" aria-hidden="true" @click="closeBulkModal"></div>
      <div class="modal-card modal-sheet" role="dialog" aria-modal="true" aria-label="确认批量发单权限">
        <div class="relative z-10">
          <h3 class="text-2xl font-semibold text-ink-1">
            确认{{ bulkModal.can_publish ? '开通发单权限' : '收回发单权限' }}
          </h3>
          <p v-if="bulkModal.scope === 'selected'" class="mt-2 text-sm leading-6 text-ink-2">
            将对已勾选的 <span class="font-semibold text-ink-1">{{ bulkModal.user_ids.length }}</span> 名普通用户
            {{ bulkModal.can_publish ? '开通' : '收回' }}发单权限。管理员不在批量范围内。
          </p>
          <p v-else class="mt-2 text-sm leading-6 text-ink-2">
            <template v-if="bulkModal.previewLoading">正在获取受影响的用户人数…</template>
            <template v-else-if="bulkModal.eligible != null">
              将对全部 <span class="font-semibold text-ink-1">{{ bulkModal.eligible }}</span> 名启用中的普通用户
              {{ bulkModal.can_publish ? '开通' : '收回' }}发单权限；管理员、禁用用户不受影响。
            </template>
            <template v-else>
              将对全部 <span class="font-semibold text-ink-1">启用中的普通用户</span>
              {{ bulkModal.can_publish ? '开通' : '收回' }}发单权限；管理员、禁用用户不受影响。
            </template>
          </p>
          <p
            v-if="bulkModal.scope === 'all' && bulkModal.can_publish && bulkModal.pending > 0"
            class="mt-2 text-sm leading-6 text-warning"
          >
            其中 <span class="font-semibold">{{ bulkModal.pending }}</span> 名用户的待审核申请将一并自动通过（不逐人发送通知）。
          </p>
          <p v-if="bulkModal.scope === 'all' && bulkModal.previewError" class="mt-2 text-sm leading-6 text-danger">
            {{ bulkModal.previewError }}
          </p>
          <div class="message-info mt-4 text-sm leading-6">
            <template v-if="bulkModal.can_publish">
              开通发单权限会同时清除所选用户已有的发单封禁（若有）。
            </template>
            <template v-else>
              收回只撤销「已开通」标记，不是封禁：全站发单管控关闭时，未被封禁的用户仍可发单；重新开启后需重新申请或由管理员开通。个人封禁不受影响，被封禁用户始终不能发单。
            </template>
          </div>
          <div class="message-info mt-3">
            此操作立即生效；单人的权限仍可在下方列表逐条调整。
          </div>
          <div v-if="bulkModal.error" class="message-error mt-4">{{ bulkModal.error }}</div>
          <div class="mt-5 flex flex-wrap justify-end gap-2">
            <button type="button" class="btn-ghost min-h-[44px] !px-4" :disabled="bulkModal.submitting" @click="closeBulkModal">取消</button>
            <button
              type="button"
              :class="bulkModal.can_publish ? 'btn-primary' : 'btn-danger'"
              class="min-h-[44px] !px-5"
              :disabled="bulkModal.submitting"
              @click="confirmBulkPublish"
            >
              {{ bulkModal.submitting ? '处理中...' : '确认执行' }}
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- 重置密码确认弹窗 -->
    <div v-if="resetModal" class="modal-scrim modal-scrim--sheet">
      <div class="absolute inset-0" aria-hidden="true" @click="!resetModal.submitting && (resetModal = null)"></div>
      <div class="modal-card modal-sheet" role="dialog" aria-modal="true" aria-label="确认重置密码">
        <div class="relative z-10">
          <h3 class="text-2xl font-semibold text-ink-1">确认重置密码</h3>
          <p class="mt-2 text-sm text-ink-2">
            {{ resetModal.user.username }} · {{ resetModal.user.email }}
          </p>
          <div class="message-info mt-5">
            确认后该用户的旧密码立即失效。管理员账号不能在这里重置密码。
          </div>
          <div class="mt-4">
            <label class="label" for="reset-password-value">新密码</label>
            <input id="reset-password-value" v-model="resetModal.password" type="text" class="input font-mono" minlength="8" maxlength="128" :disabled="resetModal.submitting" />
          </div>
          <div v-if="resetModal.error" class="message-error mt-4">{{ resetModal.error }}</div>
          <div class="mt-5 flex justify-end gap-3">
            <button type="button" class="btn-ghost !px-4 !py-2" :disabled="resetModal.submitting" @click="resetModal = null">取消</button>
            <button type="button" class="btn-primary !px-5 !py-2" :disabled="resetModal.submitting || resetModal.password.length < 8" @click="confirmResetPassword">
              {{ resetModal.submitting ? '重置中...' : '确认重置' }}
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- 编辑用户弹窗 -->
    <div v-if="editModal" class="modal-scrim modal-scrim--sheet">
      <div class="absolute inset-0" aria-hidden="true" @click="editModal = null"></div>
      <div class="modal-card modal-sheet" role="dialog" aria-modal="true" aria-label="编辑用户">
        <div class="relative z-10">
          <h3 class="text-2xl font-semibold text-ink-1">编辑用户</h3>
          <p class="mt-2 text-sm text-ink-2">#{{ editModal.id }} · 当前角色：{{ roleLabel(editModal.originalRole) }}</p>

          <form class="mt-5 space-y-4" @submit.prevent="saveEdit">
            <div>
              <label class="label" for="edit-username">用户名</label>
              <input id="edit-username" v-model="editModal.username" type="text" class="input" maxlength="50" :disabled="editModal.submitting" />
              <p class="mt-1 text-xs text-ink-3">管理员修改用户名不受限制；用户自己每 90 天仅可修改一次</p>
            </div>
            <div class="grid gap-4 sm:grid-cols-2">
              <div>
                <label class="label" for="edit-phone">手机号</label>
                <input id="edit-phone" v-model="editModal.phone" type="tel" class="input" maxlength="20" :disabled="editModal.submitting" />
              </div>
              <div>
                <label class="label" for="edit-quota">打手名额</label>
                <input id="edit-quota" v-model.number="editModal.booster_quota" type="number" min="0" max="50" class="input" :disabled="editModal.submitting" />
              </div>
            </div>
            <div>
              <label class="label" for="edit-role">角色</label>
              <select id="edit-role" v-model="editModal.role" class="input" :disabled="editModal.submitting">
                <option v-for="option in editRoleOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
              </select>
              <p class="mt-1 text-xs text-ink-3">打手即普通注册用户（含历史 USER 角色）；不能降级自己的管理员角色。</p>
            </div>
            <div>
              <label class="label" for="edit-bio">简介</label>
              <textarea id="edit-bio" v-model="editModal.bio" rows="3" class="input resize-none" maxlength="500" :disabled="editModal.submitting"></textarea>
            </div>
            <label class="flex min-h-[44px] items-center gap-2 text-sm text-ink-2">
              <input v-model="editModal.is_verified" type="checkbox" :disabled="editModal.submitting" /> 已认证
            </label>

            <div v-if="editModal.error" class="message-error">{{ editModal.error }}</div>

            <div class="flex justify-end gap-3 pt-2">
              <button type="button" class="btn-ghost !px-4 !py-2" :disabled="editModal.submitting" @click="editModal = null">取消</button>
              <button type="submit" class="btn-primary !px-5 !py-2" :disabled="editModal.submitting">
                {{ editModal.submitting ? '保存中...' : '保存' }}
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>

    <!-- 调整余额弹窗 -->
    <div v-if="balanceModal" class="modal-scrim modal-scrim--sheet">
      <div class="absolute inset-0" aria-hidden="true" @click="balanceModal = null"></div>
      <div class="modal-card modal-sheet" role="dialog" aria-modal="true" aria-label="调整余额">
        <div class="relative z-10">
          <h3 class="text-2xl font-semibold text-ink-1">调整余额</h3>
          <p class="mt-2 text-sm text-ink-2">
            {{ balanceModal.user.username }} · 当前可用
            <span class="font-semibold tabular-nums text-price">{{ formatPrice(balanceModal.user.wallet?.available) }}</span>
          </p>

          <form class="mt-5 space-y-4" @submit.prevent="saveBalance">
            <div>
              <label class="label" for="balance-amount">金额（正数充值 / 负数扣减）</label>
              <input id="balance-amount" v-model="balanceModal.amount" type="number" step="0.01" class="input" placeholder="例如 100 或 -50" :disabled="balanceModal.submitting" />
            </div>
            <div>
              <label class="label" for="balance-reason">原因</label>
              <input id="balance-reason" v-model="balanceModal.reason" type="text" class="input" maxlength="200" placeholder="请填写调整原因" :disabled="balanceModal.submitting" />
            </div>

            <div v-if="balanceModal.error" class="message-error">{{ balanceModal.error }}</div>

            <div class="flex justify-end gap-3 pt-2">
              <button type="button" class="btn-ghost !px-4 !py-2" :disabled="balanceModal.submitting" @click="balanceModal = null">取消</button>
              <button type="submit" class="btn-primary !px-5 !py-2" :disabled="balanceModal.submitting">
                {{ balanceModal.submitting ? '提交中...' : '提交' }}
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>

    <!-- 调整保证金弹窗 -->
    <div v-if="depositModal" class="modal-scrim modal-scrim--sheet">
      <div class="absolute inset-0" aria-hidden="true" @click="depositModal = null"></div>
      <div class="modal-card modal-sheet" role="dialog" aria-modal="true" aria-label="调整保证金">
        <div class="relative z-10">
          <h3 class="text-2xl font-semibold text-ink-1">调整保证金</h3>
          <p class="mt-2 text-sm text-ink-2">
            {{ depositModal.user.username }} · 当前保证金
            <span class="font-semibold tabular-nums text-warning">{{ formatPrice(depositModal.user.wallet?.deposit_balance) }}</span>
          </p>
          <p class="mt-1 text-xs text-ink-3">保证金是独立余额池，与可用余额、冻结金额互不影响；调整记录会留在钱包流水中。</p>

          <form class="mt-5 space-y-4" @submit.prevent="saveDeposit">
            <div>
              <label class="label" for="deposit-delta">金额（正数存入 / 负数扣出）</label>
              <input id="deposit-delta" v-model="depositModal.delta" type="number" step="0.01" class="input" placeholder="例如 100 或 -50" :disabled="depositModal.submitting" />
            </div>
            <div>
              <label class="label" for="deposit-remark">备注</label>
              <input id="deposit-remark" v-model="depositModal.remark" type="text" class="input" maxlength="200" placeholder="请填写调整备注" :disabled="depositModal.submitting" />
            </div>

            <div v-if="depositModal.error" class="message-error">{{ depositModal.error }}</div>

            <div class="flex justify-end gap-3 pt-2">
              <button type="button" class="btn-ghost !px-4 !py-2" :disabled="depositModal.submitting" @click="depositModal = null">取消</button>
              <button type="submit" class="btn-primary !px-5 !py-2" :disabled="depositModal.submitting">
                {{ depositModal.submitting ? '提交中...' : '提交' }}
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>

    <!-- 余额明细弹窗 -->
    <div v-if="transactionsModal" class="modal-scrim modal-scrim--sheet">
      <div class="absolute inset-0" aria-hidden="true" @click="transactionsModal = null"></div>
      <div class="modal-card modal-sheet" role="dialog" aria-modal="true" aria-label="余额明细">
        <div class="relative z-10">
          <div class="flex items-start justify-between gap-3">
            <div class="min-w-0">
              <h3 class="text-2xl font-semibold text-ink-1">余额明细</h3>
              <p class="mt-2 truncate text-sm text-ink-2">{{ transactionsModal.user.username }} · #{{ transactionsModal.user.id }}</p>
            </div>
            <button type="button" class="btn-ghost shrink-0 !px-4 !py-2" @click="transactionsModal = null">关闭</button>
          </div>

          <!-- 钱包汇总 -->
          <div class="mt-5 grid grid-cols-2 gap-3 sm:grid-cols-5">
            <div class="info-tile">
              <p class="info-tile__label">可用余额</p>
              <p class="info-tile__value text-base font-semibold tabular-nums text-price">{{ formatPrice(transactionsModal.wallet?.available) }}</p>
            </div>
            <div class="info-tile">
              <p class="info-tile__label">冻结</p>
              <p class="info-tile__value text-base tabular-nums">{{ formatPrice(transactionsModal.wallet?.frozen) }}</p>
            </div>
            <div class="info-tile">
              <p class="info-tile__label">当前保证金</p>
              <p class="info-tile__value text-base font-semibold tabular-nums text-warning">{{ formatPrice(transactionsModal.wallet?.deposit_balance) }}</p>
            </div>
            <div class="info-tile">
              <p class="info-tile__label">累计收入</p>
              <p class="info-tile__value text-base tabular-nums">{{ formatPrice(transactionsModal.wallet?.total_income) }}</p>
            </div>
            <div class="info-tile">
              <p class="info-tile__label">累计提现</p>
              <p class="info-tile__value text-base tabular-nums">{{ formatPrice(transactionsModal.wallet?.total_withdrawn) }}</p>
            </div>
          </div>

          <!-- 流水列表（时间倒序） -->
          <div v-if="transactionsModal.loading" class="mt-5 space-y-2" aria-busy="true">
            <div v-for="n in 4" :key="`tx-skeleton-${n}`" class="skeleton h-16 !rounded-tile"></div>
          </div>
          <div v-else-if="transactionsModal.error" class="message-error mt-5">{{ transactionsModal.error }}</div>
          <div v-else-if="!transactionsModal.items.length" class="empty-state mt-5">
            <div class="empty-state__icon" aria-hidden="true">🧾</div>
            <h4 class="empty-state__title">暂无流水记录</h4>
            <p class="empty-state__copy">该用户产生收支后，明细会出现在这里。</p>
          </div>
          <ul v-else class="mt-5 space-y-2">
            <li v-for="tx in transactionsModal.items" :key="tx.id" class="rounded-tile border border-line-1 bg-surface-2 p-3">
              <div class="flex items-start justify-between gap-3">
                <div class="min-w-0">
                  <div class="flex flex-wrap items-center gap-2">
                    <p class="text-sm font-semibold text-ink-1">{{ txTypeLabel(tx.type) }}</p>
                    <button
                      v-if="tx.order_id"
                      type="button"
                      class="tag cursor-pointer tabular-nums transition-colors hover:border-primary hover:text-primary"
                      :aria-label="`查看订单 ${tx.order_id}`"
                      @click="goOrder(tx.order_id)"
                    >
                      #{{ tx.order_id }}
                    </button>
                  </div>
                  <p v-if="tx.remark" class="mt-1 break-words text-xs text-ink-3">{{ tx.remark }}</p>
                  <p class="mt-1 text-xs text-ink-3">{{ formatDateTime(tx.created_at) }}</p>
                </div>
                <div class="shrink-0 text-right">
                  <p class="text-sm font-semibold tabular-nums" :class="txAmountClass(tx.amount)">{{ txAmountLabel(tx.amount) }}</p>
                  <p class="mt-1 text-xs tabular-nums text-ink-3">余额 {{ formatPrice(tx.balance_after) }}</p>
                </div>
              </div>
            </li>
          </ul>

          <!-- 明细分页 -->
          <div v-if="!transactionsModal.loading && transactionsModal.pages > 1" class="mt-5 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <p class="text-sm tabular-nums text-ink-2">
              第 {{ transactionsModal.page }} / {{ transactionsModal.pages }} 页，共 {{ transactionsModal.total }} 条
            </p>
            <div class="flex gap-2">
              <button
                type="button"
                class="btn-secondary !px-4 !py-2"
                :disabled="transactionsModal.page <= 1"
                @click="loadTransactions(transactionsModal.page - 1)"
              >
                上一页
              </button>
              <button
                type="button"
                class="btn-secondary !px-4 !py-2"
                :disabled="transactionsModal.page >= transactionsModal.pages"
                @click="loadTransactions(transactionsModal.page + 1)"
              >
                下一页
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- 用户接单记录弹窗 -->
    <div v-if="userOrdersModal" class="modal-scrim modal-scrim--sheet">
      <div class="absolute inset-0" aria-hidden="true" @click="userOrdersModal = null"></div>
      <div class="modal-card modal-sheet" role="dialog" aria-modal="true" aria-label="用户接单记录">
        <div class="relative z-10">
          <div class="flex items-start justify-between gap-3">
            <div class="min-w-0">
              <h3 class="text-2xl font-semibold text-ink-1">接单记录</h3>
              <p class="mt-2 truncate text-sm text-ink-2">{{ userOrdersModal.user.username }} · #{{ userOrdersModal.user.id }}</p>
            </div>
            <button type="button" class="btn-ghost shrink-0 !px-4 !py-2" @click="userOrdersModal = null">关闭</button>
          </div>

          <!-- 状态筛选 -->
          <div class="mt-4">
            <select
              v-model="userOrdersModal.status"
              class="input min-h-[44px] sm:w-40"
              aria-label="接单状态筛选"
              @change="loadUserOrders(1)"
            >
              <option v-for="option in claimStatusFilterOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
            </select>
          </div>

          <!-- 加载骨架 -->
          <div v-if="userOrdersModal.loading" class="mt-5 space-y-2" aria-busy="true">
            <div v-for="n in 4" :key="`order-skeleton-${n}`" class="skeleton h-20 !rounded-tile"></div>
          </div>
          <div v-else-if="userOrdersModal.error" class="message-error mt-5">{{ userOrdersModal.error }}</div>
          <div v-else-if="!userOrdersModal.items.length" class="empty-state mt-5">
            <div class="empty-state__icon" aria-hidden="true">📦</div>
            <h4 class="empty-state__title">暂无接单记录</h4>
            <p class="empty-state__copy">该用户以打手身份接单后，记录会出现在这里。</p>
          </div>
          <ul v-else class="mt-5 space-y-2">
            <li
              v-for="item in userOrdersModal.items"
              :key="item.id"
              class="rounded-tile border border-line-1 bg-surface-2 p-3"
            >
              <div class="flex items-start justify-between gap-3">
                <div class="min-w-0">
                  <div class="flex flex-wrap items-center gap-2">
                    <button
                      v-if="item.order?.id"
                      type="button"
                      class="tag cursor-pointer tabular-nums transition-colors hover:border-primary hover:text-primary"
                      :aria-label="`查看订单 ${item.order.id}`"
                      @click="goOrder(item.order.id)"
                    >
                      #{{ item.order.id }}
                    </button>
                    <p class="truncate text-sm font-semibold text-ink-1">{{ claimOrderTitle(item) }}</p>
                    <span :class="getClaimStatusMeta(item.status).tagClass">{{ getClaimStatusMeta(item.status).label }}</span>
                  </div>
                  <p class="mt-1 text-xs text-ink-3">
                    {{ item.order?.game_name || '未知游戏' }}{{ item.order?.server ? ` · ${item.order.server}` : '' }} · 接单于 {{ formatDateTime(item.created_at) }}
                  </p>
                </div>
                <div class="shrink-0 text-right">
                  <p class="text-sm font-semibold tabular-nums text-price">{{ formatPrice(item.order?.price) }}</p>
                </div>
              </div>
            </li>
          </ul>

          <!-- 分页 -->
          <div v-if="!userOrdersModal.loading && userOrdersModal.pages > 1" class="mt-5 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <p class="text-sm tabular-nums text-ink-2">
              第 {{ userOrdersModal.page }} / {{ userOrdersModal.pages }} 页，共 {{ userOrdersModal.total }} 条
            </p>
            <div class="flex gap-2">
              <button
                type="button"
                class="btn-secondary !px-4 !py-2"
                :disabled="userOrdersModal.page <= 1"
                @click="loadUserOrders(userOrdersModal.page - 1)"
              >
                上一页
              </button>
              <button
                type="button"
                class="btn-secondary !px-4 !py-2"
                :disabled="userOrdersModal.page >= userOrdersModal.pages"
                @click="loadUserOrders(userOrdersModal.page + 1)"
              >
                下一页
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
/* 头像圈字：表格与移动卡片共用 */
.user-avatar {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  width: 36px;
  height: 36px;
  border-radius: 9999px;
  border: 1px solid var(--line-1);
  background: var(--surface-3);
  color: var(--ink-2);
  font-size: 14px;
  font-weight: 600;
}
</style>

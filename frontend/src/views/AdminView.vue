<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { useAuthStore } from '@/stores/auth'
import {
  useAfterSalesStore,
  AFTER_SALE_STATUS_OPTIONS,
  getAfterSaleStatusLabel,
  getAfterSaleStatusTagClass,
} from '@/stores/afterSales'
import AdminDashboard from '@/components/admin/AdminDashboard.vue'
import AdminOrderAnalytics from '@/components/admin/AdminOrderAnalytics.vue'
import AdminPublisherRanking from '@/components/admin/AdminPublisherRanking.vue'
import AdminUserList from '@/components/admin/AdminUserList.vue'
import AdminSiteSettings from '@/components/admin/AdminSiteSettings.vue'
import AdminStorageSettings from '@/components/admin/AdminStorageSettings.vue'
import AdminNotificationSounds from '@/components/admin/AdminNotificationSounds.vue'
import AdminPaymentSettings from '@/components/admin/AdminPaymentSettings.vue'
import AdminRechargeRecords from '@/components/admin/AdminRechargeRecords.vue'
import AdminServiceFeeSettings from '@/components/admin/AdminServiceFeeSettings.vue'
import AdminWithdrawalRuleSettings from '@/components/admin/AdminWithdrawalRuleSettings.vue'
import AdminWithdrawalCategorySettings from '@/components/admin/AdminWithdrawalCategorySettings.vue'
import AdminPayoutBatches from '@/components/admin/AdminPayoutBatches.vue'
import AdminDepositSettings from '@/components/admin/AdminDepositSettings.vue'
import AdminDepositLedger from '@/components/admin/AdminDepositLedger.vue'
import AdminAnnouncements from '@/components/admin/AdminAnnouncements.vue'
import AdminPublishApplications from '@/components/admin/AdminPublishApplications.vue'
import AdminBoosterTags from '@/components/admin/AdminBoosterTags.vue'
import AdminRiskBoosters from '@/components/admin/AdminRiskBoosters.vue'
import Lightbox from '@/components/Lightbox.vue'
import { useOrdersStore } from '@/stores/orders'
import { useGamesStore } from '@/stores/games'
import { useServiceFeeStore } from '@/stores/serviceFee'
import {
  useWalletStore,
  WITHDRAWAL_STATUS_OPTIONS,
  getChannelLabel,
  getWithdrawalStatusLabel,
  getWithdrawalStatusTagClass,
} from '@/stores/wallet'
import api from '@/utils/api'
import { formatDateTime, formatFeeRate, formatMoneyFixed, formatOrderPrice, formatPayoutDelay, formatPrice, parsePayoutDelay, serviceFeeBreakdown } from '@/utils/display'
import {
  ORDER_STATUS_OPTIONS,
  getOrderDisplayStatus,
  getOrderStatusBadgeClass,
  getOrderStatusLabel,
  getUserRoleLabel,
} from '@/utils/order'
import {
  GAME_CATEGORY_META,
  GAME_PLATFORM_META,
  getGameCategoryMeta,
  getGamePlatformLabel,
} from '@/utils/gameCatalog'
import { useWithdrawalPayoutStore } from '@/stores/withdrawalPayout'
import { PAYOUT_CATEGORIES, defaultBatchRemark } from '@/utils/withdrawalCategories'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const isAdmin = computed(() => authStore.isAdmin)
const gamesStore = useGamesStore()
const serviceFeeStore = useServiceFeeStore()
const globalServiceFeeRate = ref(0)
const individualServiceFeeEnabled = ref(false)
const ordersStore = useOrdersStore()
const walletStore = useWalletStore()
const afterSalesStore = useAfterSalesStore()
const withdrawalPayoutStore = useWithdrawalPayoutStore()

// ── 管理台导航：单一数据源 ───────────────────────────────────────────
// 23 个模块以前全塞在一条横向 pill 栏里，会折成两行并把「刷新」挤到边缘
// （老板 2026-12-11 反馈「太紧密、难受」）。现在改为按业务分组、桌面左侧
// 固定侧栏 + 组内子模块；标签文案保持原样，避免既有测试与外部链接失效。
//
// 结构：groups[].tabs[] —— 组的 key 用于折叠，tab.key 才是 activeTab 的值。
const ADMIN_TAB_GROUPS = [
  {
    key: 'orders',
    label: '订单与售后',
    tabs: [
      { key: 'orders', label: '派单管理' },
      { key: 'afterSales', label: '售后管理' },
      { key: 'order-analytics', label: '发单数据', adminOnly: true },
      { key: 'publisherRanking', label: '发单榜', adminOnly: true },
    ],
  },
  {
    key: 'finance',
    label: '资金',
    tabs: [
      { key: 'withdrawals', label: '提现处理' },
      { key: 'wallet-adjust', label: '钱包调账' },
      { key: 'payout-batches', label: '打款批次', adminOnly: true },
      { key: 'payment', label: '支付设置', adminOnly: true },
      { key: 'recharges', label: '支付记录', adminOnly: true },
      { key: 'service-fee', label: '服务费设置', adminOnly: true },
      { key: 'withdrawal-rule', label: '提现规则', adminOnly: true },
      { key: 'withdrawal-category', label: '提现分类', adminOnly: true },
    ],
  },
  {
    key: 'deposit',
    label: '保证金',
    tabs: [
      { key: 'deposit', label: '保证金管理', adminOnly: true },
      { key: 'depositLedger', label: '保证金流水', adminOnly: true },
    ],
  },
  {
    key: 'users',
    label: '用户',
    tabs: [
      { key: 'users', label: '用户管理', adminOnly: true },
      { key: 'riskBoosters', label: '嫌疑打手', adminOnly: true },
      { key: 'publishRequests', label: '发单申请', adminOnly: true },
      { key: 'boosterTags', label: '标签管理', adminOnly: true },
    ],
  },
  {
    key: 'content',
    label: '内容与站点',
    tabs: [
      { key: 'dashboard', label: '数据看板' },
      { key: 'games', label: '游戏管理' },
      { key: 'announcements', label: '公告管理', adminOnly: true },
      { key: 'site', label: '站点管理', adminOnly: true },
      { key: 'sounds', label: '通知音频', adminOnly: true },
    ],
  },
  {
    key: 'system',
    label: '系统',
    tabs: [{ key: 'storage', label: '对象存储', adminOnly: true }],
  },
]

// 从分组结构派生扁平 key 列表，保证校验与 UI 永不漂移
const TAB_KEYS = ADMIN_TAB_GROUPS.flatMap((group) => group.tabs.map((tab) => tab.key))

function normalizeTab(tab) {
  const value = Array.isArray(tab) ? tab[0] : tab
  return TAB_KEYS.includes(value) ? value : 'dashboard'
}

// 支持 /admin?tab=orders 直达指定 tab（大厅管理员「发布订单」入口跳转用）
const activeTab = ref(normalizeTab(route.query.tab))

// 分组折叠：默认展开包含当前 tab 的组，其余收起（首屏不至于一次列出 23 项）
const openGroups = ref(new Set([groupKeyForTab(activeTab.value)]))

function groupKeyForTab(tabKey) {
  const group = ADMIN_TAB_GROUPS.find((g) => g.tabs.some((t) => t.key === tabKey))
  return group ? group.key : ADMIN_TAB_GROUPS[0].key
}

function toggleGroup(groupKey) {
  const next = new Set(openGroups.value)
  if (next.has(groupKey)) next.delete(groupKey)
  else next.add(groupKey)
  openGroups.value = next
}

// 移动端折叠选择器（<lg 用它替代侧栏）
const mobileNavOpen = ref(false)

function selectTab(tabKey) {
  activeTab.value = tabKey
  mobileNavOpen.value = false
  // 把当前分组展开，避免切到别的组后该组仍收着
  const next = new Set(openGroups.value)
  next.add(groupKeyForTab(tabKey))
  openGroups.value = next
  // 同步到地址栏，刷新/分享后仍停在同一模块
  if (route.query.tab !== tabKey) {
    router.replace({ query: { ...route.query, tab: tabKey } }).catch(() => {})
  }
}

const activeTabLabel = computed(() => {
  for (const group of ADMIN_TAB_GROUPS) {
    const hit = group.tabs.find((t) => t.key === activeTab.value)
    if (hit) return hit.label
  }
  return '数据看板'
})

// 按 isAdmin 过滤后的分组（共享模块对普通运营也可见）
const visibleTabGroups = computed(() =>
  ADMIN_TAB_GROUPS.map((group) => ({
    ...group,
    tabs: group.tabs.filter((tab) => !tab.adminOnly || isAdmin.value),
  })).filter((group) => group.tabs.length > 0)
)

watch(
  () => route.query.tab,
  (tab) => {
    const next = normalizeTab(tab)
    if (next !== activeTab.value) {
      activeTab.value = next
    }
  }
)

const orders = ref([])
const loadingOrders = ref(false)
// 派单管理筛选：关键词（订单号/游戏/标题/需求，走后端 q）+ 状态下拉；
// 分页信息来自响应（此前只拉前 50 条且无翻页，第 51 条起的订单后台看不到）。
const orderSearch = ref('')
const orderStatusFilter = ref('')
const ordersPagination = ref({ page: 1, pages: 0, total: 0 })
// 顶部汇总条的数字不受当前筛选影响：page_size=1 只取 total（两条轻量请求）
const ordersOverview = ref({ total: 0, pendingReview: 0 })
const loadingGames = computed(() => gamesStore.adminLoading)
const loadingWithdrawals = computed(() => walletStore.adminWithdrawalsLoading)
const message = ref({ type: '', text: '' })
const submittingKey = ref('')

const withdrawalStatus = ref('PENDING')
// 提现分类（渠道）筛选：支付宝 / 微信 / 银行卡（历史）
const withdrawalChannel = ref('ALIPAY')
// 勾选加入打款批次的提现单 id（仅待审核 / 待打款可勾选；按勾选顺序排列）
const selectedWithdrawalIds = ref([])
// 已选 id → 金额（Number）。与 id 列表并存的单独 map，翻页/切筛选不清空时仍能算出合计
const selectedWithdrawalAmounts = ref({})
// 「全选当前筛选」的预览数据（count / total_amount / exceeded）；随列表加载一起刷新
const selectablePreview = ref(null)
const adjustForm = ref({ user_id: '', amount: '', reason: '' })
const adjustMessage = ref({ type: '', text: '' })
// 弹窗：assign（派单）/ reject（驳回提现）/ mark-paid（标记已打款）
const modal = ref(null)

const dashboardStats = computed(() => [
  { label: '待审核', value: ordersOverview.value.pendingReview },
  { label: '派单', value: ordersOverview.value.total },
  { label: '游戏', value: gamesStore.adminGames.length },
])

function messageClass(type) {
  if (type === 'success') return 'message-success'
  if (type === 'error') return 'message-error'
  return 'message-info'
}

async function fetchOrders(page = 1) {
  loadingOrders.value = true
  // 换筛选/翻页后清空勾选，避免把上一页的选择混进下一批操作
  selectedOrderIds.value = []
  try {
    const params = { page, page_size: 50 }
    if (orderSearch.value.trim()) params.q = orderSearch.value.trim()
    if (orderStatusFilter.value) params.status = orderStatusFilter.value
    const res = await api.get('/admin/orders', { params })
    orders.value = res.data.items
    ordersPagination.value = {
      page: res.data.page || 1,
      pages: res.data.pages || 0,
      total: res.data.total || 0,
    }
  } catch (error) {
    message.value = { type: 'error', text: error.message || '加载失败' }
  } finally {
    loadingOrders.value = false
  }
}

function handleOrderSearch() {
  fetchOrders(1)
}

function resetOrderFilters() {
  orderSearch.value = ''
  orderStatusFilter.value = ''
  fetchOrders(1)
}

// 汇总条总数：不带筛选各拉一页（page_size=1），避免被当前搜索/状态过滤带偏
async function fetchOrdersOverview() {
  try {
    const [all, pending] = await Promise.all([
      api.get('/admin/orders', { params: { page: 1, page_size: 1 } }),
      api.get('/admin/orders', { params: { page: 1, page_size: 1, status: 'DELIVERED' } }),
    ])
    ordersOverview.value = {
      total: all.data.total || 0,
      pendingReview: pending.data.total || 0,
    }
  } catch {
    // 汇总条失败不打扰主流程，保留上一次数字
  }
}

async function controlOrder(orderId, action) {
  submittingKey.value = `order-control-${orderId}`
  try {
    const response = await api.put(`/orders/${orderId}/claim-control`, { action })
    const index = orders.value.findIndex((order) => order.id === orderId)
    if (index !== -1) orders.value.splice(index, 1, response.data)
    message.value = { type: 'success', text: '订单控制已更新' }
  } catch (error) { message.value = { type: 'error', text: error.message || '订单控制失败' } }
  finally { submittingKey.value = '' }
}

async function bulkOrderAction(action) {
  if (!selectedOrderIds.value.length) return
  for (const id of selectedOrderIds.value) await controlOrder(id, action)
  selectedOrderIds.value = []
  await fetchOrders(ordersPagination.value.page)
}

// 卡片点击进入派单处理详情页（编辑 / 接单名单 / 审核 / 退款 / 干预均已迁移）
function goDispatchDetail(order) {
  router.push({ name: 'admin-dispatch-detail', params: { id: order.id } })
}

// ── 提现处理 ──

async function fetchWithdrawals(page = 1) {
  await walletStore.fetchAdminWithdrawals({
    status: withdrawalStatus.value,
    channel: withdrawalChannel.value,
    page,
  })
  // 「全选当前筛选」的预览：与列表一次成对刷新（多一次便宜的汇总查询）。
  // 失败时置 null，按钮隐藏，不影响列表本身。
  const preview = await walletStore.fetchSelectableWithdrawals({
    status: withdrawalStatus.value,
    channel: withdrawalChannel.value,
  })
  selectablePreview.value = preview.success ? preview.data : null
}

// 提现分类胶囊：银行卡渠道已下线，分类仅保留用于处理历史提现单（可审核 / 标记已打款），不参与批量打款
const withdrawalChannelPills = [
  { value: 'ALIPAY', label: '支付宝分类' },
  { value: 'WECHAT', label: '微信分类' },
  { value: 'BANK', label: '银行卡（历史）' },
]

function changeWithdrawalChannel(channel) {
  if (withdrawalChannel.value === channel) return
  withdrawalChannel.value = channel
  // 一个批次只收同一分类，混着别的分类建批会被后端拒绝，所以提前清掉勾选
  clearWithdrawalSelection()
  message.value = { type: 'info', text: '已切换提现分类，之前的勾选已清空' }
  fetchWithdrawals(1)
}

// 只有还在审核链上的提现单能进批次（后端同样拒绝已打款 / 已驳回）
function canSelectWithdrawal(item) {
  return item.status === 'PENDING' || item.status === 'APPROVED'
}

function isWithdrawalSelected(id) {
  return selectedWithdrawalIds.value.includes(id)
}

// 加入/移出勾选：id 列表与金额 map 同步增减，翻页后合计才不丢
function toggleWithdrawalSelection(item) {
  if (!canSelectWithdrawal(item)) return
  if (isWithdrawalSelected(item.id)) {
    removeWithdrawalFromSelection(item.id)
  } else {
    selectedWithdrawalIds.value = [...selectedWithdrawalIds.value, item.id]
    selectedWithdrawalAmounts.value = {
      ...selectedWithdrawalAmounts.value,
      // 批量打款按实际到账额汇总（已扣手续费），与后端批次 total_amount 一致
      [item.id]: Number(item.net_amount ?? item.amount),
    }
  }
}

// 单笔移出（被审核/驳回/打款处理后调用，避免留下已失效的勾选）
function removeWithdrawalFromSelection(id) {
  const amounts = { ...selectedWithdrawalAmounts.value }
  delete amounts[id]
  selectedWithdrawalAmounts.value = amounts
  selectedWithdrawalIds.value = selectedWithdrawalIds.value.filter((value) => value !== id)
}

function clearWithdrawalSelection() {
  selectedWithdrawalIds.value = []
  selectedWithdrawalAmounts.value = {}
}

// 已选金额：按 id 列表 + 金额 map 汇总（选择跨页保留，不能只统计当前页）
const selectedWithdrawalTotal = computed(() =>
  selectedWithdrawalIds.value.reduce((sum, id) => {
    const amount = Number(selectedWithdrawalAmounts.value[id])
    return sum + (Number.isFinite(amount) ? amount : 0)
  }, 0)
)

// 本页可勾选的提现（待审核 / 待打款）
const pageSelectableWithdrawals = computed(() =>
  walletStore.adminWithdrawals.filter((item) => canSelectWithdrawal(item))
)

// 「全选本页」的勾选态：本页可勾选的全部已选（且本页确实有可勾选项）
const allPageSelected = computed(
  () =>
    pageSelectableWithdrawals.value.length > 0 &&
    pageSelectableWithdrawals.value.every((item) => isWithdrawalSelected(item.id))
)

function togglePageSelection() {
  if (!pageSelectableWithdrawals.value.length) return
  const pageIds = pageSelectableWithdrawals.value.map((item) => item.id)
  if (allPageSelected.value) {
    const dropping = new Set(pageIds)
    const amounts = { ...selectedWithdrawalAmounts.value }
    pageIds.forEach((id) => delete amounts[id])
    selectedWithdrawalAmounts.value = amounts
    selectedWithdrawalIds.value = selectedWithdrawalIds.value.filter((id) => !dropping.has(id))
    return
  }
  // 已勾过的保持原位，只把本页没选上的追加进来；金额 map 同步写入
  const amounts = { ...selectedWithdrawalAmounts.value }
  const added = []
  pageSelectableWithdrawals.value.forEach((item) => {
    if (!isWithdrawalSelected(item.id)) {
      added.push(item.id)
      amounts[item.id] = Number(item.net_amount ?? item.amount)
    }
  })
  selectedWithdrawalAmounts.value = amounts
  selectedWithdrawalIds.value = [...selectedWithdrawalIds.value, ...added]
}

// 「全选当前筛选」：把预览里的 id + 金额全部并进勾选（幂等，已选的不会重复计数）
function selectAllMatchingFilter() {
  const preview = selectablePreview.value
  if (!preview || preview.exceeded || !preview.count) return
  const amounts = { ...selectedWithdrawalAmounts.value }
  const added = []
  preview.items.forEach((item) => {
    if (!isWithdrawalSelected(item.id)) {
      added.push(item.id)
      amounts[item.id] = Number(item.amount)
    }
  })
  selectedWithdrawalAmounts.value = amounts
  selectedWithdrawalIds.value = [...selectedWithdrawalIds.value, ...added]
  message.value = {
    type: 'success',
    text: `已选入 ${preview.count} 笔，可翻页继续勾选或直接创建批次`,
  }
}

// ── 打款批次：提现处理勾选 → 建批 → 「打款批次」页导回执 ──

const payoutCategoryOptions = PAYOUT_CATEGORIES.map((item) => ({ value: item.value, label: item.label }))
const showPayoutBatchModal = ref(false)
const payoutBatchForm = reactive({ category: 'ALIPAY', remark: '' })
const payoutBatchError = ref('')

function openPayoutBatchModal() {
  if (!selectedWithdrawalIds.value.length) return
  payoutBatchError.value = ''
  // 按当前分类预选（银行卡不参与批量打款，入口已禁用，这里兜底按支付宝）
  payoutBatchForm.category = withdrawalChannel.value === 'BANK' ? 'ALIPAY' : withdrawalChannel.value
  payoutBatchForm.remark = defaultBatchRemark()
  showPayoutBatchModal.value = true
}

function closePayoutBatchModal() {
  if (withdrawalPayoutStore.submitting) return
  showPayoutBatchModal.value = false
}

async function submitPayoutBatch() {
  payoutBatchError.value = ''
  if (!selectedWithdrawalIds.value.length) {
    payoutBatchError.value = '请先勾选要加入批次的提现'
    return
  }
  const count = selectedWithdrawalIds.value.length
  const totalText = formatPrice(selectedWithdrawalTotal.value)
  const result = await withdrawalPayoutStore.createBatch({
    ids: [...selectedWithdrawalIds.value],
    category: payoutBatchForm.category,
    remark: payoutBatchForm.remark,
  })
  if (!result.success) {
    payoutBatchError.value = formatApiError(result.error) || '创建打款批次失败'
    return
  }
  showPayoutBatchModal.value = false
  clearWithdrawalSelection()
  message.value = { type: 'success', text: `已创建打款批次：${count} 笔，合计 ${totalText}` }
  activeTab.value = 'payout-batches'
}

function withdrawalApplicant(item) {
  return (
    item.username ||
    item.user?.username ||
    (item.user_id != null ? `用户 #${item.user_id}` : '未知用户')
  )
}

// ── 提现详情弹窗：卡片点击查看申请全量信息 + 收款二维码 ──

const withdrawalDetail = ref(null)

function openWithdrawalDetail(item) {
  withdrawalDetail.value = item
}

function closeWithdrawalDetail() {
  withdrawalDetail.value = null
}

// 复用订单灯箱展示收款二维码（点击放大）
function openWithdrawalQrcode(item) {
  if (!item?.qrcode_url) return
  orderLightbox.value = { visible: true, images: [{ url: item.qrcode_url, name: '收款二维码' }], index: 0 }
}

async function approveWithdrawal(item) {
  submittingKey.value = `withdrawal-${item.id}`
  const result = await walletStore.reviewWithdrawal(item.id, 'approve')
  if (result.success) {
    // 处理过的单不再是可勾选状态，从勾选里摘掉，避免合计里留一笔死单
    removeWithdrawalFromSelection(item.id)
    message.value = { type: 'success', text: '提现申请已通过，等待打款' }
    if (withdrawalDetail.value?.id === item.id) closeWithdrawalDetail()
    await fetchWithdrawals(walletStore.adminWithdrawalsPagination.page)
  } else {
    message.value = { type: 'error', text: result.error || '操作失败' }
  }
  submittingKey.value = ''
}

// ── 弹窗（派单 / 驳回提现 / 标记已打款）──

function openAssignModal(order) {
  modal.value = {
    type: 'assign',
    orderId: order.id,
    gameName: order.game_name,
    booster_id: '',
    reason: '',
    error: '',
    submitting: false,
  }
}

function openRejectModal(item) {
  closeWithdrawalDetail()
  modal.value = {
    type: 'reject',
    withdrawalId: item.id,
    amount: item.amount,
    reason: '',
    error: '',
    submitting: false,
  }
}

function openMarkPaidModal(item) {
  closeWithdrawalDetail()
  modal.value = {
    type: 'mark-paid',
    withdrawalId: item.id,
    // 展示渠道实际打款额（已扣手续费），避免管理员按申请金额多打
    amount: item.net_amount ?? item.amount,
    payment_reference: '',
    error: '',
    submitting: false,
  }
}

function closeModal() {
  modal.value = null
}

function modalTitle() {
  if (modal.value?.type === 'assign') return '订单派单'
  if (modal.value?.type === 'reject') return '驳回提现'
  if (modal.value?.type === 'mark-paid') return '标记已打款'
  if (modal.value?.type === 'after-sale-approve') return '通过售后申请'
  if (modal.value?.type === 'after-sale-reject') return '驳回售后申请'
  if (modal.value?.type === 'after-sale-close') return '取消售后'
  return ''
}

async function submitModal() {
  if (!modal.value) return
  const state = modal.value
  state.error = ''

  if (state.type === 'assign') {
    const boosterId = Number(state.booster_id)
    if (!state.booster_id || !Number.isInteger(boosterId) || boosterId <= 0) {
      state.error = '请填写有效的打手用户 ID'
      return
    }
  }

  if (state.type === 'reject' && !state.reason.trim()) {
    state.error = '请填写驳回原因'
    return
  }

  if (state.type === 'after-sale-reject' && !state.reason.trim()) {
    state.error = '请填写驳回原因'
    return
  }

  // 取消售后：必填原因，与驳回同款拦截
  if (state.type === 'after-sale-close' && !state.reason.trim()) {
    state.error = '请填写取消原因'
    return
  }

  // 裁定额：留空=按申请金额全额扣划（后端默认口径）；填了则必须 >0 且不超过申请金额
  if (state.type === 'after-sale-approve' && state.amount !== '' && state.amount != null) {
    const amount = Number(state.amount)
    if (!Number.isFinite(amount) || amount <= 0 || amount > Number(state.appliedAmount)) {
      state.error = `裁定额必须大于 0 且不超过申请金额 ${formatPrice(state.appliedAmount)}`
      return
    }
  }

  if (state.type === 'mark-paid' && !state.payment_reference.trim()) {
    state.error = '请填写打款流水号'
    return
  }

  state.submitting = true

  if (state.type === 'assign') {
    const result = await walletStore.assignOrder(state.orderId, Number(state.booster_id), state.reason.trim())
    if (!result.success) {
      state.error = result.error || '派单失败'
      state.submitting = false
      return
    }
    message.value = { type: 'success', text: `订单 #${state.orderId} 已派单` }
    await fetchOrders()
  } else if (state.type === 'reject') {
    const result = await walletStore.reviewWithdrawal(state.withdrawalId, 'reject', state.reason.trim())
    if (!result.success) {
      state.error = result.error || '操作失败'
      state.submitting = false
      return
    }
    // 被驳回的单已不可勾选，摘出勾选（含金额），免得合计里留一笔失效单
    removeWithdrawalFromSelection(state.withdrawalId)
    message.value = { type: 'success', text: '提现申请已驳回' }
    await fetchWithdrawals(walletStore.adminWithdrawalsPagination.page)
  } else if (state.type === 'mark-paid') {
    const result = await walletStore.markPaid(state.withdrawalId, state.payment_reference.trim())
    if (!result.success) {
      state.error = result.error || '操作失败'
      state.submitting = false
      return
    }
    // 已打款的单到达终态，同样摘出勾选
    removeWithdrawalFromSelection(state.withdrawalId)
    message.value = { type: 'success', text: '已标记已打款' }
    await fetchWithdrawals(walletStore.adminWithdrawalsPagination.page)
  } else if (state.type === 'after-sale-approve' || state.type === 'after-sale-reject' || state.type === 'after-sale-close') {
    const action = state.type === 'after-sale-close' ? 'close' : (state.type === 'after-sale-approve' ? 'approve' : 'reject')
    const result = await afterSalesStore.reviewAfterSale(state.afterSaleId, {
      action,
      reason: state.reason.trim(),
      // 裁定额只随 approve 提交：留空则整个字段不发，走后端「默认按申请金额」；
      // 填了才传（上面已校验 >0 且不超过申请金额）
      ...(action === 'approve' && state.amount !== '' && state.amount != null
        ? { amount: Number(state.amount) }
        : {}),
    })
    if (!result.success) {
      state.error = result.error || '操作失败'
      state.submitting = false
      return
    }
    message.value = {
      type: 'success',
      text: action === 'approve'
        ? '售后申请已通过，款项已划转'
        : action === 'close' ? '售后申请已取消' : '售后申请已驳回',
    }
    await fetchAfterSales(afterSalesStore.adminAfterSalesPagination.page)
  }

  closeModal()
}

// ── 售后管理 ──
// 列表/审核统一走 afterSales store；PENDING 三动作：
// 售后成功=确认弹窗（可裁额，注明扣划划转）、驳回=必填原因、
// 取消售后=必填原因（仅关案不扣款）；原因空值前端拦截，与驳回提现同口径。
const afterSaleStatus = ref('PENDING')
const afterSaleOrderId = ref('')
const afterSaleSearch = ref('')
// 展开全文的售后单（原因较长时卡片只显示截断文案）
const afterSaleReasonDetail = ref(null)

async function fetchAfterSales(page = 1) {
  await afterSalesStore.fetchAdminAfterSales({
    status: afterSaleStatus.value,
    orderId: afterSaleOrderId.value.trim() || undefined,
    q: afterSaleSearch.value.trim() || undefined,
    page,
  })
}

function afterSaleBossName(item) {
  return item?.requester?.username || item?.boss?.username || item?.requester_name || '—'
}

function afterSaleBoosterName(item) {
  return item?.booster?.username || item?.booster_name || item?.order?.booster?.username || '—'
}

function afterSaleOrderLabel(item) {
  const order = item?.order || {}
  const id = order.id ?? item?.order_id
  return { id: id ?? '—', title: order.title || order.game_name || '售后订单' }
}

function afterSaleImageList(item) {
  const images = item?.images
  if (!Array.isArray(images)) return []
  return images
    .map((image) => (typeof image === 'string' ? { url: image } : image))
    .filter((image) => image?.url)
}

// 售后凭证：站内灯箱预览（复用订单图片/收款二维码同一个 orderLightbox 实例，
// 不再 window.open 把图片 URL 当新页面——微信内置浏览器没有标签页，会直接跳出站内）。
// 单实例语义：每次点击整对象覆盖 {visible, images, index}，不会残留上一层图片。
function openAfterSaleLightbox(item, index) {
  const images = afterSaleImageList(item)
  if (!images.length) return
  orderLightbox.value = { visible: true, images, index }
}

function openAfterSaleApproveModal(item) {
  modal.value = {
    type: 'after-sale-approve',
    afterSaleId: item.id,
    // amount = 弹窗内的裁定额（默认=申请金额，直接绑输入框，上方扣划文案随之联动）；
    // appliedAmount = 申请金额，只读，用于输入框 max / placeholder / 提交校验
    amount: item.amount,
    appliedAmount: item.amount,
    reason: '',
    error: '',
    submitting: false,
  }
}

function openAfterSaleRejectModal(item) {
  modal.value = {
    type: 'after-sale-reject',
    afterSaleId: item.id,
    amount: item.amount,
    reason: '',
    error: '',
    submitting: false,
  }
}

// 取消售后：仅关闭案件、不涉及扣款，但必须留原因（与驳回同款必填拦截）
function openAfterSaleCloseModal(item) {
  modal.value = {
    type: 'after-sale-close',
    afterSaleId: item.id,
    amount: item.amount,
    reason: '',
    error: '',
    submitting: false,
  }
}

// ── 钱包调账 ──

async function submitAdjust() {
  adjustMessage.value = { type: '', text: '' }

  const userId = Number(adjustForm.value.user_id)
  const amount = Number(adjustForm.value.amount)

  if (!adjustForm.value.user_id || !Number.isInteger(userId) || userId <= 0) {
    adjustMessage.value = { type: 'error', text: '请输入有效的用户 ID' }
    return
  }
  if (adjustForm.value.amount === '' || !Number.isFinite(amount) || amount === 0) {
    adjustMessage.value = { type: 'error', text: '金额不能为 0（正数充值、负数扣减）' }
    return
  }
  if (!adjustForm.value.reason.trim()) {
    adjustMessage.value = { type: 'error', text: '请填写调账原因' }
    return
  }

  submittingKey.value = 'wallet-adjust'
  const result = await walletStore.adjustWallet(userId, amount, adjustForm.value.reason.trim())
  if (result.success) {
    adjustMessage.value = {
      type: 'success',
      text: `用户 #${userId} 调账成功（${amount > 0 ? '+' : ''}${formatPrice(amount)}）`,
    }
    adjustForm.value = { user_id: '', amount: '', reason: '' }
  } else {
    adjustMessage.value = { type: 'error', text: result.error || '调账失败' }
  }
  submittingKey.value = ''
}

// ── 错误信息格式化（后端 detail 可能是字符串，也可能是 422 校验数组）──

function formatApiError(value) {
  if (Array.isArray(value)) {
    return value
      .map((item, index) => `${index + 1}. ${item?.msg || JSON.stringify(item)}`)
      .join('；')
  }
  return value
}

// ── 发布订单（管理员发单：POST /orders/create → 大厅 PENDING + 广播打手）──

const publishModal = ref(null)
const attachmentTypes = ['image/png', 'image/jpeg', 'image/webp']
const maxAttachmentCount = 5
const maxAttachmentSize = 10 * 1024 * 1024

function validateOrderAttachments(files) {
  const selected = Array.from(files || [])
  if (selected.length > maxAttachmentCount) return '订单最多上传5张图片'
  const invalid = selected.find((file) => !attachmentTypes.includes((file.type || '').toLowerCase()))
  if (invalid) return `仅支持 PNG、JPEG、WebP 图片：${invalid.name}`
  const oversized = selected.find((file) => file.size > maxAttachmentSize)
  if (oversized) return `单张图片不能超过10MB：${oversized.name}`
  return ''
}

async function uploadOrderAttachments(orderId, files, state) {
  const selected = Array.from(files || [])
  for (let index = 0; index < selected.length; index += 1) {
    const file = selected[index]
    state.uploading = `${index + 1}/${selected.length}`
    const body = new FormData()
    body.append('attachment', file)
    try {
      await api.post(`/orders/${orderId}/attachments`, body, {
        headers: { 'Content-Type': 'multipart/form-data' },
        onUploadProgress: (event) => {
          const percent = event.total ? Math.round((event.loaded / event.total) * 100) : 0
          state.uploadProgress = `${index + 1}/${selected.length}（${percent}%）`
        },
      })
    } catch (error) {
      throw new Error(`第 ${index + 1} 张图片上传失败：${error.message || '请稍后重试'}`)
    }
  }
  state.uploading = ''
  state.uploadProgress = ''
}

const ADMIN_PUBLISH_SERVICE_TYPE = '陪玩'

// 到账时效快捷选项：点选后填入天/小时输入框
const publishPayoutDelayShortcuts = [
  { label: '1天', days: 1, hours: '' },
  { label: '3天', days: 3, hours: '' },
  { label: '7天', days: 7, hours: '' },
  { label: '12小时', days: '', hours: 12 },
  { label: '1天12小时', days: 1, hours: 12 },
]

const publishServiceFeeShortcuts = [
  { label: '5%', rate: '5' },
  { label: '8%', rate: '8' },
  { label: '10%', rate: '10' },
]

const publishServiceFeePreview = computed(() => {
  const state = publishModal.value
  if (!state || !state.service_fee_enabled) return null
  const price = Number(state.price)
  if (!Number.isFinite(price) || price <= 0) return null
  const typed = Number(state.service_fee_rate)
  const rate = state.service_fee_rate === '' ? globalServiceFeeRate.value : typed
  const breakdown = serviceFeeBreakdown(price, Number.isFinite(rate) ? rate : 0)
  return { price, ratePercent: breakdown.ratePercent, fee: breakdown.fee, net: breakdown.net }
})

function applyPublishServiceFeeShortcut(shortcut) {
  if (publishModal.value) publishModal.value.service_fee_rate = shortcut.rate
}

function applyPublishPayoutDelayShortcut(shortcut) {
  if (!publishModal.value) return
  publishModal.value.payout_delay_days = shortcut.days
  publishModal.value.payout_delay_hours = shortcut.hours
}

const publishGameOptions = computed(() => gamesStore.adminGames)
const hasActivePublishGame = computed(() => publishGameOptions.value.some((game) => game.is_active))
const selectedPublishGame = computed(() => {
  const gameId = Number(publishModal.value?.game_id)
  return publishGameOptions.value.find((game) => game.id === gameId) || null
})

async function openPublishModal() {
  const feeResult = await serviceFeeStore.fetchSettings(true)
  if (feeResult.success) {
    globalServiceFeeRate.value = Number(feeResult.data?.service_fee_rate ?? 0)
    individualServiceFeeEnabled.value = Boolean(feeResult.data?.individual_service_fee_enabled)
  }
  publishModal.value = {
    game_id: '',
    title: '',
    intro: '',
    price: '100',
    max_claims: 1,
    deadline: '',
    attachments: null,
    description: '',
    service_type: ADMIN_PUBLISH_SERVICE_TYPE,
    server: '',
    boss_contact: '',
    compensation_enabled: false,
    compensation_amount: '',
    // 最低保证金要求：留空 = 不限制
    min_deposit_required: '',
    service_fee_enabled: globalServiceFeeRate.value > 0,
    service_fee_rate: '',
    payout_delay_days: '',
    payout_delay_hours: '',
    error: '',
    submitting: false,
    uploading: '',
    uploadProgress: '',
  }

  if (!gamesStore.adminGames.length) {
    await gamesStore.fetchAdminGames({ pageSize: 200 })
  }

  // 默认选中第一个已上架游戏；全部未上架时也可选择未上架游戏发单
  if (publishModal.value && !publishModal.value.game_id) {
    const games = gamesStore.adminGames
    const firstActive = games.find((game) => game.is_active)
    publishModal.value.game_id = (firstActive || games[0])?.id ?? ''
  }
}

function closePublishModal() {
  publishModal.value = null
}

async function submitPublishModal() {
  const state = publishModal.value
  if (!state) return
  state.error = ''

  const attachmentError = validateOrderAttachments(state.attachments)
  if (attachmentError) {
    state.error = attachmentError
    return
  }

  const game = selectedPublishGame.value
  if (!game) {
    state.error = gamesStore.adminGames.length
      ? '请选择游戏'
      : '暂无游戏可选，请先在「游戏管理」中新建游戏'
    return
  }
  // 价格：只发单一 {price}（区间价格已下线）
  const price = Number(state.price)
  if (!Number.isFinite(price) || price <= 0) {
    state.error = '请填写大于 0 的价格'
    return
  }

  // 新增字段校验：老板ID 必填且 ≤64 字；赔偿金开启后必须 >0；到账时效 1-5 天
  const bossContact = state.boss_contact.trim()
  if (!bossContact) {
    state.error = '请填写老板ID'
    return
  }
  if (bossContact.length > 64) {
    state.error = '老板ID不能超过 64 个字符'
    return
  }

  let compensationAmount = null
  if (state.compensation_enabled) {
    compensationAmount = Number(state.compensation_amount)
    if (!Number.isFinite(compensationAmount) || compensationAmount <= 0) {
      state.error = '炸单赔偿金需为大于 0 的金额'
      return
    }
  }

  // 管理员弹窗保持最简：不填 = 不限制，填了就要求 >0（可带小数，按填写值校验）
  const minDepositInput = String(state.min_deposit_required ?? '').trim()
  let minDepositRequired = null
  if (minDepositInput !== '') {
    minDepositRequired = Number(minDepositInput)
    if (!Number.isFinite(minDepositRequired) || minDepositRequired <= 0) {
      state.error = '保证金要求需为大于 0 的金额'
      return
    }
  }

  const payoutDelay = parsePayoutDelay(state.payout_delay_days, state.payout_delay_hours)
  if (payoutDelay.error) {
    state.error = payoutDelay.error
    return
  }

  let serviceFeeRate = null
  if (individualServiceFeeEnabled.value && state.service_fee_enabled && state.service_fee_rate !== '') {
    serviceFeeRate = Number(state.service_fee_rate)
    if (!Number.isFinite(serviceFeeRate) || serviceFeeRate < 0 || serviceFeeRate > 100) {
      state.error = '服务费费率需为 0-100 之间的数值'
      return
    }
  }

  state.submitting = true
  const payload = {
    game_id: game.id,
    game_name: game.name,
    // 标题必填（2026-10-19 老板拍板）：管理员没填就按「游戏名 派单」自动生成，
    // 保证派单列表和大厅卡片都有可读标题，不再落到「无标题订单」。
    title: state.title.trim() || `${game.name} 派单`,
    intro: state.intro.trim() || state.description.trim() || null,
    price,
    max_claims: Number(state.max_claims) || 1,
    deadline: state.deadline || null,
    // 需求描述可选：留空不传，后端归一为 NULL
    description_raw: state.description.trim() || null,
    service_type: ADMIN_PUBLISH_SERVICE_TYPE,
    server: state.server.trim() || null,
    boss_contact: bossContact || null,
    payout_delay_days: payoutDelay.days,
    payout_delay_hours: payoutDelay.hours,
  }
  if (state.compensation_enabled) {
    payload.compensation_amount = compensationAmount
  }
  // 未开启时整个键都不发（后端默认不限制）
  if (minDepositRequired != null) {
    payload.min_deposit_required = minDepositRequired
  }
  if (individualServiceFeeEnabled.value) {
    payload.service_fee_enabled = state.service_fee_enabled
    if (serviceFeeRate != null) payload.service_fee_rate = serviceFeeRate
  }
  const result = await ordersStore.createOrder(payload)
  if (!result.success) {
    state.submitting = false
    state.error = formatApiError(result.error) || '发布失败'
    return
  }

  try {
    await uploadOrderAttachments(result.data.id, state.attachments, state)
  } catch (error) {
    state.submitting = false
    state.uploading = ''
    state.error = `订单已创建，但${error.message}`
    await fetchOrders()
    return
  }
  state.submitting = false
  message.value = { type: 'success', text: `订单 #${result.data?.id ?? ''} 已发布到大厅，等待打手接单` }
  closePublishModal()
  await Promise.all([fetchOrders(), fetchOrdersOverview()])
}

// ── 订单卡片展示（标题 / 简介 / 价格 / 名额 / 附件缩略图 + Lightbox）──

function orderCardTitle(order) {
  return order.title || `#${order.id} ${order.game_name}`
}

function buildOrderSummary(order) {
  if (order.intro) return order.intro
  const detail = order.ai_tags?.detail || {}
  const requirements = Array.isArray(detail.requirements) ? detail.requirements.filter(Boolean) : []
  const pieces = [order.service_type, order.server, detail.role, requirements[0]].filter(Boolean)
  if (pieces.length) return pieces.join(' · ')
  const raw = order.description_raw || order.description || ''
  return raw.length > 28 ? `${raw.slice(0, 28)}...` : raw
}

function orderPriceLabel(order) {
  return formatOrderPrice(order)
}

function orderClaimLabel(order) {
  return `当前情况 ${Number(order.claimed_count ?? 0)}/${Number(order.max_claims ?? 0)}`
}

// 发布人（用户发单时序列化带 user；管理员发单无托管）
function orderPublisher(order) {
  return order.user?.username || (order.user_id != null ? `用户 #${order.user_id}` : '')
}

// 区分来源：管理员自己派的 vs 普通用户派的
function isUserPublished(order) {
  return order.user?.role && order.user.role !== 'ADMIN'
}

function orderEscrowLabel(order) {
  const amount = Number(order.escrow_amount ?? 0)
  return amount > 0 ? `托管 ${formatPrice(amount)}` : ''
}

// 附件归一化：元素为 {url,name} 对象（后端 OrderAttachment）或历史遗留字符串
function normalizeOrderAttachments(value) {
  if (!Array.isArray(value)) return []
  return value
    .map((item) => (typeof item === 'string' ? { url: item, name: '' } : { url: item?.url || '', name: item?.name || '' }))
    .filter((item) => item.url)
}

const orderLightbox = ref({ visible: false, images: [], index: 0 })

function openOrderLightbox(order, index) {
  orderLightbox.value = { visible: true, images: normalizeOrderAttachments(order.attachments), index }
}

// DELIVERED 在派单语境下是"待老板审核"；取消协商挂起时显「申请取消中」
function dispatchStatusLabel(order) {
  if (getOrderDisplayStatus(order) === 'CANCELLING') return '申请取消中'
  return order.status === 'DELIVERED' ? '待审核' : getOrderStatusLabel(order.status)
}

// ── 游戏管理（GET/POST/PUT/DELETE /admin/games，全量含未上架）──

const gameStatusFilter = ref('')
const gameModal = ref(null)
const gameDeleteModal = ref(null)
const selectedGameIds = ref([])
const logoInputs = ref({})
const selectedOrderIds = ref([])

const gameStatusOptions = [
  { value: '', label: '全部状态' },
  { value: 'active', label: '已上架' },
  { value: 'inactive', label: '未上架' },
]

const gameCategoryOptions = GAME_CATEGORY_META.map((meta) => ({ value: meta.value, label: meta.label }))
const gamePlatformOptions = Object.entries(GAME_PLATFORM_META).map(([value, meta]) => ({ value, label: meta.label }))

async function fetchGamesWithFilter(page = 1) {
  await gamesStore.fetchAdminGames({
    page,
    pageSize: 200,
    isActive:
      gameStatusFilter.value === 'active'
        ? true
        : gameStatusFilter.value === 'inactive'
          ? false
          : undefined,
  })
}

function handleGamePageChange(page) {
  const pagination = gamesStore.adminPagination
  if (page < 1 || page > pagination.pages || page === pagination.page) {
    return
  }
  fetchGamesWithFilter(page)
}

// 新建游戏默认模板：按分类推导（后端 GameCreate 必填 service_template）
function buildDefaultServiceTemplate(category) {
  const hasRankSystem = ['MOBA', 'FPS', 'RACING', 'CARD'].includes(category)
  return {
    service_types: ['代练上分', '陪玩', '教学'],
    has_rank_system: hasRankSystem,
    rank_tiers: hasRankSystem ? ['青铜', '白银', '黄金', '铂金', '钻石', '大师', '王者'] : [],
    servers: [],
    roles: [],
    custom_fields: [],
  }
}

function toggleGameSelection(id) {
  selectedGameIds.value = selectedGameIds.value.includes(id) ? selectedGameIds.value.filter((item) => item !== id) : [...selectedGameIds.value, id]
}

function toggleAllGames() {
  selectedGameIds.value = selectedGameIds.value.length === gamesStore.adminGames.length ? [] : gamesStore.adminGames.map((game) => game.id)
}

async function bulkGameAction(action) {
  const result = await gamesStore.bulkAction(action, selectedGameIds.value)
  if (result.success) {
    message.value = { type: 'success', text: action === 'delete' ? '游戏已批量删除' : action === 'activate' ? '游戏已批量上架' : '游戏已批量下架' }
    selectedGameIds.value = []
  } else message.value = { type: 'error', text: formatApiError(result.error) || '批量操作失败' }
}

function handleLogoChange(gameId, event) {
  const file = event.target.files?.[0]
  if (!file) return
  submittingKey.value = `logo-${gameId}`
  gamesStore.uploadLogo(gameId, file).then((result) => {
    message.value = result.success ? { type: 'success', text: 'Logo 已更新' } : { type: 'error', text: result.error || 'Logo 上传失败' }
    submittingKey.value = ''
    event.target.value = ''
  })
}

function openGameCreateModal() {
  gameModal.value = {
    mode: 'create',
    id: null,
    name: '',
    english_name: '',
    category: 'MOBA',
    platform: 'MOBILE',
    sort_order: gamesStore.adminPagination.total,
    description: '',
    logo: null,
    error: '',
    submitting: false,
  }
}

function openGameEditModal(game) {
  gameModal.value = {
    mode: 'edit',
    id: game.id,
    name: game.name || '',
    english_name: game.english_name || '',
    category: game.category,
    platform: game.platform,
    sort_order: game.sort_order ?? 0,
    error: '',
    submitting: false,
  }
}

function closeGameModal() {
  gameModal.value = null
}

async function submitGameModal() {
  const state = gameModal.value
  if (!state) return
  state.error = ''

  if (!state.name.trim()) {
    state.error = '请填写游戏名称'
    return
  }

  state.submitting = true

  if (state.mode === 'create') {
    const result = await gamesStore.createGame({
      name: state.name.trim(),
      english_name: state.english_name.trim() || null,
      category: state.category,
      platform: state.platform,
      sort_order: Number(state.sort_order) || 0,
      description: state.description.trim() || null,
      service_template: buildDefaultServiceTemplate(state.category),
    })
    state.submitting = false
    if (!result.success) {
      state.error = formatApiError(result.error) || '创建失败'
      return
    }
    if (state.logo) {
      const logoResult = await gamesStore.uploadLogo(result.data.id, state.logo)
      if (!logoResult.success) {
        state.error = `游戏已创建，但 Logo 上传失败：${logoResult.error || '请稍后重试'}`
        state.submitting = false
        return
      }
    }
    message.value = { type: 'success', text: `已创建「${result.data.name}」（默认下架，需手动上架）` }
    closeGameModal()
    return
  }

  const result = await gamesStore.updateGame(state.id, {
    name: state.name.trim(),
    sort_order: Number(state.sort_order) || 0,
  })
  state.submitting = false
  if (!result.success) {
    state.error = formatApiError(result.error) || '保存失败'
    return
  }
  message.value = { type: 'success', text: `已更新「${result.data.name}」` }
  closeGameModal()
}

function openGameDeleteModal(game) {
  gameDeleteModal.value = {
    id: game.id,
    name: game.name,
    error: '',
    submitting: false,
  }
}

function closeGameDeleteModal() {
  gameDeleteModal.value = null
}

async function confirmDeleteGame() {
  const state = gameDeleteModal.value
  if (!state) return
  state.submitting = true
  const result = await gamesStore.deleteGame(state.id)
  state.submitting = false
  if (!result.success) {
    state.error = formatApiError(result.error) || '删除失败'
    return
  }
  message.value = { type: 'success', text: `已删除「${state.name}」` }
  closeGameDeleteModal()
}

async function toggleGameStatus(game) {
  submittingKey.value = `game-${game.id}`
  const result = await gamesStore.updateGame(game.id, { is_active: !game.is_active })
  if (result.success) {
    message.value = { type: 'success', text: game.is_active ? '已下架' : '已上架' }
  } else {
    message.value = { type: 'error', text: formatApiError(result.error) || '操作失败' }
  }
  submittingKey.value = ''
}

// 切到游戏管理 tab 时拉取最新全量列表（含未上架）
watch(activeTab, (tab) => {
  if (tab === 'games') {
    fetchGamesWithFilter()
  }
  if (tab === 'afterSales') {
    fetchAfterSales(1)
  }
})

async function refreshDashboard() {
  await Promise.all([fetchOrders(), fetchOrdersOverview(), fetchGamesWithFilter(), fetchWithdrawals(1)])
}

onMounted(async () => {
  await refreshDashboard()
  // 直接带 ?tab=afterSales 落地时 watch 不立即触发，补拉一次列表
  if (activeTab.value === 'afterSales') {
    fetchAfterSales(1)
  }
})
</script>

<template>
  <div class="page-shell space-y-6">
    <!-- 顶部概览：标题 + 统计 + 刷新（刷新从导航栏移到标题行，不再和 23 个模块抢宽度） -->
    <section class="admin-overview surface-card">
      <div class="min-w-0">
        <p class="eyebrow">运营管理台</p>
        <h1 class="mt-0.5 text-lg font-semibold text-ink-1">{{ activeTabLabel }}</h1>
      </div>
      <div class="admin-overview__stats">
        <article v-for="item in dashboardStats" :key="item.label" class="admin-overview__stat">
          <strong>{{ item.value }}</strong><span>{{ item.label }}</span>
        </article>
      </div>
      <button class="btn-secondary shrink-0 !px-4 !py-2" @click="refreshDashboard">刷新</button>
    </section>

    <div v-if="message.text" :class="messageClass(message.type)">{{ message.text }}</div>

    <div class="admin-console">
      <!-- ── 桌面侧栏（lg+）：分组 + 组内子模块 ── -->
      <aside class="admin-console__nav" aria-label="管理台模块">
        <nav class="admin-console__groups">
          <div v-for="group in visibleTabGroups" :key="group.key" class="admin-console__group">
            <button
              type="button"
              class="admin-console__group-head"
              :aria-expanded="openGroups.has(group.key) ? 'true' : 'false'"
              @click="toggleGroup(group.key)"
            >
              <span class="truncate">{{ group.label }}</span>
              <svg
                class="h-3.5 w-3.5 shrink-0 transition-transform duration-base"
                :class="{ 'rotate-90': openGroups.has(group.key) }"
                viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"
                stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"
              >
                <path d="m9 6 6 6-6 6" />
              </svg>
            </button>
            <div v-show="openGroups.has(group.key)" class="admin-console__items">
              <button
                v-for="tab in group.tabs"
                :key="tab.key"
                type="button"
                :class="activeTab === tab.key ? 'admin-console__item admin-console__item--active' : 'admin-console__item'"
                :aria-current="activeTab === tab.key ? 'page' : undefined"
                @click="selectTab(tab.key)"
              >{{ tab.label }}</button>
            </div>
          </div>
        </nav>
      </aside>

      <!-- ── 移动端（<lg）：折叠选择器 ── -->
      <div class="admin-console__mobile-nav">
        <button
          type="button"
          class="admin-console__mobile-trigger"
          :aria-expanded="mobileNavOpen ? 'true' : 'false'"
          aria-haspopup="true"
          @click="mobileNavOpen = !mobileNavOpen"
        >
          <span class="min-w-0 truncate">{{ activeTabLabel }}</span>
          <svg
            class="h-4 w-4 shrink-0 transition-transform duration-base"
            :class="{ 'rotate-180': mobileNavOpen }"
            viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
            stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"
          >
            <path d="m6 9 6 6 6-6" />
          </svg>
        </button>
        <div v-if="mobileNavOpen" class="admin-console__mobile-panel" role="menu">
          <div v-for="group in visibleTabGroups" :key="`m-${group.key}`">
            <p class="admin-console__mobile-group">{{ group.label }}</p>
            <button
              v-for="tab in group.tabs"
              :key="`m-${tab.key}`"
              type="button"
              :class="activeTab === tab.key ? 'admin-console__mobile-item admin-console__mobile-item--active' : 'admin-console__mobile-item'"
              role="menuitem"
              @click="selectTab(tab.key)"
            >{{ tab.label }}</button>
          </div>
        </div>
      </div>

      <!-- ── 内容区 ── -->
      <div class="admin-console__panel">

    <AdminDashboard v-if="activeTab === 'dashboard'" />
    <AdminOrderAnalytics v-else-if="activeTab === 'order-analytics'" />
    <AdminPublisherRanking v-else-if="activeTab === 'publisherRanking'" />
    <AdminUserList v-else-if="activeTab === 'users'" />
    <AdminSiteSettings v-else-if="activeTab === 'site'" />
    <AdminStorageSettings v-else-if="activeTab === 'storage'" />
    <AdminNotificationSounds v-else-if="activeTab === 'sounds'" />
    <AdminPaymentSettings v-else-if="activeTab === 'payment'" />
    <AdminRechargeRecords v-else-if="activeTab === 'recharges'" />
    <AdminServiceFeeSettings v-else-if="activeTab === 'service-fee'" />
    <AdminWithdrawalRuleSettings v-else-if="activeTab === 'withdrawal-rule'" />
    <AdminWithdrawalCategorySettings v-else-if="activeTab === 'withdrawal-category'" />
    <AdminPayoutBatches v-else-if="activeTab === 'payout-batches'" />
    <AdminDepositSettings v-else-if="activeTab === 'deposit'" />
    <AdminDepositLedger v-else-if="activeTab === 'depositLedger'" />
    <AdminAnnouncements v-else-if="activeTab === 'announcements'" />
    <AdminPublishApplications v-else-if="activeTab === 'publishRequests'" />
    <AdminBoosterTags v-else-if="activeTab === 'boosterTags'" />
    <AdminRiskBoosters v-else-if="activeTab === 'riskBoosters'" />

    <section v-else-if="activeTab === 'orders'" class="surface-card admin-orders-panel">
      <div class="admin-orders-heading">
        <h2 class="text-xl font-semibold text-ink-1">派单列表</h2>
        <button v-if="isAdmin" class="btn-primary shrink-0 !px-5 !py-2" @click="openPublishModal">发布订单</button>
      </div>
      <!-- 搜索/筛选：订单号精确命中优先，其次标题/游戏/需求内容；状态与用户端同口径 -->
      <div class="admin-orders-filters">
        <input
          v-model="orderSearch"
          type="search"
          class="input"
          placeholder="订单号、游戏名或需求内容"
          aria-label="搜索订单"
          @keyup.enter="handleOrderSearch"
        />
        <select v-model="orderStatusFilter" class="input" aria-label="订单状态筛选">
          <option v-for="option in ORDER_STATUS_OPTIONS" :key="option.value" :value="option.value">{{ option.label }}</option>
        </select>
        <button type="button" class="btn-secondary !px-4 !py-2" @click="handleOrderSearch">筛选</button>
        <button type="button" class="btn-ghost !px-4 !py-2" @click="resetOrderFilters">重置</button>
      </div>
      <div class="admin-orders-toolbar">
        <span class="text-sm text-ink-2">共 {{ ordersPagination.total }} 条记录</span>
        <div class="admin-bulk-actions" :class="{ 'is-empty': !selectedOrderIds.length }">
          <span v-if="selectedOrderIds.length" class="text-sm text-ink-2">已选 {{ selectedOrderIds.length }} 条</span>
          <button v-if="selectedOrderIds.length" class="btn-secondary !px-4 !py-2" @click="bulkOrderAction('pause')">批量暂停</button>
          <button v-if="selectedOrderIds.length" class="btn-secondary !px-4 !py-2" @click="bulkOrderAction('close')">批量截止</button>
          <button v-if="selectedOrderIds.length" class="btn-ghost !px-4 !py-2" @click="bulkOrderAction('archive')">批量归档</button>
        </div>
      </div>

      <div v-if="loadingOrders" class="mt-6 grid gap-4 xl:grid-cols-2" aria-busy="true">
        <div v-for="n in 4" :key="`order-skeleton-${n}`" class="skeleton h-44 !rounded-card"></div>
      </div>

      <div v-else-if="!orders.length" class="empty-state mt-6">
        <div class="empty-state__icon" aria-hidden="true">📦</div>
        <h3 class="empty-state__title">{{ orderSearch || orderStatusFilter ? '没有符合条件的订单' : '暂无订单' }}</h3>
        <p class="empty-state__copy">{{ orderSearch || orderStatusFilter ? '换个关键词或状态试试。' : '有新订单进来后，会出现在这里等待处理。' }}</p>
      </div>

      <div v-else class="mt-6 grid gap-4 xl:grid-cols-2">
        <article v-for="order in orders" :key="order.id" class="catalog-card admin-order-card cyber-corner cursor-pointer" :class="order.claim_status === 'CLOSED' || order.is_archived || ['COMPLETED', 'CANCELLED', 'EXPIRED'].includes(order.status) ? 'admin-order-card--ended' : ''" @click="goDispatchDetail(order)">
          <!-- 首行：订单标题 + 状态徽标；次行 #id · 游戏；再一行简介摘要 -->
          <div class="min-w-0">
            <div class="flex flex-wrap items-center gap-2">
              <h3 class="min-w-0 truncate text-lg font-semibold text-ink-1">{{ orderCardTitle(order) }}</h3>
              <span :class="getOrderStatusBadgeClass(getOrderDisplayStatus(order))">{{ dispatchStatusLabel(order) }}</span>
            </div>
            <p class="mt-1 truncate text-xs text-ink-3">
              #{{ order.id }} · {{ order.game_name }}
            </p>
            <!-- 发布人 + 来源标签 + 托管金额：一眼看出是管理员派的单还是哪个用户派的单 -->
            <p v-if="orderPublisher(order) || orderEscrowLabel(order)" class="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-ink-3">
              <span v-if="isUserPublished(order)" class="tag !px-2 !py-0.5 !bg-primary-soft !text-primary">用户派单</span>
              <span v-else class="tag !px-2 !py-0.5">管理员派单</span>
              <span v-if="orderPublisher(order)">发布人：{{ orderPublisher(order) }}</span>
              <span v-if="orderEscrowLabel(order)" class="tag tabular-nums !px-2 !py-0.5">{{ orderEscrowLabel(order) }}</span>
            </p>
            <p v-if="buildOrderSummary(order)" class="mt-1.5 truncate text-sm text-ink-2">{{ buildOrderSummary(order) }}</p>
          </div>

          <!-- 数据行：红色价格 + 当前情况 X/Y 胶囊 + 审核计数 -->
          <div class="mt-3 flex flex-wrap items-center justify-between gap-2">
            <p class="text-lg font-semibold tabular-nums text-price">{{ orderPriceLabel(order) }}</p>
            <div class="flex flex-wrap items-center gap-2">
              <span class="tag tabular-nums">{{ orderClaimLabel(order) }}</span>
              <span v-if="Number(order.pending_review_count) > 0" class="tag tabular-nums !bg-warning-soft !text-warning">待审核 {{ order.pending_review_count }}</span>
              <span v-if="Number(order.settled_count) > 0" class="tag tabular-nums !bg-success-soft !text-success">已通过 {{ order.settled_count }}</span>
            </div>
          </div>

          <!-- 图片缩略条：点击 Lightbox 查看大图 -->
          <div v-if="normalizeOrderAttachments(order.attachments).length" class="admin-order-thumbs mt-3 flex gap-2">
            <button
              v-for="(image, index) in normalizeOrderAttachments(order.attachments)"
              :key="image.url"
              type="button"
              class="admin-order-thumb"
              :aria-label="`查看订单图片 ${index + 1}`"
              @click.stop="openOrderLightbox(order, index)"
            >
              <img :src="image.url" :alt="image.name || '订单图片'" loading="lazy" />
            </button>
          </div>

          <div class="mt-5 flex flex-wrap items-center justify-between gap-3 admin-order-footer">
            <label class="inline-flex min-h-[44px] items-center gap-2 text-sm text-ink-2" @click.stop><input v-model="selectedOrderIds" type="checkbox" :value="order.id" /> 批量选择</label>
            <p class="text-xs text-ink-3">{{ formatDateTime(order.created_at) }}</p>
            <button type="button" class="btn-secondary min-h-[44px] !px-4 !py-2" @click.stop="goDispatchDetail(order)">进入处理 →</button>
          </div>
        </article>
      </div>

      <!-- 分页：此前只拉前 50 条且无翻页，第 51 条起的订单后台看不到 -->
      <div v-if="ordersPagination.pages > 1" class="mt-5 flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <p class="text-sm text-ink-2">
          第 {{ ordersPagination.page }} / {{ ordersPagination.pages }} 页 · 共 {{ ordersPagination.total }} 条
        </p>
        <div class="flex items-center gap-2">
          <button class="btn-secondary !px-4 !py-2" :disabled="ordersPagination.page <= 1 || loadingOrders" @click="fetchOrders(ordersPagination.page - 1)">上一页</button>
          <button class="btn-secondary !px-4 !py-2" :disabled="ordersPagination.page >= ordersPagination.pages || loadingOrders" @click="fetchOrders(ordersPagination.page + 1)">下一页</button>
        </div>
      </div>
    </section>

    <section v-else-if="activeTab === 'withdrawals'" class="surface-card p-6 sm:p-8">
      <div class="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
        <h2 class="text-2xl font-semibold text-ink-1">提现处理</h2>
        <div class="flex gap-3">
          <select v-model="withdrawalStatus" class="input min-w-[160px]" @change="fetchWithdrawals(1)">
            <option v-for="option in WITHDRAWAL_STATUS_OPTIONS" :key="option.value" :value="option.value">{{ option.label }}</option>
          </select>
        </div>
      </div>

      <!-- 提现分类胶囊：银行卡渠道已下线，分类保留用于审核 / 标记历史提现单，不参与批量打款 -->
      <div class="mt-4 flex flex-wrap items-center gap-2">
        <button
          v-for="channel in withdrawalChannelPills"
          :key="channel.value"
          type="button"
          :class="withdrawalChannel === channel.value ? 'tab-pill-active' : 'tab-pill'"
          @click="changeWithdrawalChannel(channel.value)"
        >
          {{ channel.label }}
        </button>

        <!-- 本页全选：一键勾选/反选当前页所有可勾选的提现（翻页会换一组，不影响其它页的勾选） -->
        <label
          v-if="walletStore.adminWithdrawals.length"
          class="ml-auto inline-flex min-h-[44px] cursor-pointer items-center gap-2 text-sm text-ink-2"
          title="勾选本页所有待审核/待打款的提现"
          @click.stop
        >
          <input
            type="checkbox"
            class="cursor-pointer"
            :checked="allPageSelected"
            :disabled="!pageSelectableWithdrawals.length"
            @click.stop
            @change="togglePageSelection"
          />
          全选本页
        </label>
      </div>

      <div v-if="withdrawalChannel === 'BANK'" class="message-info mt-3">
        银行卡渠道已下线，仅处理历史提现单。
      </div>

      <!-- 勾选提现单 → 打包成打款批次；没有勾选但当前筛选命中可勾选单时，仍展示全选入口 -->
      <div v-if="selectedWithdrawalIds.length || (selectablePreview && selectablePreview.count)" class="mt-4 flex flex-wrap items-center gap-3">
        <span v-if="selectedWithdrawalIds.length" class="text-sm text-ink-2">已选 {{ selectedWithdrawalIds.length }} 笔 · 合计 {{ formatPrice(selectedWithdrawalTotal) }}</span>
        <span v-if="withdrawalChannel === 'BANK' && selectedWithdrawalIds.length" class="message-info !py-1.5">银行卡不参与批量打款</span>
        <!-- 全选当前筛选：一次勾选当前筛选命中的全部提现，不必逐页点 -->
        <button
          v-if="selectablePreview && selectablePreview.count && !selectablePreview.exceeded"
          type="button"
          class="btn-secondary min-h-[44px] !px-4 !py-2"
          :title="`勾选当前筛选下的 ${selectablePreview.count} 笔提现`"
          @click="selectAllMatchingFilter"
        >
          全选当前筛选
          <span class="text-xs text-ink-3">（{{ selectablePreview.count }} 笔 · {{ formatPrice(selectablePreview.total_amount) }}）</span>
        </button>
        <button
          v-else-if="selectablePreview && selectablePreview.exceeded"
          type="button"
          class="btn-secondary min-h-[44px] !px-4 !py-2"
          disabled
          title="当前筛选命中的提现超过单个批次上限，请先缩小筛选范围再分批创建"
        >
          超过 3000 笔，请先缩小筛选范围分批创建
        </button>
        <button
          v-if="selectedWithdrawalIds.length"
          type="button"
          class="btn-primary min-h-[44px] !px-4 !py-2"
          :disabled="withdrawalChannel === 'BANK'"
          :title="withdrawalChannel === 'BANK' ? '银行卡不参与批量打款' : ''"
          @click="openPayoutBatchModal"
        >
          创建打款批次
        </button>
        <button v-if="selectedWithdrawalIds.length" type="button" class="btn-ghost !px-4 !py-2" @click="clearWithdrawalSelection">取消选择</button>
      </div>

      <div v-if="loadingWithdrawals" class="mt-6 space-y-3" aria-busy="true">
        <div v-for="n in 4" :key="`wd-skeleton-${n}`" class="skeleton h-36 !rounded-card"></div>
      </div>

      <div v-else-if="!walletStore.adminWithdrawals.length" class="empty-state mt-6">
        <div class="empty-state__icon" aria-hidden="true">💰</div>
        <h3 class="empty-state__title">暂无提现申请</h3>
        <p class="empty-state__copy">用户提交提现后，会按状态出现在这里。</p>
      </div>

      <div v-else class="mt-6 space-y-3">
        <article
          v-for="item in walletStore.adminWithdrawals"
          :key="item.id"
          class="catalog-card cyber-corner cursor-pointer transition-colors duration-base hover:border-primary"
          @click="openWithdrawalDetail(item)"
        >
          <div class="flex flex-wrap items-start justify-between gap-4">
            <div class="min-w-0 max-w-full space-y-2">
              <div class="flex flex-wrap items-center gap-2">
                <h3 class="text-xl font-semibold text-ink-1">#{{ item.id }} {{ withdrawalApplicant(item) }}</h3>
                <span :class="['tag', getWithdrawalStatusTagClass(item.status)]">{{ getWithdrawalStatusLabel(item.status) }}</span>
              </div>
              <p class="text-sm text-ink-2">
                {{ getChannelLabel(item.channel) }} · {{ item.account_name || '-' }} · {{ item.account_no || '-' }}
              </p>
              <p class="text-xs text-ink-3">申请于 {{ formatDateTime(item.created_at) }}</p>
              <p v-if="item.paid_at" class="text-xs text-ink-3">打款于 {{ formatDateTime(item.paid_at) }}</p>
            </div>

            <div class="flex shrink-0 flex-col items-end gap-3">
              <p class="text-2xl font-semibold tabular-nums text-price">{{ formatPrice(item.amount) }}</p>
              <p v-if="Number(item.fee_amount) > 0" class="text-xs tabular-nums text-ink-2">
                手续费 {{ formatPrice(item.fee_amount) }}（{{ Number(item.fee_rate) }}%）· 实际打款 {{ formatPrice(item.net_amount) }}
              </p>
              <!-- 收款二维码缩略图（点击在弹窗内放大） -->
              <img
                v-if="item.qrcode_url"
                :src="item.qrcode_url"
                alt="收款二维码"
                class="h-14 w-14 rounded-tile border border-line-1 object-cover"
                loading="lazy"
              />
              <span v-else class="text-xs text-ink-3">未上传二维码</span>
            </div>
          </div>

          <div
            v-if="item.status === 'REJECTED' && item.reject_reason"
            class="message-error mt-4"
          >
            驳回原因：{{ item.reject_reason }}
          </div>

          <div
            v-if="item.payment_reference"
            class="message-info mt-4"
          >
            打款流水号：{{ item.payment_reference }}
          </div>

          <div class="mt-4 flex flex-wrap items-center justify-between gap-3">
            <!-- 勾选加入打款批次：点击不能顺带打开详情弹窗（@click.stop 拦住冒泡） -->
            <label
              v-if="canSelectWithdrawal(item)"
              class="inline-flex min-h-[44px] cursor-pointer items-center gap-2 text-sm text-ink-2"
              title="仅待审核/待打款的提现可加入批次"
              @click.stop
            >
              <input
                type="checkbox"
                class="cursor-pointer"
                :checked="isWithdrawalSelected(item.id)"
                title="仅待审核/待打款的提现可加入批次"
                @click.stop
                @change="toggleWithdrawalSelection(item)"
              />
              加入批次
            </label>
            <span v-else class="text-xs text-ink-3" title="仅待审核/待打款的提现可加入批次">不可加入批次</span>
            <p class="text-xs text-ink-3">点击卡片查看详情并处理 →</p>
          </div>
        </article>
      </div>

      <div v-if="walletStore.adminWithdrawalsPagination.pages > 1" class="mt-6 flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <p class="text-sm text-ink-2">
          {{ walletStore.adminWithdrawalsPagination.page }} / {{ walletStore.adminWithdrawalsPagination.pages }}
        </p>
        <div class="flex items-center gap-2">
          <button
            class="btn-secondary !px-4 !py-2"
            :disabled="walletStore.adminWithdrawalsPagination.page <= 1"
            @click="fetchWithdrawals(walletStore.adminWithdrawalsPagination.page - 1)"
          >
            上一页
          </button>
          <button
            class="btn-secondary !px-4 !py-2"
            :disabled="walletStore.adminWithdrawalsPagination.page >= walletStore.adminWithdrawalsPagination.pages"
            @click="fetchWithdrawals(walletStore.adminWithdrawalsPagination.page + 1)"
          >
            下一页
          </button>
        </div>
      </div>
    </section>

    <section v-else-if="activeTab === 'afterSales'" class="surface-card p-6 sm:p-8">
      <div class="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
        <h2 class="text-2xl font-semibold text-ink-1">售后管理</h2>
        <div class="flex flex-wrap gap-3">
          <input
            v-model="afterSaleOrderId"
            type="search"
            class="input min-w-[160px]"
            placeholder="订单号"
            aria-label="按订单号筛选售后"
            @keyup.enter="fetchAfterSales(1)"
          />
          <input
            v-model="afterSaleSearch"
            type="search"
            class="input min-w-[160px]"
            placeholder="订单号 / 标题 / 游戏"
            aria-label="搜索售后订单"
            @keyup.enter="fetchAfterSales(1)"
          />
          <select v-model="afterSaleStatus" class="input min-w-[140px]" aria-label="售后状态筛选" @change="fetchAfterSales(1)">
            <option v-for="option in AFTER_SALE_STATUS_OPTIONS" :key="option.value" :value="option.value">{{ option.label }}</option>
          </select>
          <button class="btn-secondary !px-4 !py-2" @click="fetchAfterSales(1)">筛选</button>
        </div>
      </div>

      <div v-if="afterSalesStore.adminAfterSalesLoading" class="mt-6 space-y-3" aria-busy="true">
        <div v-for="n in 4" :key="`as-skeleton-${n}`" class="skeleton h-36 !rounded-card"></div>
      </div>

      <div v-else-if="!afterSalesStore.adminAfterSales.length" class="empty-state mt-6">
        <div class="empty-state__icon" aria-hidden="true">🧾</div>
        <h3 class="empty-state__title">暂无售后申请</h3>
        <p class="empty-state__copy">用户提交售后后，会按状态出现在这里。</p>
      </div>

      <div v-else class="mt-6 space-y-3">
        <article
          v-for="item in afterSalesStore.adminAfterSales"
          :key="item.id"
          class="catalog-card cyber-corner"
        >
          <div class="flex flex-wrap items-start justify-between gap-4">
            <div class="min-w-0 max-w-full space-y-2">
              <div class="flex flex-wrap items-center gap-2">
                <h3 class="text-xl font-semibold text-ink-1">#{{ afterSaleOrderLabel(item).id }} {{ afterSaleOrderLabel(item).title }}</h3>
                <span :class="['tag', getAfterSaleStatusTagClass(item.status)]">{{ getAfterSaleStatusLabel(item.status) }}</span>
              </div>
              <p class="text-sm text-ink-2">
                老板 {{ afterSaleBossName(item) }} · 打手 {{ afterSaleBoosterName(item) }}
              </p>
              <p class="text-xs text-ink-3">申请于 {{ formatDateTime(item.created_at) }}</p>
            </div>

            <div class="flex shrink-0 flex-col items-end gap-3">
              <p class="text-2xl font-semibold tabular-nums text-price">{{ formatPrice(item.amount) }}</p>
              <!-- 凭证缩略图：点击在站内灯箱看大图 -->
              <div v-if="afterSaleImageList(item).length" class="flex flex-wrap justify-end gap-2">
                <button
                  v-for="(image, index) in afterSaleImageList(item)"
                  :key="image.url || index"
                  type="button"
                  class="admin-order-thumb"
                  :aria-label="`查看售后凭证 ${index + 1}`"
                  @click.stop="openAfterSaleLightbox(item, index)"
                >
                  <img :src="image.url" :alt="image.name || `售后凭证 ${index + 1}`" loading="lazy" />
                </button>
              </div>
              <span v-else class="text-xs text-ink-3">未上传凭证</span>
            </div>
          </div>

          <!-- 原因：截断展示，点击弹窗看全文 -->
          <button type="button" class="mt-4 block w-full text-left" @click="afterSaleReasonDetail = item">
            <p class="truncate text-sm text-ink-2">{{ item.reason || '—' }}</p>
            <p class="helper-text">点击查看售后原因全文</p>
          </button>

          <div v-if="item.status === 'REJECTED' && item.decision_reason" class="message-error mt-4">
            驳回原因：{{ item.decision_reason }}
          </div>

          <div class="mt-4 flex flex-wrap items-center justify-end gap-3">
            <template v-if="item.status === 'PENDING'">
              <button
                type="button"
                class="btn-success min-h-[44px] !px-4 !py-2"
                :disabled="afterSalesStore.submitting"
                @click="openAfterSaleApproveModal(item)"
              >
                售后成功
              </button>
              <button
                type="button"
                class="btn-danger min-h-[44px] !px-4 !py-2"
                :disabled="afterSalesStore.submitting"
                @click="openAfterSaleRejectModal(item)"
              >
                驳回
              </button>
              <button
                type="button"
                class="btn-secondary min-h-[44px] !px-4 !py-2"
                :disabled="afterSalesStore.submitting"
                @click="openAfterSaleCloseModal(item)"
              >
                取消售后
              </button>
            </template>
            <span v-else class="text-xs text-ink-3">已处理</span>
          </div>
        </article>
      </div>

      <div v-if="afterSalesStore.adminAfterSalesPagination.pages > 1" class="mt-6 flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <p class="text-sm text-ink-2">
          {{ afterSalesStore.adminAfterSalesPagination.page }} / {{ afterSalesStore.adminAfterSalesPagination.pages }} · 共 {{ afterSalesStore.adminAfterSalesPagination.total }} 条
        </p>
        <div class="flex items-center gap-2">
          <button
            class="btn-secondary !px-4 !py-2"
            :disabled="afterSalesStore.adminAfterSalesPagination.page <= 1 || afterSalesStore.adminAfterSalesLoading"
            @click="fetchAfterSales(afterSalesStore.adminAfterSalesPagination.page - 1)"
          >
            上一页
          </button>
          <button
            class="btn-secondary !px-4 !py-2"
            :disabled="afterSalesStore.adminAfterSalesPagination.page >= afterSalesStore.adminAfterSalesPagination.pages || afterSalesStore.adminAfterSalesLoading"
            @click="fetchAfterSales(afterSalesStore.adminAfterSalesPagination.page + 1)"
          >
            下一页
          </button>
        </div>
      </div>
    </section>

    <section v-else-if="activeTab === 'wallet-adjust'" class="surface-card p-6 sm:p-8">
      <h2 class="text-2xl font-semibold text-ink-1">钱包调账</h2>
      <p class="mt-2 text-sm text-ink-2">为指定用户直接调整钱包余额：金额为正表示充值，为负表示扣减。</p>

      <div v-if="adjustMessage.text" class="mt-4" :class="messageClass(adjustMessage.type)">{{ adjustMessage.text }}</div>

      <form class="mt-6 grid gap-5 lg:grid-cols-3" @submit.prevent="submitAdjust">
        <div>
          <label class="label" for="adjust-user-id">用户 ID</label>
          <input id="adjust-user-id" v-model="adjustForm.user_id" type="number" min="1" class="input" placeholder="例如 3" />
        </div>
        <div>
          <label class="label" for="adjust-amount">金额（正充值 / 负扣减）</label>
          <input id="adjust-amount" v-model="adjustForm.amount" type="number" step="0.01" class="input" placeholder="例如 100 或 -50" />
        </div>
        <div>
          <label class="label" for="adjust-reason">原因</label>
          <input id="adjust-reason" v-model="adjustForm.reason" type="text" class="input" placeholder="请填写调账原因" />
        </div>
        <div class="lg:col-span-3">
          <button class="btn-primary w-full py-3 sm:w-auto sm:!px-10" :disabled="submittingKey === 'wallet-adjust'">
            {{ submittingKey === 'wallet-adjust' ? '提交中...' : '提交调账' }}
          </button>
        </div>
      </form>
    </section>

    <section v-else-if="activeTab === 'games'" class="surface-card p-6 sm:p-8">
      <div class="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
        <div>
          <h2 class="text-2xl font-semibold text-ink-1">游戏管理</h2>
          <p class="mt-2 text-sm text-ink-2">
            全量 {{ gamesStore.adminPagination.total }} 款游戏（含未上架）· 对外游戏专区只展示已上架游戏。
          </p>
        </div>
        <div class="flex flex-wrap items-center gap-3">
          <select v-model="gameStatusFilter" class="input min-w-[140px]" @change="fetchGamesWithFilter">
            <option v-for="option in gameStatusOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
          </select>
          <button v-if="selectedGameIds.length" class="btn-secondary min-h-[44px] !px-4 !py-2" @click="bulkGameAction('activate')">批量上架</button>
          <button v-if="selectedGameIds.length" class="btn-secondary min-h-[44px] !px-4 !py-2" @click="bulkGameAction('deactivate')">批量下架</button>
          <button v-if="selectedGameIds.length" class="btn-danger min-h-[44px] !px-4 !py-2" @click="bulkGameAction('delete')">批量删除</button>
          <button class="btn-primary min-h-[44px] shrink-0 !px-5 !py-2" @click="openGameCreateModal">新建游戏</button>
        </div>
      </div>

      <div v-if="loadingGames" class="mt-6 grid gap-4 xl:grid-cols-2" aria-busy="true">
        <div v-for="n in 6" :key="`game-skeleton-${n}`" class="skeleton h-28 !rounded-card"></div>
      </div>

      <div v-else-if="!gamesStore.adminGames.length" class="empty-state mt-6">
        <div class="empty-state__icon" aria-hidden="true">🎮</div>
        <h3 class="empty-state__title">{{ gameStatusFilter ? '该状态下暂无游戏' : '暂无游戏' }}</h3>
        <p class="empty-state__copy">
          {{ gameStatusFilter ? '换个状态筛选试试；也可以新建游戏（默认下架，需手动上架）。' : '点击右上角「新建游戏」创建第一款游戏；新游戏默认下架，需手动上架后才对外展示。' }}
        </p>
      </div>

      <div v-else class="mt-6 grid gap-4 xl:grid-cols-2">
        <article v-for="game in gamesStore.adminGames" :key="game.id" class="catalog-card cyber-corner">
          <div class="mb-3 flex items-center gap-3"><input v-model="selectedGameIds" type="checkbox" :value="game.id" aria-label="选择游戏" /><img v-if="game.logo_url" :src="game.logo_url" class="h-10 w-10 rounded-tile object-cover" alt="" /><span v-else class="flex h-10 w-10 items-center justify-center rounded-tile bg-surface-3 text-ink-2">{{ game.name.slice(0, 1) }}</span></div>
          <div class="flex items-start justify-between gap-4">
            <div class="min-w-0">
              <div class="flex flex-wrap items-center gap-2">
                <h3 class="text-xl font-semibold text-ink-1">{{ game.name }}</h3>
                <span :class="game.is_active ? 'badge-approved' : 'badge-cancelled'">{{ game.is_active ? '已上架' : '未上架' }}</span>
              </div>
              <p class="mt-2 truncate text-sm text-ink-2">
                {{ getGameCategoryMeta(game.category).label }} · {{ getGamePlatformLabel(game.platform) }}<template v-if="game.english_name"> · {{ game.english_name }}</template>
              </p>
              <p v-if="game.description" class="mt-1.5 truncate text-[13px] text-ink-3">{{ game.description }}</p>
            </div>
            <p class="shrink-0 text-sm tabular-nums text-ink-3">排序 {{ game.sort_order }}</p>
          </div>

          <div class="mt-5 flex items-center justify-end gap-2">
            <label class="btn-ghost min-h-[44px] !px-4 !py-2"><input type="file" accept="image/*" class="sr-only" @change="handleLogoChange(game.id, $event)" />{{ submittingKey === `logo-${game.id}` ? '上传中...' : '上传 Logo' }}</label>
            <button
              class="btn-secondary min-h-[44px] !px-4 !py-2"
              :disabled="submittingKey === `game-${game.id}`"
              @click="toggleGameStatus(game)"
            >
              {{ submittingKey === `game-${game.id}` ? '处理中...' : (game.is_active ? '下架' : '上架') }}
            </button>
            <button class="btn-ghost !px-4 !py-2" @click="openGameEditModal(game)">编辑</button>
            <button class="btn-danger !px-4 !py-2" @click="openGameDeleteModal(game)">删除</button>
          </div>
        </article>
      </div>

      <div v-if="gamesStore.adminPagination.pages > 1" class="mt-6 flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <p class="text-sm tabular-nums text-ink-2">
          {{ gamesStore.adminPagination.page }} / {{ gamesStore.adminPagination.pages }} · 共 {{ gamesStore.adminPagination.total }} 款
        </p>
        <div class="flex items-center gap-2">
          <button
            class="btn-secondary !px-4 !py-2"
            :disabled="gamesStore.adminPagination.page <= 1"
            @click="handleGamePageChange(gamesStore.adminPagination.page - 1)"
          >
            上一页
          </button>
          <button
            class="btn-secondary !px-4 !py-2"
            :disabled="gamesStore.adminPagination.page >= gamesStore.adminPagination.pages"
            @click="handleGamePageChange(gamesStore.adminPagination.page + 1)"
          >
            下一页
          </button>
        </div>
      </div>
    </section>
      </div><!-- /.admin-console__panel -->
    </div><!-- /.admin-console -->

    <div v-if="modal" class="modal-scrim modal-scrim--sheet">
      <div class="absolute inset-0" aria-hidden="true" @click="closeModal"></div>

      <div class="modal-card modal-sheet" role="dialog" aria-modal="true">
        <div class="relative z-10">
          <h3 class="text-2xl font-semibold text-ink-1">{{ modalTitle() }}</h3>
          <p class="mt-2 text-sm text-ink-2">
            {{
              modal.type === 'assign'
                ? `订单 #${modal.orderId} ${modal.gameName || ''}`
                : modal.type === 'after-sale-approve' || modal.type === 'after-sale-reject' || modal.type === 'after-sale-close'
                  ? `售后 #${modal.afterSaleId} · ${formatPrice(modal.amount)}`
                  : `提现 #${modal.withdrawalId} · ${formatPrice(modal.amount)}`
            }}
          </p>

          <div v-if="modal.error" class="message-error mt-4">{{ modal.error }}</div>

          <form class="mt-5 space-y-4" @submit.prevent="submitModal">
            <div v-if="modal.type === 'assign'">
              <label class="label" for="assign-booster-id">打手用户 ID</label>
              <input id="assign-booster-id" v-model="modal.booster_id" type="number" min="1" class="input" placeholder="例如 5" />
            </div>

            <div v-if="modal.type === 'assign'">
              <label class="label" for="assign-reason">派单原因（可选）</label>
              <input id="assign-reason" v-model="modal.reason" type="text" class="input" placeholder="选填" />
            </div>

            <div v-if="modal.type === 'reject'">
              <label class="label" for="reject-reason">驳回原因</label>
              <textarea id="reject-reason" v-model="modal.reason" rows="3" class="input resize-none" placeholder="请填写驳回原因"></textarea>
            </div>

            <div v-if="modal.type === 'after-sale-approve'" class="message-warning">
              通过后老板将收到 {{ formatPrice(modal.amount) }}；平台已收取的订单服务费由平台承担，打手只按实际到账金额扣划。
            </div>

            <!-- 裁定额：默认=申请金额（不改即全额扣划），不得超过申请金额 -->
            <div v-if="modal.type === 'after-sale-approve'">
              <label class="label" for="after-sale-approve-amount">裁定额（默认按申请金额）</label>
              <input
                id="after-sale-approve-amount"
                v-model="modal.amount"
                type="number"
                min="0.01"
                :max="modal.appliedAmount"
                step="0.01"
                class="input"
                :placeholder="`默认按申请金额 ${formatPrice(modal.appliedAmount)} 扣划`"
              />
              <p class="helper-text">留空提交按申请金额全额扣划；裁定额需大于 0 且不超过申请金额。</p>
            </div>

            <div v-if="modal.type === 'after-sale-close'" class="message-warning">
              取消仅关闭案件，不涉及扣款；取消后该单可重新发起售后。
            </div>

            <div v-if="modal.type === 'after-sale-approve' || modal.type === 'after-sale-reject' || modal.type === 'after-sale-close'">
              <label class="label" for="after-sale-review-reason">
                {{
                  modal.type === 'after-sale-approve'
                    ? '处理备注（选填）'
                    : modal.type === 'after-sale-close' ? '取消原因（必填）' : '驳回原因（必填）'
                }}
              </label>
              <textarea
                id="after-sale-review-reason"
                v-model="modal.reason"
                rows="3"
                class="input resize-none"
                placeholder="请填写处理说明"
              ></textarea>
            </div>

            <div v-if="modal.type === 'mark-paid'">
              <label class="label" for="mark-paid-reference">打款流水号</label>
              <input id="mark-paid-reference" v-model="modal.payment_reference" type="text" class="input" placeholder="支付宝 / 微信 / 银行转账单号" />
            </div>

            <div class="flex justify-end gap-3 pt-2">
              <button type="button" class="btn-ghost !px-4 !py-2" @click="closeModal">取消</button>
              <button type="submit" class="btn-primary !px-5 !py-2" :disabled="modal.submitting">
                {{ modal.submitting ? '提交中...' : '确认' }}
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>

    <!-- 提现详情弹窗：申请全量信息 + 收款二维码 + 处理按钮 -->
    <div v-if="withdrawalDetail" class="modal-scrim modal-scrim--sheet">
      <div class="absolute inset-0" aria-hidden="true" @click="closeWithdrawalDetail"></div>

      <div class="modal-card modal-sheet" role="dialog" aria-modal="true" aria-label="提现详情">
        <div class="relative z-10">
          <div class="flex items-start justify-between gap-3">
            <div class="min-w-0">
              <h3 class="text-2xl font-semibold text-ink-1">提现详情</h3>
              <p class="mt-2 text-sm text-ink-2">
                #{{ withdrawalDetail.id }} · {{ withdrawalApplicant(withdrawalDetail) }} ·
                <span class="font-semibold tabular-nums text-price">{{ formatPrice(withdrawalDetail.amount) }}</span>
                <span v-if="Number(withdrawalDetail.fee_amount) > 0" class="ml-1 text-xs tabular-nums text-ink-3">
                  （手续费 {{ formatPrice(withdrawalDetail.fee_amount) }} · 实际打款 {{ formatPrice(withdrawalDetail.net_amount) }}）
                </span>
              </p>
            </div>
            <button type="button" class="btn-ghost shrink-0 !px-4 !py-2" @click="closeWithdrawalDetail">关闭</button>
          </div>

          <div class="mt-5 grid gap-3 sm:grid-cols-2">
            <div class="info-tile">
              <p class="info-tile__label">状态</p>
              <p class="info-tile__value"><span :class="['tag', getWithdrawalStatusTagClass(withdrawalDetail.status)]">{{ getWithdrawalStatusLabel(withdrawalDetail.status) }}</span></p>
            </div>
            <div class="info-tile">
              <p class="info-tile__label">收款渠道</p>
              <p class="info-tile__value">{{ getChannelLabel(withdrawalDetail.channel) }}</p>
            </div>
            <div class="info-tile">
              <p class="info-tile__label">收款人姓名</p>
              <p class="info-tile__value break-words">{{ withdrawalDetail.account_name || '-' }}</p>
            </div>
            <div class="info-tile">
              <p class="info-tile__label">收款账号</p>
              <p class="info-tile__value break-words">{{ withdrawalDetail.account_no || '-' }}</p>
            </div>
            <div class="info-tile">
              <p class="info-tile__label">申请时间</p>
              <p class="info-tile__value">{{ formatDateTime(withdrawalDetail.created_at) }}</p>
            </div>
            <div v-if="withdrawalDetail.paid_at" class="info-tile">
              <p class="info-tile__label">打款时间</p>
              <p class="info-tile__value">{{ formatDateTime(withdrawalDetail.paid_at) }}</p>
            </div>
          </div>

          <div v-if="withdrawalDetail.status === 'REJECTED' && withdrawalDetail.reject_reason" class="message-error mt-4">
            驳回原因：{{ withdrawalDetail.reject_reason }}
          </div>
          <div v-if="withdrawalDetail.payment_reference" class="message-info mt-4">
            打款流水号：{{ withdrawalDetail.payment_reference }}
          </div>

          <!-- 收款二维码：点击用灯箱放大 -->
          <div class="mt-5">
            <p class="info-tile__label">收款二维码</p>
            <button
              v-if="withdrawalDetail.qrcode_url"
              type="button"
              class="mt-2 block overflow-hidden rounded-tile border border-line-1 bg-surface-2 transition-opacity duration-base hover:opacity-90"
              aria-label="放大查看收款二维码"
              @click="openWithdrawalQrcode(withdrawalDetail)"
            >
              <img :src="withdrawalDetail.qrcode_url" alt="收款二维码" class="h-40 w-40 object-cover" loading="lazy" />
            </button>
            <p v-else class="mt-2 text-sm text-ink-3">未上传二维码</p>
          </div>

          <div class="mt-6 flex flex-wrap justify-end gap-3">
            <button
              v-if="withdrawalDetail.status === 'PENDING'"
              type="button"
              class="btn-primary !px-5 !py-2"
              :disabled="submittingKey === `withdrawal-${withdrawalDetail.id}`"
              @click="approveWithdrawal(withdrawalDetail)"
            >
              {{ submittingKey === `withdrawal-${withdrawalDetail.id}` ? '提交中...' : '通过' }}
            </button>
            <button
              v-if="withdrawalDetail.status === 'PENDING'"
              type="button"
              class="btn-secondary !px-5 !py-2"
              @click="openRejectModal(withdrawalDetail)"
            >
              驳回
            </button>
            <button
              v-if="withdrawalDetail.status === 'APPROVED'"
              type="button"
              class="btn-primary !px-5 !py-2"
              @click="openMarkPaidModal(withdrawalDetail)"
            >
              标记已打款
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- 售后原因全文弹窗：卡片只显示截断文案，这里看完整原因 -->
    <div v-if="afterSaleReasonDetail" class="modal-scrim modal-scrim--sheet">
      <div class="absolute inset-0" aria-hidden="true" @click="afterSaleReasonDetail = null"></div>

      <div class="modal-card modal-sheet" role="dialog" aria-modal="true" aria-label="售后原因全文">
        <div class="relative z-10">
          <div class="flex items-start justify-between gap-3">
            <div class="min-w-0">
              <h3 class="text-2xl font-semibold text-ink-1">售后原因</h3>
              <p class="mt-2 text-sm text-ink-2">
                售后 #{{ afterSaleReasonDetail.id }} · 订单 #{{ afterSaleOrderLabel(afterSaleReasonDetail).id }} ·
                <span class="font-semibold tabular-nums text-price">{{ formatPrice(afterSaleReasonDetail.amount) }}</span>
              </p>
            </div>
            <button type="button" class="btn-ghost shrink-0 !px-4 !py-2" @click="afterSaleReasonDetail = null">关闭</button>
          </div>
          <p class="mt-5 whitespace-pre-line text-sm leading-6 text-ink-2">{{ afterSaleReasonDetail.reason || '—' }}</p>
          <div v-if="afterSaleImageList(afterSaleReasonDetail).length" class="mt-5">
            <p class="info-tile__label">售后凭证</p>
            <div class="mt-2 flex flex-wrap gap-2">
              <button
                v-for="(image, index) in afterSaleImageList(afterSaleReasonDetail)"
                :key="image.url || index"
                type="button"
                class="admin-order-thumb"
                :aria-label="`查看售后凭证 ${index + 1}`"
                @click="openAfterSaleLightbox(afterSaleReasonDetail, index)"
              >
                <img :src="image.url" :alt="image.name || `售后凭证 ${index + 1}`" loading="lazy" />
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- 创建打款批次弹窗（独立弹窗：payload 是 ids+category+remark，不复用通用 modal） -->
    <div v-if="showPayoutBatchModal" class="modal-scrim modal-scrim--sheet">
      <div class="absolute inset-0" aria-hidden="true" @click="closePayoutBatchModal"></div>

      <div class="modal-card modal-sheet" role="dialog" aria-modal="true" aria-label="创建打款批次">
        <div class="relative z-10">
          <h3 class="text-2xl font-semibold text-ink-1">创建打款批次</h3>
          <p class="mt-2 text-sm text-ink-2">
            已选 {{ selectedWithdrawalIds.length }} 笔 · 合计
            <span class="font-semibold tabular-nums text-price">{{ formatPrice(selectedWithdrawalTotal) }}</span>
          </p>

          <div v-if="payoutBatchError" class="message-error mt-4">{{ payoutBatchError }}</div>

          <form class="mt-5 space-y-4" @submit.prevent="submitPayoutBatch">
            <div>
              <p class="label">打款分类</p>
              <div class="flex flex-wrap items-center gap-2">
                <button
                  v-for="option in payoutCategoryOptions"
                  :key="option.value"
                  type="button"
                  class="filter-pill"
                  :class="{ 'filter-pill-active': payoutBatchForm.category === option.value }"
                  @click="payoutBatchForm.category = option.value"
                >
                  {{ option.label }}
                </button>
              </div>
            </div>

            <div>
              <label class="label" for="payout-batch-remark">批次备注</label>
              <input
                id="payout-batch-remark"
                v-model="payoutBatchForm.remark"
                type="text"
                class="input"
                maxlength="120"
                placeholder="例如「9月28号提现打款」"
              />
            </div>

            <p class="text-xs text-ink-3">创建后到「打款批次」页导出付款文件、导入回执。</p>

            <div class="flex justify-end gap-3 pt-2">
              <button type="button" class="btn-ghost !px-4 !py-2" @click="closePayoutBatchModal">取消</button>
              <button type="submit" class="btn-primary !px-5 !py-2" :disabled="withdrawalPayoutStore.submitting">
                {{ withdrawalPayoutStore.submitting ? '创建中...' : '创建' }}
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>

    <!-- 发布订单弹窗（管理员发单 → POST /orders/create，进大厅 PENDING） -->
    <div v-if="publishModal" class="modal-scrim modal-scrim--sheet">
      <div class="absolute inset-0" aria-hidden="true" @click="closePublishModal"></div>

      <div class="modal-card modal-sheet" role="dialog" aria-modal="true">
        <div class="relative z-10">
          <h3 class="text-2xl font-semibold text-ink-1">发布订单</h3>
          <p class="mt-2 text-sm text-ink-2">以管理员身份发单，订单进入大厅待接单，并自动通知打手。</p>

          <div v-if="publishModal.error" class="message-error mt-4">{{ publishModal.error }}</div>
          <div v-if="publishGameOptions.length && !hasActivePublishGame" class="message-info mt-4">
            当前所有游戏都未上架，建议先到「游戏管理」上架游戏；也可以直接选择未上架游戏发单。
          </div>
          <div v-else-if="!publishGameOptions.length" class="message-info mt-4">
            暂无游戏数据，请先在「游戏管理」中新建并上架游戏。
          </div>

          <form class="mt-5 space-y-4" @submit.prevent="submitPublishModal">
            <div>
              <label class="label" for="publish-game">游戏</label>
              <select id="publish-game" v-model="publishModal.game_id" class="input">
                <option :value="''" disabled>请选择游戏</option>
                <option v-for="game in publishGameOptions" :key="game.id" :value="game.id">
                  {{ game.name }}（{{ game.is_active ? '已上架' : '未上架' }}）
                </option>
              </select>
            </div>

            <div>
              <label class="label" for="publish-title">标题</label>
              <input id="publish-title" v-model="publishModal.title" class="input" maxlength="200" placeholder="例如：王者荣耀上分订单" />
            </div>
            <div>
              <label class="label" for="publish-intro">简介</label>
              <textarea id="publish-intro" v-model="publishModal.intro" rows="2" class="input resize-none" maxlength="5000"></textarea>
            </div>
            <div>
              <label class="label" for="publish-service-type">服务类型</label>
              <input id="publish-service-type" v-model="publishModal.service_type" class="input" type="text" disabled />
            </div>
            <!-- 价格：只保留一个发单价格输入（区间价格已下线） -->
            <div>
              <label class="label" for="publish-price">发单价格</label>
              <input
                id="publish-price"
                v-model="publishModal.price"
                type="number"
                min="0.01"
                step="0.01"
                class="input"
                placeholder="例如 60"
              />
            </div>

            <div class="publish-grid grid gap-4 sm:grid-cols-2">
              <div>
                <label class="label" for="publish-max-claims">最大接单人数</label>
                <input id="publish-max-claims" v-model="publishModal.max_claims" type="number" min="1" max="100" class="input" />
              </div>
              <div>
                <label class="label" for="publish-deadline">截止时间</label>
                <input id="publish-deadline" v-model="publishModal.deadline" type="datetime-local" class="input" />
              </div>
              <div>
                <label class="label" for="publish-server">区服（可选）</label>
                <input
                  id="publish-server"
                  v-model="publishModal.server"
                  type="text"
                  class="input"
                  maxlength="50"
                  placeholder="例如：微信区"
                />
              </div>
              <div>
                <label class="label" for="publish-payout-delay-days">到账时效（不填按默认 3 天）</label>
                <div class="flex items-center gap-2">
                  <input id="publish-payout-delay-days" v-model="publishModal.payout_delay_days" type="number" min="0" max="30" step="1" class="input" placeholder="天（0-30）" />
                  <span class="text-sm text-ink-3">天</span>
                  <input id="publish-payout-delay-hours" v-model="publishModal.payout_delay_hours" type="number" min="0" max="23" step="1" class="input" placeholder="小时（0-23）" />
                  <span class="text-sm text-ink-3">小时</span>
                </div>
                <div class="mt-2 flex flex-wrap gap-2">
                  <button
                    v-for="shortcut in publishPayoutDelayShortcuts"
                    :key="shortcut.label"
                    type="button"
                    class="filter-pill"
                    @click="applyPublishPayoutDelayShortcut(shortcut)"
                  >
                    {{ shortcut.label }}
                  </button>
                </div>
              </div>
              <div class="sm:col-span-2">
                <label class="label" for="publish-boss-contact">老板ID <span class="text-danger">*</span></label>
                <input
                  id="publish-boss-contact"
                  v-model="publishModal.boss_contact"
                  type="text"
                  class="input"
                  maxlength="64"
                  placeholder="接单后打手可见，用于添加你为好友"
                />
              </div>
            </div>

            <div v-if="isAdmin && !individualServiceFeeEnabled" class="rounded-tile border border-line-1 bg-surface-2 p-4 text-sm text-ink-2">
              后台已关闭单独服务费设置，本单按全局服务费收取{{ globalServiceFeeRate > 0 ? `（当前 ${globalServiceFeeRate}%）` : '（当前全局为 0%，不收取）' }}。
            </div>

            <div v-if="individualServiceFeeEnabled" class="rounded-tile border border-line-1 p-4">
              <div class="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <p class="text-sm font-semibold text-ink-1">本单服务费</p>
                  <p class="mt-1 text-xs leading-5 text-ink-3">开启后按全局费率收取；也可为本单自定义费率或关闭。</p>
                </div>
                <button
                  type="button"
                  :class="publishModal.service_fee_enabled ? 'filter-pill-active' : 'filter-pill'"
                  :aria-pressed="publishModal.service_fee_enabled"
                  @click="publishModal.service_fee_enabled = !publishModal.service_fee_enabled"
                >
                  {{ publishModal.service_fee_enabled ? '已开启' : '未开启' }}
                </button>
              </div>
              <p class="mt-2 text-xs leading-5 text-ink-2">
                <template v-if="globalServiceFeeRate > 0">当前全局服务费 {{ globalServiceFeeRate }}%；自定义费率留空时按此收取。</template>
                <template v-else>后台全局服务费为 0%；如需收取，请填写自定义费率。</template>
              </p>
              <div v-if="publishModal.service_fee_enabled" class="mt-3">
                <label class="label" for="publish-service-fee-rate">自定义费率（%，留空 = 按全局）</label>
                <div class="flex flex-wrap items-center gap-2">
                  <input id="publish-service-fee-rate" v-model="publishModal.service_fee_rate" type="number" min="0" max="100" step="0.1" class="input max-w-[140px]" placeholder="例如：8" />
                  <button
                    v-for="shortcut in publishServiceFeeShortcuts"
                    :key="shortcut.label"
                    type="button"
                    class="filter-pill"
                    @click="applyPublishServiceFeeShortcut(shortcut)"
                  >{{ shortcut.label }}</button>
                </div>
                <p v-if="publishServiceFeePreview" class="mt-2 text-xs leading-5 text-ink-2">
                  订单金额 {{ formatMoneyFixed(publishServiceFeePreview.price) }} · 服务费 {{ formatFeeRate(publishServiceFeePreview.ratePercent) }} -{{ formatMoneyFixed(publishServiceFeePreview.fee) }} · 打手实际到账 <span class="font-semibold text-price">{{ formatMoneyFixed(publishServiceFeePreview.net) }}</span>
                </p>
              </div>
            </div>

            <!-- 炸单赔偿金：开关默认关，开启后填写金额（>0）；未开启提交不带 compensation_amount -->
            <div class="rounded-tile border border-line-1 p-4">
              <div class="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <p class="text-sm font-semibold text-ink-1">炸单赔偿金</p>
                  <p class="mt-1 text-xs leading-5 text-ink-3">打手接单时冻结，订单完结自动返还；炸单可由管理员扣除。</p>
                </div>
                <button
                  type="button"
                  :class="publishModal.compensation_enabled ? 'filter-pill-active' : 'filter-pill'"
                  :aria-pressed="publishModal.compensation_enabled"
                  @click="publishModal.compensation_enabled = !publishModal.compensation_enabled"
                >
                  {{ publishModal.compensation_enabled ? '已开启' : '未开启' }}
                </button>
              </div>
              <div v-if="publishModal.compensation_enabled" class="mt-3">
                <label class="label" for="publish-compensation">赔偿金额</label>
                <input id="publish-compensation" v-model="publishModal.compensation_amount" type="number" min="0.01" step="0.01" class="input" placeholder="例如 50" />
              </div>
            </div>

            <!-- 最低保证金要求：留空 = 不限制；填写 1000 则保证金 ≥1000 的打手才能接单 -->
            <div class="rounded-tile border border-line-1 p-4">
              <label class="label" for="publish-min-deposit">最低保证金要求（可选）</label>
              <input id="publish-min-deposit" v-model="publishModal.min_deposit_required" type="number" min="1" step="1" class="input" placeholder="例如 1000" />
              <p class="mt-1 text-xs leading-5 text-ink-3">留空表示不限制；填写 1000 则保证金 ≥1000 的打手才能接单</p>
            </div>

            <div>
              <label class="label" for="publish-attachments">图片附件（可选）</label>
              <input id="publish-attachments" type="file" accept="image/png,image/jpeg,image/webp" multiple class="input min-h-[44px]" @change="publishModal.attachments = $event.target.files" />
              <p class="mt-1 text-xs text-ink-3">最多5张，支持 PNG、JPEG、WebP，单张不超过10MB。</p>
              <p v-if="publishModal.uploadProgress" class="mt-2 text-sm text-primary">图片上传中：{{ publishModal.uploadProgress }}</p>
            </div>
            <div>
              <label class="label" for="publish-description">需求描述</label>
              <textarea
                id="publish-description"
                v-model="publishModal.description"
                rows="3"
                class="input resize-none"
                maxlength="2000"
                placeholder="补充给打手的要求，例如上线时间、沟通方式等（选填）"
              ></textarea>
            </div>

            <div class="flex justify-end gap-3 pt-2">
              <button type="button" class="btn-ghost !px-4 !py-2" @click="closePublishModal">取消</button>
              <button type="submit" class="btn-primary !px-5 !py-2" :disabled="publishModal.submitting">
                {{ publishModal.submitting ? '发布中...' : '发布到大厅' }}
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>

    <!-- 订单图片大图预览（z-index 120，高于弹窗） -->
    <Lightbox
      :images="orderLightbox.images"
      :visible="orderLightbox.visible"
      :start-index="orderLightbox.index"
      @close="orderLightbox.visible = false"
    />

    <!-- 新建 / 编辑游戏弹窗 -->
    <div v-if="gameModal" class="modal-scrim modal-scrim--sheet">
      <div class="absolute inset-0" aria-hidden="true" @click="closeGameModal"></div>

      <div class="modal-card modal-sheet" role="dialog" aria-modal="true">
        <div class="relative z-10">
          <h3 class="text-2xl font-semibold text-ink-1">{{ gameModal.mode === 'create' ? '新建游戏' : '编辑游戏' }}</h3>
          <p v-if="gameModal.mode === 'create'" class="mt-2 text-sm text-ink-2">
            新建默认下架，需手动上架后才会在对外游戏专区展示。
          </p>
          <p v-else class="mt-2 text-sm text-ink-2">
            #{{ gameModal.id }} · {{ getGameCategoryMeta(gameModal.category).label }} / {{ getGamePlatformLabel(gameModal.platform) }}<template v-if="gameModal.english_name"> · {{ gameModal.english_name }}</template>
          </p>

          <div v-if="gameModal.error" class="message-error mt-4">{{ gameModal.error }}</div>

          <form class="mt-5 space-y-4" @submit.prevent="submitGameModal">
            <div>
              <label class="label" for="game-name">名称</label>
              <input
                id="game-name"
                v-model="gameModal.name"
                type="text"
                class="input"
                maxlength="100"
                placeholder="游戏中文名，例如：三角洲行动"
              />
            </div>

            <template v-if="gameModal.mode === 'create'">
              <div>
                <label class="label" for="game-english-name">英文名（可选）</label>
                <input
                  id="game-english-name"
                  v-model="gameModal.english_name"
                  type="text"
                  class="input"
                  maxlength="150"
                  placeholder="例如：Delta Force"
                />
              </div>

              <div class="publish-grid grid gap-4 sm:grid-cols-2">
                <div>
                  <label class="label" for="game-category">分类</label>
                  <select id="game-category" v-model="gameModal.category" class="input">
                    <option v-for="option in gameCategoryOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
                  </select>
                </div>
                <div>
                  <label class="label" for="game-platform">平台</label>
                  <select id="game-platform" v-model="gameModal.platform" class="input">
                    <option v-for="option in gamePlatformOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
                  </select>
                </div>
              </div>

              <div>
                <label class="label" for="game-logo">Logo（可选）</label>
                <input id="game-logo" type="file" accept="image/*" class="input min-h-[44px]" @change="gameModal.logo = $event.target.files?.[0] || null" />
              </div>

              <div>
                <label class="label" for="game-description">一句话简介（可选）</label>
                <input
                  id="game-description"
                  v-model="gameModal.description"
                  type="text"
                  class="input"
                  maxlength="100"
                  placeholder="展示在游戏卡片上的简介"
                />
              </div>
            </template>

            <div>
              <label class="label" for="game-sort-order">排序号（越小越靠前）</label>
              <input
                id="game-sort-order"
                v-model.number="gameModal.sort_order"
                type="number"
                min="0"
                step="1"
                class="input"
              />
            </div>

            <div class="flex justify-end gap-3 pt-2">
              <button type="button" class="btn-ghost !px-4 !py-2" @click="closeGameModal">取消</button>
              <button type="submit" class="btn-primary !px-5 !py-2" :disabled="gameModal.submitting">
                {{ gameModal.submitting ? '保存中...' : (gameModal.mode === 'create' ? '创建' : '保存') }}
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>

    <!-- 删除游戏确认弹窗 -->
    <div v-if="gameDeleteModal" class="modal-scrim modal-scrim--sheet">
      <div class="absolute inset-0" aria-hidden="true" @click="closeGameDeleteModal"></div>

      <div class="modal-card modal-sheet" role="dialog" aria-modal="true">
        <div class="relative z-10">
          <h3 class="text-2xl font-semibold text-ink-1">删除游戏</h3>
          <p class="mt-2 text-sm text-ink-2">
            确认删除「{{ gameDeleteModal.name }}」？关联订单的游戏引用会被置空，该操作不可恢复。
          </p>

          <div v-if="gameDeleteModal.error" class="message-error mt-4">{{ gameDeleteModal.error }}</div>

          <div class="mt-5 flex justify-end gap-3">
            <button type="button" class="btn-ghost !px-4 !py-2" @click="closeGameDeleteModal">取消</button>
            <button
              type="button"
              class="btn-danger !px-5 !py-2"
              :disabled="gameDeleteModal.submitting"
              @click="confirmDeleteGame"
            >
              {{ gameDeleteModal.submitting ? '删除中...' : '确认删除' }}
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 注：.admin-order-thumbs / .admin-order-thumb 已提升到 assets/main.css 的
   @layer components —— AfterSaleStatusModal 也在用该类名，而它 teleport 到 body，
   scoped 规则作用不到，故必须全局定义（单一来源，勿在此处重复）。 */

/* ── 编辑弹窗：已有附件缩略图 + 右上角删除按钮 ── */
.admin-edit-thumb {
  display: block;
  width: 60px;
  height: 60px;
  border-radius: 14px;
  border: 1px solid var(--line-1);
  background: var(--surface-2);
  object-fit: cover;
}

.admin-edit-thumb-remove {
  position: absolute;
  top: -7px;
  right: -7px;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: 9999px;
  border: none;
  background: var(--danger);
  color: #fff;
  font-size: 15px;
  line-height: 1;
  cursor: pointer;
  transition: opacity 0.15s ease, transform 0.15s ease;
}

.admin-edit-thumb-remove:hover {
  opacity: 0.88;
}

.admin-edit-thumb-remove:active {
  transform: scale(0.92);
}

.admin-edit-thumb-remove:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

/* ── 接单名单条目：主题表面色卡片，双主题可读 ── */
.claims-item {
  border-radius: 14px;
  border: 1px solid var(--line-1);
  background: var(--surface-2);
  padding: 12px;
}
</style>

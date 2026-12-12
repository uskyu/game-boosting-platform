/**
 * Orders store using Pinia.
 * Manages order state and operations.
 */

import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import api from '@/utils/api'
import { tryDirectImageUpload } from '@/utils/directImageUpload'
import { useAuthStore } from '@/stores/auth'
import { useSettingsStore } from '@/stores/settings'
import { playNewOrderOnceForOrders } from '@/utils/newOrderChime'

// 大厅列表兜底发声只认最近 10 分钟发布的新单；用户切回大厅时不会把积压的
// 旧单一次性补响。未来时间留 2 分钟容差，避免客户端/服务端时钟偏差误判。
const HALL_NEW_ORDER_SOUND_WINDOW_MS = 10 * 60 * 1000

export const useOrdersStore = defineStore('orders', () => {
  // State
  const orders = ref([])
  const ordersContext = ref('hall')
  const ordersByContext = ref({
    hall: [],
    minePublished: [],
  })
  const ordersLoadedByContext = ref({
    hall: false,
    minePublished: false,
  })
  const ordersLoadingByContext = ref({
    hall: false,
    minePublished: false,
  })
  const ordersCacheByKey = ref({})
  const ordersCacheKeyByContext = ref({
    hall: '',
    minePublished: '',
  })
  const currentOrder = ref(null)
  const analysisResult = ref(null)
  const loading = ref(false)
  const analyzing = ref(false)
  const error = ref(null)
  const pagination = ref({
    page: 1,
    pageSize: 20,
    total: 0,
    pages: 0,
  })
  const paginationByContext = ref({
    hall: { page: 1, pageSize: 20, total: 0, pages: 0 },
    minePublished: { page: 1, pageSize: 20, total: 0, pages: 0 },
  })
  const filters = ref({
    gameName: '',
    status: '',
    bossContact: '',
    q: '',
  })
  const claims = ref([])
  const claimsOrderId = ref(null)
  const claimsLoading = ref(false)
  // 打手自己的接单单（GET /orders/claims/mine）
  const myClaims = ref([])
  const myClaimsLoading = ref(false)
  const myClaimsError = ref(null)
  const myClaimsLoaded = ref(false)
  const myClaimsPagination = ref({ page: 1, pageSize: 20, total: 0, pages: 0 })
  const myClaimsCache = ref({})
  let activeMyClaimsCacheKey = ''
  // 取消协商（双方同意/拒绝，无管理员）：当前订单的协商请求列表
  const cancelRequests = ref([])
  const cancelRequestsOrderId = ref(null)
  const cancelRequestsLoading = ref(false)
  // 大厅摘要（GET /orders/hall-digest，或列表响应随带的 hall_* 字段）：
  // 大厅断线兜底轮询用它对比基线，摘要没变就跳过全量列表（见 OrderHallView）。
  // 只由列表响应写入——它代表"与当前列表同批"的摘要；摘要探测结果不回写，
  // 避免视图把探测快照误当列表基线。
  const hallDigest = ref(null)
  // 大厅顶部统计条的全量数字（2026-10-19）：待接单 / 进行中 / 待审核 / 今日完成。
  // 由 hall-digest 接口下发（服务端按全量口径算），**不再**在当页列表上 filter。
  // 与 hallDigest 分开存：摘要基线有自己的"只由列表写入"约束，统计数字没有。
  const hallStats = ref(null)
  // 大厅排序模式（站点设置 hall_sort_mode）：NEWEST=最新发布优先（默认），
  // OLDEST=最早发布优先。列表/摘要响应都会随带真实值，WS hall_sort_changed
  // 事件也会同步；大厅摘要基线与本地插卡方向都必须跟随它。
  const hallSortMode = ref('NEWEST')

  // Getters
  const hasOrders = computed(() => orders.value.length > 0)
  const pendingOrders = computed(() => 
    orders.value.filter(o => o.status === 'PENDING')
  )
  const lockedOrders = computed(() => 
    orders.value.filter(o => o.status === 'LOCKED')
  )
  const deliveredOrders = computed(() =>
    orders.value.filter(o => o.status === 'DELIVERED')
  )
  const completedOrders = computed(() =>
    orders.value.filter(o => o.status === 'COMPLETED')
  )

  // 详情/报名请求序号：组件复用或快速切换页面时，旧响应不得覆盖当前数据。
  let orderDetailRequestSeq = 0
  let claimsRequestSeq = 0
  let cancelRequestsRequestSeq = 0
  // 摘要探测独立序号：不能被详情页的加载/清理（orderDetailRequestSeq）连带作废，
  // 反之摘要探测也不该作废详情请求。
  let digestRequestSeq = 0

  // 看过的订单详情快照（含 description/凭证等全量字段），只保留最近若干条：
  // 再次点开同一订单时先把页面铺满，后台静默补全，避免整页骨架屏（老板侧
  // 跨境链路上详情请求要 1-2 秒，纯骨架看起来就是「点开一片白」）。
  const ORDER_DETAIL_CACHE_LIMIT = 20
  const orderDetailCacheById = ref({})

  function rememberOrderDetail(order) {
    const key = String(order?.id ?? '')
    if (!key) return
    const next = { ...orderDetailCacheById.value, [key]: order }
    const keys = Object.keys(next)
    if (keys.length > ORDER_DETAIL_CACHE_LIMIT) {
      for (const staleKey of keys.slice(0, keys.length - ORDER_DETAIL_CACHE_LIMIT)) {
        delete next[staleKey]
      }
    }
    orderDetailCacheById.value = next
  }

  // 用已有数据（详情缓存优先，其次任意列表缓存里的同 id 卡片）预填 currentOrder。
  // 返回是否命中缓存；命中的调用方应改走静默刷新，别再切成整页骨架。
  function primeOrderDetail(orderId) {
    if (orderId === null || orderId === undefined) return false
    const detailCached = orderDetailCacheById.value[String(orderId)]
    if (detailCached) {
      currentOrder.value = detailCached
      return true
    }
    for (const cache of Object.values(ordersCacheByKey.value)) {
      const listItem = (cache?.items || []).find((item) => Number(item.id) === Number(orderId))
      if (listItem) {
        currentOrder.value = listItem
        return true
      }
    }
    return false
  }

  // Actions
  async function analyzeRequirement(description) {
    analyzing.value = true
    error.value = null
    analysisResult.value = null
    
    try {
      const response = await api.post('/orders/analyze', {
        description,
      })
      
      analysisResult.value = response.data
      return { success: true, data: response.data }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message }
    } finally {
      analyzing.value = false
    }
  }

  async function createOrder(orderData) {
    loading.value = true
    error.value = null
    
    try {
      const response = await api.post('/orders/create', orderData)
      
      // Add new order to the beginning of the list
      orders.value.unshift(response.data)
      
      // Clear analysis result
      analysisResult.value = null
      
      return { success: true, data: response.data }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message }
    } finally {
      loading.value = false
    }
  }

  // 轮询快照对比：这些字段任一变化才需要重渲；更新时间/标题/摘要等
  // 变更必然伴随其中之一（updated_at 会跳）。
  function orderSnapshotKey(order) {
    return [
      order.id,
      order.status,
      order.claim_status,
      order.claimed_count,
      order.updated_at,
      order.deadline || '',
      order.priority ?? '',
      order.accept_available_at || '',
      // 等待时间 pending → 计算完成 / 拉黑标记变化也必须触发重渲：
      // 只比 accept_available_at 时，pending 卡片在保证金关闭（两值都为 null）
      // 或同一时间点下会被判成「没变化」，卡片会永远停在「加载中」。
      order.accept_window_pending ?? '',
      order.accept_blocked ?? '',
      order.accept_blocked_reason || '',
      order.accept_wait_seconds ?? '',
      order.my_claim?.status || '',
      order.cancel_pending ?? '',
      order.after_sale_pending ?? '',
      order.my_claim?.cancel_pending ?? '',
      order.compensation_amount ?? '',
      // 指定单徽标/标签依赖该字段，变化时必须触发卡片重渲
      order.designated_booster_id ?? '',
      order.title || '',
      order.intro || '',
    ].join('|')
  }

  function isSameOrderSnapshot(prev, next) {
    if (!Array.isArray(prev) || prev.length !== next.length) return false
    for (let i = 0; i < next.length; i += 1) {
      if (orderSnapshotKey(prev[i]) !== orderSnapshotKey(next[i])) return false
    }
    return true
  }

  // 列表按查询上下文缓存；大厅与我的派单结果绝不共用响应槽位。
  const orderListSeq = new Map()
  const orderListActiveRequests = new Map()
  const orderListVisibleRequests = { hall: 0, minePublished: 0 }
  const orderListSilentQueued = new Map()
  let activeOrdersCacheKey = ''

  function buildOrdersRequest(options, context) {
    const contextPagination = paginationByContext.value[context]
    const params = {
      page: options.page || contextPagination.page,
      pageSize: options.pageSize || contextPagination.pageSize,
    }

    if (context === 'minePublished') {
      if (filters.value.gameName) params.game_name = filters.value.gameName
      if (filters.value.q) params.q = filters.value.q
      if (filters.value.status) params.status = filters.value.status
      if (filters.value.bossContact) params.boss_contact = filters.value.bossContact
    }
    if (options.bossContact) params.boss_contact = options.bossContact
    if (context === 'minePublished') params.mine_published = true
    if (options.slim) params.slim = 1
    return params
  }

  function cacheKeyFor(context, params) {
    // slim 只裁剪响应体字段，不改变「这是哪一批数据」的身份。把它排除在缓存键
    // 之外：否则 hasOrdersForContext（判断有无缓存）与实际写入缓存的请求会算出
    // 两个不同的键，出现「明明有缓存却仍然显示骨架屏」。
    const entries = Object.keys(params)
      .filter((key) => key !== 'slim')
      .sort()
      .map((key) => [key, params[key]])
    return `${context}:${JSON.stringify(entries)}`
  }

  function activateOrdersCache(context, cacheKey) {
    const nextContext = context === 'minePublished' ? 'minePublished' : 'hall'
    ordersContext.value = nextContext
    activeOrdersCacheKey = cacheKey
    const cached = ordersCacheByKey.value[cacheKey]
    orders.value = cached?.items ?? []
    ordersByContext.value[nextContext] = orders.value
    ordersLoadedByContext.value[nextContext] = Boolean(cached)
    pagination.value = cached?.pagination ?? paginationByContext.value[nextContext]
    paginationByContext.value[nextContext] = pagination.value
    loading.value = !cached && Boolean(ordersLoadingByContext.value[nextContext])
    error.value = null
  }

  async function fetchOrders(options = {}) {
    const silent = Boolean(options.silent)
    const context = options.minePublished ? 'minePublished' : 'hall'
    const params = options._frozenParams || buildOrdersRequest(options, context)
    const cacheKey = options._cacheKey || cacheKeyFor(context, params)
    const requestKey = cacheKey
    const activeCount = orderListActiveRequests.get(requestKey) || 0
    if (silent && activeCount > 0) {
      orderListSilentQueued.set(requestKey, { options: { ...options }, params: { ...params }, context, cacheKey })
      return { success: true, skipped: true, queued: true }
    }

    const requestSeq = (orderListSeq.get(requestKey) || 0) + 1
    orderListSeq.set(requestKey, requestSeq)
    orderListActiveRequests.set(requestKey, activeCount + 1)
    activateOrdersCache(context, cacheKey)
    if (!silent) {
      orderListVisibleRequests[context] += 1
      error.value = null
      ordersLoadingByContext.value[context] = true
      if (ordersContext.value === context && !ordersCacheByKey.value[cacheKey]) loading.value = true
    }

    try {
      const response = await api.get('/orders/', {
        params,
        timeout: 10000,
      })

      if (requestSeq !== orderListSeq.get(requestKey)) {
        return { success: true, stale: true }
      }

      // 大厅摘要随列表响应顺带下发（可选字段，老后端没有）：存下来供大厅
      // 断线兜底建立对比基线，省掉"全量成功后再单独探一次摘要"的请求。
      // 只认大厅口径：mine_published（我的派单）后端不下发这些字段，其计数
      // 范围也与大厅不同，不能拿来做基线。字段缺失时保持原值不动（null），
      // 视图会走探测兜底。
      // 大厅排序模式也只有 hall 范围下发；mine_published 恒为 null，不能拿它
      // 覆盖当前模式（否则从「我的派单」回来会把排序模式误判成默认）。
      if (context === 'hall' && response.data.hall_sort_mode != null) {
        setHallSortMode(response.data.hall_sort_mode)
      }
      if (
        context === 'hall'
        && (
          response.data.hall_count !== undefined
          || response.data.hall_max_updated_at !== undefined
          || response.data.hall_earliest_deadline !== undefined
        )
      ) {
        setHallDigest({
          count: response.data.hall_count,
          max_updated_at: response.data.hall_max_updated_at,
          earliest_deadline: response.data.hall_earliest_deadline,
        })
      }

      const items = response.data.items
      const previousSnapshot = ordersCacheByKey.value[cacheKey]
      const previous = previousSnapshot?.items ?? []
      // 大厅对账兜底发声：WS 半开/丢推送时，服务端可能没写通知行，但大厅
      // 列表仍能拉到新卡片。只对「本次新出现、状态可抢、发布时间在 10 分钟
      // 内」的订单响一次；必须用「该 cacheKey 之前是否有缓存快照」判断首次
      // 加载，不能看 previous.length：空大厅缓存（items=[]）后的第一张新单
      // 正是最需要兜底的场景。翻页/筛选切换会换 cacheKey，没有快照，不补响。
      if (context === 'hall' && silent && Boolean(previousSnapshot)) {
        const previousIds = new Set(previous.map((order) => String(order?.id)))
        const nowMs = Date.now()
        // 自己发布的单服务端不会给自己写通知；大厅兜底同样不应给自己响。
        // auth store 在 node 单测环境可能没有 localStorage 垫片，读取失败按
        // 「未知当前用户」处理，不能因此让整个列表刷新失败。
        let currentUserId = 0
        try {
          currentUserId = Number(useAuthStore().user?.id || 0)
        } catch {
          currentUserId = 0
        }
        const freshOrderIds = items
          .filter((order) => {
            if (!order || previousIds.has(String(order.id))) return false
            if (order.status !== 'PENDING') return false
            if (order.accept_blocked === true) return false
            if (currentUserId && Number(order.user_id) === currentUserId) return false
            const createdAt = Date.parse(order.created_at || '')
            if (!Number.isFinite(createdAt)) return false
            return nowMs - createdAt <= HALL_NEW_ORDER_SOUND_WINDOW_MS
              && createdAt - nowMs <= 2 * 60 * 1000
          })
          .map((order) => order.id)
        const notificationPrefs = useSettingsStore().preferences?.notification_settings || {}
        // 大厅兜底必须服从用户的通知偏好：关闭新订单通知 / 全局免打扰 /
        // 「新单播报」语音开关（new_order_sound 缺失 = 开）时都不能响。
        if (
          freshOrderIds.length
          && notificationPrefs.global_dnd !== true
          && notificationPrefs.SYSTEM_ANNOUNCEMENT !== false
          && notificationPrefs.new_order_sound !== false
        ) {
          playNewOrderOnceForOrders(freshOrderIds)
        }
      }
      const nextPagination = {
        page: response.data.page,
        pageSize: response.data.page_size,
        total: response.data.total,
        pages: response.data.pages,
      }
      ordersLoadedByContext.value[context] = true
      if (silent && isSameOrderSnapshot(previous, items)) {
        ordersCacheByKey.value[cacheKey] = {
          items: previous,
          pagination: nextPagination,
        }
        if (activeOrdersCacheKey === cacheKey) {
          orders.value = previous
          pagination.value = nextPagination
        }
        return { success: true, unchanged: true }
      }

      const snapshot = { items, pagination: nextPagination }
      ordersCacheByKey.value[cacheKey] = snapshot
      if (context === 'hall') ordersByContext.value.hall = items
      if (context === 'minePublished') ordersByContext.value.minePublished = items
      paginationByContext.value[context] = nextPagination
      if (activeOrdersCacheKey === cacheKey) {
        orders.value = items
        pagination.value = nextPagination
      }
      return { success: true }
    } catch (err) {
      if ((!silent || options.reportError) && activeOrdersCacheKey === cacheKey) {
        error.value = err.message
      }
      // status/retryAfter 供大厅判断「全量列表被限流」并按 Retry-After 退避；
      // 仅在实际存在时附加，其余调用方拿到的失败结构保持原样。
      const failure = { success: false, error: err.message }
      if (err.status !== undefined) failure.status = err.status
      if (err.retryAfter !== undefined) failure.retryAfter = err.retryAfter
      return failure
    } finally {
      const remaining = Math.max(0, (orderListActiveRequests.get(requestKey) || 1) - 1)
      if (remaining) orderListActiveRequests.set(requestKey, remaining)
      else orderListActiveRequests.delete(requestKey)

      if (!silent) {
        orderListVisibleRequests[context] = Math.max(0, orderListVisibleRequests[context] - 1)
      }
      if (requestSeq === orderListSeq.get(requestKey)) {
        ordersLoadingByContext.value[context] = orderListVisibleRequests[context] > 0
      }
      if (activeOrdersCacheKey === cacheKey && orderListVisibleRequests[context] === 0) {
        loading.value = false
      }

      const queued = orderListSilentQueued.get(requestKey)
      if (queued && !orderListActiveRequests.has(requestKey)) {
        orderListSilentQueued.delete(requestKey)
        queueMicrotask(() => {
          if (activeOrdersCacheKey !== queued.cacheKey) return
          fetchOrders({
            ...queued.options,
            ...queued.params,
            silent: true,
            minePublished: queued.context === 'minePublished',
            _frozenParams: queued.params,
            _cacheKey: queued.cacheKey,
          }).catch(() => {})
        })
      }
    }
  }

  // 保存列表响应随带的大厅摘要；缺字段用空值占位，保证"同一份摘要 → 同一个键"。
  function setHallDigest(digest) {
    if (!digest) return
    // 摘要若带排序模式（hall-digest），先同步模式：大厅摘要基线键包含模式，
    // 模式变更会让基线失配并触发全量对账。
    if (digest.hall_sort_mode != null) setHallSortMode(digest.hall_sort_mode)
    hallDigest.value = {
      count: Number(digest.count ?? 0),
      max_updated_at: digest.max_updated_at ?? null,
      earliest_deadline: digest.earliest_deadline ?? null,
    }
  }

  // 大厅排序模式只认 NEWEST/OLDEST，其它值（缺字段/脏数据）一律回落默认。
  function setHallSortMode(mode) {
    hallSortMode.value = mode === 'OLDEST' ? 'OLDEST' : 'NEWEST'
  }

  // 保存顶部统计条数字（只由 hall-digest 接口写入；字段缺失时保持 null，
  // 视图显示「—」而不是把 0 当成真实数字）
  function setHallStats(stats) {
    if (!stats) return
    // 大厅 P1b：include_stats=false 的摘要只做对账，四个统计字段是默认 0。
    // 必须只认 stats_included === true 的响应，否则 2 秒兜底轮询会把顶部
    // 统计反复清零；带 false/缺省字段时保留上一次有效值。
    if (stats.stats_included !== true) return
    hallStats.value = {
      pending_count: Number(stats.pending_count ?? 0),
      active_count: Number(stats.active_count ?? 0),
      pending_review_count: Number(stats.pending_review_count ?? 0),
      completed_today: Number(stats.completed_today ?? 0),
    }
  }

  // GET /orders/hall-digest?include_stats=<bool>
  // options.includeStats：false 时后端跳过较重的统计聚合（2 秒兜底轮询用），
  // 缺省 true 保证首屏/30 秒统计刷新拿到顶部数字。
  // 不写共享 loading（摘要只是断线兜边的判断输入，不驱动任何骨架屏），失败也不写
  // 共享 error（静默探测失败由调用方按"摘要不可用"退回全量刷新，不该在大厅顶部
  // 弹红条）。序号守卫保证被后续探测作废的旧响应不落地。
  async function fetchHallDigest(options = {}) {
    const includeStats = options.includeStats !== false
    const requestSeq = ++digestRequestSeq
    try {
      const response = await api.get('/orders/hall-digest', {
        params: { include_stats: includeStats },
      })
      if (requestSeq !== digestRequestSeq) {
        // 陈旧摘要不能给调用方做基线对比（会误判"没变"而跳过该拉的全量），
        // 因此 stale 结果不带 data。
        return {
          success: true,
          data: null,
          status: response.status,
          retryAfter: null,
          stale: true,
        }
      }
      // 统计条数字随摘要一起回来：成功一次即刷新（视图顶部不再依赖列表分页）；
      // setHallStats 自己会忽略 stats_included !== true 的轮询响应。
      setHallStats(response.data)
      // 摘要若随带排序模式，先落库再返回：调用方的摘要基线键包含模式，
      // 模式变更必须体现在同一轮键计算里，否则会拿旧键误判「摘要没变」。
      if (response.data?.hall_sort_mode != null) setHallSortMode(response.data.hall_sort_mode)
      return {
        success: true,
        data: response.data,
        status: response.status,
        retryAfter: null,
        stale: false,
      }
    } catch (err) {
      const result = {
        success: false,
        data: null,
        status: err.status,
        retryAfter: err.retryAfter ?? null,
        error: err.message,
        stale: false,
      }
      if (requestSeq !== digestRequestSeq) {
        // 被后续探测作废的失败同样只标 stale，不向调用方提供可用结论
        return { ...result, stale: true }
      }
      return result
    }
  }

  function setOrdersContext(context, options = {}) {
    const nextContext = context === 'minePublished' ? 'minePublished' : 'hall'
    if (nextContext === 'minePublished' && options.filters) {
      filters.value = { ...filters.value, ...options.filters }
    }
    if (options.page) {
      paginationByContext.value[nextContext] = {
        ...paginationByContext.value[nextContext],
        page: options.page,
      }
    }
    const params = options.params || buildOrdersRequest(options, nextContext)
    activateOrdersCache(nextContext, options.cacheKey || cacheKeyFor(nextContext, params))
  }

  function hasOrdersForContext(context, options = {}) {
    const nextContext = context === 'minePublished' ? 'minePublished' : 'hall'
    const cacheOptions = { ...options, minePublished: nextContext === 'minePublished' }
    const cacheKey = options.cacheKey || cacheKeyFor(nextContext, options.params || buildOrdersRequest(cacheOptions, nextContext))
    return Boolean(ordersCacheByKey.value[cacheKey])
  }

  async function refreshOrdersContext(context, options = {}) {
    const normalizedContext = context === 'minePublished' ? 'minePublished' : 'hall'
    if (normalizedContext === 'minePublished' && options.filters) {
      filters.value = { ...filters.value, ...options.filters }
    }
    const requestOptions = { ...options, minePublished: normalizedContext === 'minePublished' }
    const params = buildOrdersRequest(requestOptions, normalizedContext)
    const cacheKey = cacheKeyFor(normalizedContext, params)
    activateOrdersCache(normalizedContext, cacheKey)
    return fetchOrders({
      ...requestOptions,
      ...params,
      silent: Boolean(ordersCacheByKey.value[cacheKey]),
      _frozenParams: params,
      _cacheKey: cacheKey,
    })
  }


  // options.silent：调用方语义标记（接单前 freshness 校验、WS 状态变化刷新、
  // 缓存命中后的静默补全）。无论 silent 与否都不写共享 loading：共享 loading
  // 归列表请求（fetchOrders）所有，详情骨架屏由详情页自己的 detailLoading 驱动，
  // 发布页预填等场景需要自己的本地锁（recycleLoading），不能被列表刷新连带锁住。
  // 数据落地仍由请求序号守卫保护：clearCurrentOrder 或后续详情请求会把在飞的
  // 旧响应/旧 finally 作废（stale），不会污染 currentOrder，也不写共享状态。
  async function fetchOrder(orderId, options = {}) {
    const requestSeq = ++orderDetailRequestSeq
    error.value = null

    try {
      const response = await api.get(`/orders/${orderId}`)
      if (requestSeq !== orderDetailRequestSeq) {
        return { success: true, stale: true, data: response.data }
      }
      currentOrder.value = response.data
      rememberOrderDetail(response.data)
      return { success: true, data: response.data }
    } catch (err) {
      // status 用于调用方区分"真的没权限/被抢走"(403/404) 与网络失败
      if (requestSeq !== orderDetailRequestSeq) {
        return { success: false, stale: true, status: err.status, error: err.message }
      }
      error.value = err.message
      return { success: false, status: err.status, error: err.message }
    }
  }

  async function editOrder(orderId, payload) {
    loading.value = true
    error.value = null

    try {
      const response = await api.put(`/orders/${orderId}`, payload)

      // Update order in list
      const index = orders.value.findIndex(o => o.id === orderId)
      if (index !== -1) {
        orders.value[index] = response.data
      }

      if (currentOrder.value?.id === orderId) {
        currentOrder.value = response.data
      }

      return { success: true, data: response.data }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message }
    } finally {
      loading.value = false
    }
  }

  async function fetchClaims(orderId) {
    const requestSeq = ++claimsRequestSeq
    claimsLoading.value = true
    error.value = null
    try {
      const response = await api.get(`/orders/${orderId}/claims`)
      if (requestSeq !== claimsRequestSeq) {
        return { success: true, stale: true, data: response.data?.items ?? [] }
      }
      claims.value = response.data?.items ?? []
      claimsOrderId.value = Number(orderId)
      return { success: true, data: claims.value }
    } catch (err) {
      if (requestSeq !== claimsRequestSeq) {
        return { success: false, stale: true, error: err.message }
      }
      error.value = err.message
      return { success: false, error: err.message }
    } finally {
      if (requestSeq === claimsRequestSeq) {
        claimsLoading.value = false
      }
    }
  }

  // 打手自己的接单单：按筛选条件缓存，切换 tab 后返回可即时显示最近数据。
  let myClaimsRequestSeq = 0

  async function fetchMyClaims(status, page = 1, pageSize = 20, q = '', bossContact = '') {
    const params = { page, page_size: pageSize }
    if (status) params.status = status
    if (q && q.trim()) params.q = q.trim()
    if (bossContact && bossContact.trim()) params.boss_contact = bossContact.trim()
    const cacheKey = JSON.stringify(Object.keys(params).sort().map((key) => [key, params[key]]))
    activeMyClaimsCacheKey = cacheKey
    const cached = myClaimsCache.value[cacheKey]
    myClaims.value = cached?.items ?? []
    myClaimsPagination.value = cached?.pagination ?? { page, pageSize, total: 0, pages: 0 }
    myClaimsLoaded.value = Boolean(cached)

    const requestSeq = ++myClaimsRequestSeq
    myClaimsLoading.value = true
    myClaimsError.value = null
    try {
      const response = await api.get('/orders/claims/mine', { params, timeout: 10000 })
      if (requestSeq !== myClaimsRequestSeq) {
        return { success: true, stale: true }
      }
      const data = response.data || {}
      const items = data.items ?? []
      const paginationData = {
        page: data.page ?? page,
        pageSize: data.page_size ?? pageSize,
        total: data.total ?? items.length,
        pages: data.pages ?? 0,
      }
      myClaimsCache.value[cacheKey] = { items, pagination: paginationData }
      myClaimsLoaded.value = true
      if (activeMyClaimsCacheKey === cacheKey) {
        myClaims.value = items
        myClaimsPagination.value = paginationData
      }
      return { success: true, data: items }
    } catch (err) {
      if (requestSeq !== myClaimsRequestSeq) {
        return { success: false, stale: true, error: err.message }
      }
      myClaimsError.value = err.message
      return { success: false, error: err.message }
    } finally {
      if (requestSeq === myClaimsRequestSeq) {
        myClaimsLoading.value = false
      }
    }
  }

  function hasMyClaimsCache(status, page = 1, pageSize = 20, q = '', bossContact = '') {
    const params = { page, page_size: pageSize }
    if (status) params.status = status
    if (q && q.trim()) params.q = q.trim()
    if (bossContact && bossContact.trim()) params.boss_contact = bossContact.trim()
    const key = JSON.stringify(Object.keys(params).sort().map((name) => [name, params[name]]))
    return Boolean(myClaimsCache.value[key])
  }

  // 指定接单候选：GET /orders/designation-candidates?q=
  // q 为空返回最近指派的候选（recent），q ≥ 2 个字符返回搜索结果（results）。
  // 只读查询，不写共享 loading/error，也不碰列表缓存与分页。
  async function fetchDesignationCandidates(q = '') {
    const query = String(q ?? '').trim()
    try {
      const response = query
        ? await api.get('/orders/designation-candidates', { params: { q: query } })
        : await api.get('/orders/designation-candidates')
      return { success: true, data: response.data }
    } catch (err) {
      return { success: false, error: err.message }
    }
  }

  // 审核/驳回交付（发布人或管理员）：payload { action: 'approve' | 'reject', amount?, note?, deduction?, reason? }
  // deduction：炸单扣除的赔偿金（0 ≤ deduction ≤ compensation_amount，缺省不扣）
  async function reviewClaim(orderId, claimId, payload) {
    loading.value = true
    error.value = null
    try {
      const response = await api.put(`/orders/${orderId}/claims/${claimId}/review`, payload)
      const updated = response.data
      const index = claims.value.findIndex((claim) => claim.id === claimId)
      if (index !== -1) {
        claims.value.splice(index, 1, updated)
      }
      return { success: true, data: updated }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message }
    } finally {
      loading.value = false
    }
  }

  async function acceptOrder(orderId, payload = undefined) {
    // 不切换全局 loading：详情页骨架屏会卸载移动端 fixed 操作栏，
    // 接单请求期间整页再白一次（同 deliverOrder 的做法）。
    error.value = null

    try {
      // 接单验证码开启时后端要求 {captcha_id, captcha_code}；关闭时保持
      // 旧契约（无 body 参数），因此 payload 为空时只传 URL。
      const response = payload
        ? await api.put(`/orders/${orderId}/accept`, payload)
        : await api.put(`/orders/${orderId}/accept`)
      
      // Update order in list
      const index = orders.value.findIndex(o => o.id === orderId)
      if (index !== -1) {
        orders.value[index] = response.data
      }
      
      if (currentOrder.value?.id === orderId) {
        currentOrder.value = response.data
      }

      return { success: true, data: response.data }
    } catch (err) {
      error.value = err.message
      // detail 透传：服务端结构化错误（如每日接单量达限的
      // {code:'daily_accept_limit', benefit, level, current, limit}）
      // 由调用方做字段级展示，message 只承担可读文案。
      return { success: false, error: err.message, detail: err.original?.response?.data?.detail }
    }
  }

  // 新单通知随带的大厅 slim 卡片（服务端 WS payload 的 order_card）：本地插进
  // 大厅缓存第一页，让新单即时可见，避免为每张新单全量重刷整个大厅。
  // 只在「当前就在大厅、且当前激活的正是第一页缓存」时生效；其余上下文
  //（我的派单、翻页到第 2 页等）一律 no-op，交给下一轮摘要对账纠正。
  // 不动 hallDigest 基线：摘要会在下轮发现变化并做一次全量对账（期望的自愈路径）。
  // 卡片里 viewer 相关字段（accept_wait_seconds/accept_available_at）在服务端
  // 按在线收件人档位补算前可能为空，并由 accept_window_pending=true 显式标记；
  // 大厅此时显示「等待时间加载中」，下一轮 2s/10s 对账会补精确倒计时。
  function applyNewOrderCard(card) {
    if (!card || card.id == null) return false
    if (ordersContext.value !== 'hall') return false
    const cacheKey = activeOrdersCacheKey
    if (!cacheKey || !cacheKey.startsWith('hall:')) return false
    const cache = ordersCacheByKey.value[cacheKey]
    if (!cache || !Array.isArray(cache.items)) return false
    // 只认大厅第一页缓存：翻页/筛选后的批次不是新单该出现的位置。
    if (Number(cache.pagination?.page) !== 1) return false
    const orderId = Number(card.id)
    // 按 id 去重：已加载过的订单（重复通知/已在对账结果里）不再插入。
    if (cache.items.some((item) => Number(item.id) === orderId)) return false
    // 本地插入方向必须与服务端排序一致：OLDEST（最早发布优先）时新单排在
    // 列表末尾，否则卡片会先跳到第一行、下一轮全量对账又跳回末尾（明显闪动）。
    const items = hallSortMode.value === 'OLDEST' ? [...cache.items, card] : [card, ...cache.items]
    // 只抬 total（新单确实让大厅多了一条）；items 可能比 pageSize 多一条，
    // 属于可接受的最小不一致，下一轮全量对账会自然收敛。
    const nextPagination = {
      ...(cache.pagination || {}),
      total: (Number(cache.pagination?.total) || 0) + 1,
    }
    ordersCacheByKey.value[cacheKey] = { items, pagination: nextPagination }
    orders.value = items
    ordersByContext.value.hall = items
    pagination.value = nextPagination
    paginationByContext.value.hall = nextPagination
    return true
  }

  function applyOrderStateChange(change) {
    const orderId = Number(change?.order_id || 0)
    if (!orderId) return

    const patchOrder = (item) => {
      if (change.status != null) item.status = change.status
      if (change.claim_status != null) item.claim_status = change.claim_status
      if (change.claimed_count != null) item.claimed_count = Number(change.claimed_count)
    }
    for (const cache of Object.values(ordersCacheByKey.value)) {
      const cachedOrder = cache.items.find((item) => Number(item.id) === orderId)
      if (cachedOrder) patchOrder(cachedOrder)
    }
    for (const contextOrders of Object.values(ordersByContext.value)) {
      const contextOrder = contextOrders.find((item) => Number(item.id) === orderId)
      if (contextOrder) patchOrder(contextOrder)
    }
    const order = orders.value.find((item) => Number(item.id) === orderId)
    if (order) patchOrder(order)

    // 详情页打开的订单可能不在当前大厅列表里（筛选后未加载/未挂在大厅），
    // 命中 currentOrder 时同样 patch，让详情页收到订单状态变化。
    if (Number(currentOrder.value?.id) === orderId) {
      if (change.status != null) currentOrder.value.status = change.status
      if (change.claim_status != null) currentOrder.value.claim_status = change.claim_status
      if (change.claimed_count != null) currentOrder.value.claimed_count = Number(change.claimed_count)
    }
  }

  async function deliverOrder(orderId, deliveryNote) {
    // 不切换全局 loading：详情页骨架屏会卸载交付弹窗，丢失其关闭事件
    error.value = null

    try {
      const payload = deliveryNote ? { delivery_note: deliveryNote, notes: deliveryNote } : undefined
      const response = payload
        ? await api.put(`/orders/${orderId}/deliver`, payload)
        : await api.put(`/orders/${orderId}/deliver`)

      const index = orders.value.findIndex(o => o.id === orderId)
      if (index !== -1) {
        orders.value[index] = response.data
      }

      if (currentOrder.value?.id === orderId) {
        currentOrder.value = response.data
      }

      return { success: true, data: response.data }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message }
    }
  }

  function syncOrderListDeliveryAttachments(orderId, attachments) {
    const index = orders.value.findIndex((item) => Number(item.id) === Number(orderId))
    if (index === -1) return

    // Order list items may be slim summaries. Patch only fields they already expose
    // instead of replacing the summary with a full detail response.
    const summary = orders.value[index]
    const updated = { ...summary }
    let changed = false
    if (Object.prototype.hasOwnProperty.call(summary, 'delivery_attachments')) {
      updated.delivery_attachments = [...attachments]
      changed = true
    }
    if (summary.my_claim && typeof summary.my_claim === 'object') {
      updated.my_claim = { ...summary.my_claim, delivery_attachments: [...attachments] }
      changed = true
    }
    if (changed) orders.value[index] = updated
  }

  async function uploadDeliverAttachment(orderId, file) {
    error.value = null
    try {
      // 优先 COS 直传（不经服务器带宽）；未启用或失败则回退 multipart。
      const direct = await tryDirectImageUpload(file, {
        scope: 'delivery_attachment',
        orderId,
      })
      let saved = direct
      if (!saved) {
        const form = new FormData()
        form.append('attachment', file)
        const response = await api.post(`/orders/${orderId}/deliver-attachments`, form, {
          headers: { 'Content-Type': 'multipart/form-data' },
          timeout: 120000,
        })
        saved = response.data
      }
      if (Number(currentOrder.value?.id) === Number(orderId)) {
        const claim = currentOrder.value.my_claim
        const savedAttachments = claim
          ? claim.delivery_attachments
          : currentOrder.value.delivery_attachments
        const existing = Array.isArray(savedAttachments) ? [...savedAttachments] : []
        existing.push(saved)
        const updated = { ...currentOrder.value, delivery_attachments: existing }
        if (claim) {
          updated.my_claim = { ...claim, delivery_attachments: [...existing] }
        }
        currentOrder.value = updated
        syncOrderListDeliveryAttachments(orderId, existing)
      }
      return { success: true, data: saved }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message, status: err.status }
    }
  }

  async function deleteDeliverAttachment(orderId, attachmentIndex) {
    error.value = null
    try {
      const response = await api.delete(`/orders/${orderId}/deliver-attachments/${attachmentIndex}`)
      const responseAttachments = response.data?.my_claim?.delivery_attachments
        ?? response.data?.delivery_attachments
      const claim = Number(currentOrder.value?.id) === Number(orderId)
        ? currentOrder.value.my_claim
        : null
      const currentSavedAttachments = claim
        ? claim.delivery_attachments
        : currentOrder.value?.delivery_attachments
      const currentAttachments = Array.isArray(currentSavedAttachments) ? currentSavedAttachments : []
      const attachments = Array.isArray(responseAttachments)
        ? [...responseAttachments]
        : currentAttachments.filter((_, index) => index !== Number(attachmentIndex))
      const responseClaim = response.data?.my_claim
      if (Number(currentOrder.value?.id) === Number(orderId)) {
        const updated = { ...currentOrder.value, delivery_attachments: [...attachments] }
        if (claim || responseClaim) {
          updated.my_claim = {
            ...(claim || {}),
            ...(responseClaim || {}),
            delivery_attachments: [...attachments],
          }
        }
        currentOrder.value = updated
      }
      syncOrderListDeliveryAttachments(orderId, attachments)
      return { success: true, data: response.data }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message }
    }
  }

  // payload: { amount?: number|string, note?: string } —— amount 缺省全额结算
  async function confirmOrder(orderId, payload = null) {
    loading.value = true
    error.value = null

    try {
      const response = await api.put(`/orders/${orderId}/confirm`, payload || {})

      const index = orders.value.findIndex(o => o.id === orderId)
      if (index !== -1) {
        orders.value[index] = response.data
      }

      if (currentOrder.value?.id === orderId) {
        currentOrder.value = response.data
      }

      return { success: true, data: response.data }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message }
    } finally {
      loading.value = false
    }
  }

  async function disputeOrder(orderId, reason = '') {
    loading.value = true
    error.value = null

    try {
      const params = reason ? { reason } : {}
      const response = await api.put(`/orders/${orderId}/dispute`, null, { params })

      const index = orders.value.findIndex(o => o.id === orderId)
      if (index !== -1) {
        orders.value[index] = response.data
      }

      if (currentOrder.value?.id === orderId) {
        currentOrder.value = response.data
      }

      return { success: true, data: response.data }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message }
    } finally {
      loading.value = false
    }
  }

  async function cancelOrder(orderId) {
    loading.value = true
    error.value = null

    try {
      const response = await api.put(`/orders/${orderId}/cancel`)

      // Update order in list
      const index = orders.value.findIndex(o => o.id === orderId)
      if (index !== -1) {
        orders.value[index] = response.data
      }

      if (currentOrder.value?.id === orderId) {
        currentOrder.value = response.data
      }

      return { success: true, data: response.data }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message }
    } finally {
      loading.value = false
    }
  }

  // ── 取消协商（双方直接同意/拒绝，无管理员裁决）───────────────────
  // 请求序号 + 独立 loading：详情页每次加载都会拉，不能用全局 loading
  // （会把协商弹窗连同骨架屏一起卸载）。
  async function fetchCancelRequests(orderId) {
    const requestSeq = ++cancelRequestsRequestSeq
    cancelRequestsLoading.value = true
    error.value = null
    try {
      const response = await api.get(`/orders/${orderId}/cancel-requests`)
      if (requestSeq !== cancelRequestsRequestSeq) {
        return { success: true, stale: true, data: [] }
      }
      const items = response.data?.items ?? []
      cancelRequests.value = items
      cancelRequestsOrderId.value = Number(orderId)
      return { success: true, data: items }
    } catch (err) {
      if (requestSeq !== cancelRequestsRequestSeq) {
        return { success: false, stale: true, error: err.message }
      }
      error.value = err.message
      return { success: false, error: err.message }
    } finally {
      if (requestSeq === cancelRequestsRequestSeq) {
        cancelRequestsLoading.value = false
      }
    }
  }

  // 发起取消协商：payload { claim_id, reason, compensation_amount }
  // 发单员必须选 claim_id；打手只能为自己的名额提交。
  async function createCancelRequest(orderId, payload) {
    error.value = null
    try {
      const response = await api.post(`/orders/${orderId}/cancel-requests`, payload)
      return { success: true, data: response.data }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message }
    }
  }

  // 处理取消协商：payload { action: 'approve'|'reject', decision_reason? }
  // 仅收件方可操作；approve 会取消该名额并按约定金额划转资金。
  async function decideCancelRequest(orderId, requestId, payload) {
    error.value = null
    try {
      const response = await api.post(
        `/orders/${orderId}/cancel-requests/${requestId}/decision`,
        payload,
      )
      const updated = response.data
      const index = cancelRequests.value.findIndex(
        (item) => Number(item.id) === Number(requestId),
      )
      // 空值兜底：后端偶发返回空体（null/undefined）时不改动列表，
      // 否则会把 null 插进协商记录，页面读 request.status 直接崩。
      if (index !== -1 && updated != null) {
        cancelRequests.value.splice(index, 1, updated)
      }
      return { success: true, data: updated }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message }
    }
  }

  async function payOrder(orderId) {
    error.value = null

    try {
      const response = await api.put(`/orders/${orderId}/pay`)

      const index = orders.value.findIndex(o => o.id === orderId)
      if (index !== -1) {
        orders.value[index] = response.data
      }

      if (currentOrder.value?.id === orderId) {
        currentOrder.value = response.data
      }

      return { success: true, data: response.data }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message }
    }
  }

  async function refundOrder(orderId) {
    error.value = null

    try {
      const response = await api.put(`/orders/${orderId}/refund`)

      const index = orders.value.findIndex(o => o.id === orderId)
      if (index !== -1) {
        orders.value[index] = response.data
      }

      if (currentOrder.value?.id === orderId) {
        currentOrder.value = response.data
      }

      return { success: true, data: response.data }
    } catch (err) {
      error.value = err.message
      return { success: false, error: err.message }
    }
  }

  function setFilters(newFilters) {
    filters.value = { ...filters.value, ...newFilters }
  }

  function setPage(page) {
    // 不要原地改 pagination.value.page：列表快照的 pagination 和当前
    // pagination 曾共享同一个对象，原地改页码会把另一页缓存里的页码也改掉。
    // 之后翻回该页时，activateOrdersCache 会按被污染的缓存页码重建请求，
    // 出现「点上一页却仍请求第 2 页、页码停在 2」的翻页失效。
    const next = {
      ...paginationByContext.value[ordersContext.value],
      page,
    }
    pagination.value = next
    paginationByContext.value[ordersContext.value] = next
  }

  function clearAnalysisResult() {
    analysisResult.value = null
  }

  function clearCurrentOrder() {
    orderDetailRequestSeq += 1
    currentOrder.value = null
    claimsRequestSeq += 1
    claims.value = []
    claimsOrderId.value = null
    claimsLoading.value = false
    cancelRequestsRequestSeq += 1
    cancelRequests.value = []
    cancelRequestsOrderId.value = null
    cancelRequestsLoading.value = false
  }

  function clearError() {
    error.value = null
  }

  return {
    // State
    orders,
    ordersContext,
    ordersByContext,
    ordersLoadedByContext,
    currentOrder,
    analysisResult,
    loading,
    analyzing,
    error,
    pagination,
    filters,
    claims,
    claimsOrderId,
    claimsLoading,
    myClaims,
    myClaimsLoading,
    myClaimsError,
    myClaimsPagination,
    cancelRequests,
    cancelRequestsOrderId,
    cancelRequestsLoading,
    hallDigest,
    hallStats,
    hallSortMode,
    // Getters
    hasOrders,
    pendingOrders,
    lockedOrders,
    deliveredOrders,
    completedOrders,
    // Actions
    analyzeRequirement,
    createOrder,
    fetchOrders,
    fetchHallDigest,
    setHallDigest,
    setHallStats,
    setHallSortMode,
    setOrdersContext,
    hasOrdersForContext,
    refreshOrdersContext,
    fetchOrder,
    primeOrderDetail,
    editOrder,
    fetchClaims,
    fetchMyClaims,
    hasMyClaimsCache,
    fetchDesignationCandidates,
    reviewClaim,
    acceptOrder,
    applyOrderStateChange,
    applyNewOrderCard,
    deliverOrder,
    uploadDeliverAttachment,
    deleteDeliverAttachment,
    confirmOrder,
    disputeOrder,
    cancelOrder,
    fetchCancelRequests,
    createCancelRequest,
    decideCancelRequest,
    payOrder,
    refundOrder,
    setFilters,
    setPage,
    clearAnalysisResult,
    clearCurrentOrder,
    clearError,
  }
})

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import BoosterTagBadge from '@/components/BoosterTagBadge.vue'
import PasswordConfirmModal from '@/components/PasswordConfirmModal.vue'
import ProfileServiceGrid from '@/components/profile/ProfileServiceGrid.vue'
import WechatQrModal from '@/components/WechatQrModal.vue'
import { useAuthStore } from '@/stores/auth'
import { useBoosterTagsStore } from '@/stores/boosterTags'
import { useSiteStore } from '@/stores/site'
import { useWalletStore } from '@/stores/wallet'
import { formatDateTime, formatPrice } from '@/utils/display'
import { getUserRoleMeta } from '@/utils/order'
import { shouldRedirectWechatOnMobile, wechatErrorText } from '@/utils/wechat'

const route = useRoute()
const router = useRouter()

const authStore = useAuthStore()
const walletStore = useWalletStore()
const boosterTagsStore = useBoosterTagsStore()
// 客服 / 社群二维码由后台「站点管理」上传，走公开站点设置下发（无需签名）。
const siteStore = useSiteStore()

const user = computed(() => authStore.user)
const roleMeta = computed(() => getUserRoleMeta(user.value?.role || 'USER'))
const avatarText = computed(() => user.value?.username?.slice(0, 1)?.toUpperCase() || 'U')
// 保证金余额：管理员接口返回 403，仅普通用户拉取，失败静默（不阻断个人中心）
const depositBalance = computed(() => walletStore.depositOverview?.deposit_balance ?? 0)
const depositTierLabel = computed(() => {
  const threshold = walletStore.depositOverview?.current_threshold
  return threshold == null ? '暂未形成档位' : `≥ ${formatPrice(threshold)} 档`
})
const passwordValidation = computed(() => {
  const newPassword = passwordForm.value.newPassword
  const confirmPassword = passwordForm.value.confirmPassword
  const newPasswordIssues = []

  if (newPassword.length < 8) newPasswordIssues.push('至少 8 位')
  if (!/[A-Z]/.test(newPassword)) newPasswordIssues.push('包含大写字母')
  if (!/\d/.test(newPassword)) newPasswordIssues.push('包含数字')

  return {
    newPasswordIssues,
    confirmMismatch: Boolean(confirmPassword) && newPassword !== confirmPassword,
    currentMissing: passwordForm.value.currentPassword.trim() === '',
  }
})

const canSubmitPassword = computed(() => {
  return (
    !passwordValidation.value.currentMissing &&
    passwordValidation.value.newPasswordIssues.length === 0 &&
    passwordForm.value.confirmPassword !== '' &&
    !passwordValidation.value.confirmMismatch
  )
})

const profileForm = ref({ username: '', phone: '', bio: '' })
const passwordForm = ref({ currentPassword: '', newPassword: '', confirmPassword: '' })
const profileMessage = ref({ type: '', text: '' })
const passwordMessage = ref({ type: '', text: '' })
const savingProfile = ref(false)
const changingPassword = ref(false)

// 收纳式服务：默认全部收起，同一时间最多展开一个表单面板。
const activeService = ref(null)
const servicePanel = ref(null)
const SERVICE_TITLES = {
  profile: '资料',
  password: '账号安全',
  wechat: '账号绑定',
  tag: '打手标签',
  service: '客服',
  community: '社群',
}
const activeServiceTitle = computed(() => SERVICE_TITLES[activeService.value] || '')

// 打手标签：一个用户最多绑定一个；不绑定不阻断接单。
const selectedBoosterTagId = ref('')
const boosterTagMessage = ref({ type: '', text: '' })
const savingBoosterTag = ref(false)

// 微信绑定：状态卡按接口返回 enabled/bound 展示；关闭总开关后仍允许已绑定
// 用户查看状态并解除绑定，但不再出现新的绑定入口。
const wechatBinding = ref(null)
const wechatBindingError = ref('')
const wechatMessage = ref({ type: '', text: '' })
const bindPasswordVisible = ref(false)
const bindPasswordLoading = ref(false)
const bindPasswordError = ref('')
const bindQrVisible = ref(false)
const bindQrConfig = ref(null)
const unbindPasswordVisible = ref(false)
const unbindPasswordLoading = ref(false)
const unbindPasswordError = ref('')

const wechatAvatarText = computed(() => (wechatBinding.value?.nickname || '微').slice(0, 1).toUpperCase())

const showWechatCard = computed(() => {
  if (wechatBinding.value) {
    return wechatBinding.value.bound
      || wechatBinding.value.enabled
      || Boolean(wechatMessage.value.text)
  }
  return Boolean(wechatBindingError.value || wechatMessage.value.text)
})

const maskedPhone = computed(() => {
  const phone = String(user.value?.phone || '').trim()
  if (!phone) return ''
  if (phone.length === 11) return `${phone.slice(0, 3)}****${phone.slice(7)}`
  if (phone.length > 6) return `${phone.slice(0, 3)}****${phone.slice(-2)}`
  return phone
})

const profileServiceSummary = computed(() => {
  const name = user.value?.username || '未填写'
  return maskedPhone.value ? `${name} · ${maskedPhone.value}` : `${name} · 未填写手机号`
})

const wechatServiceSummary = computed(() => {
  if (wechatBindingError.value && !wechatBinding.value) return '状态加载失败'
  if (!wechatBinding.value) return '状态加载中'
  if (wechatBinding.value.bound) return `已绑定 ${wechatBinding.value.nickname || '微信用户'}`
  if (!wechatBinding.value.enabled) return '功能未开启'
  return '未绑定'
})

const boosterTagServiceSummary = computed(() => {
  const tag = boosterTagsStore.myTag
  if (!tag) return '未绑定（可选）'
  return tag.group_name ? `${tag.name} · ${tag.group_name}` : tag.name
})

const profileServices = computed(() => {
  const items = [
    {
      key: 'profile',
      title: '资料',
      summary: profileServiceSummary.value,
      icon: 'profile',
      kind: 'panel',
      tone: 'bg-primary-soft text-primary',
    },
    {
      key: 'password',
      title: '账号安全',
      summary: '密码已设置',
      icon: 'lock',
      kind: 'panel',
      tone: 'bg-success-soft text-success',
    },
    {
      key: 'service',
      title: '客服',
      summary: '扫码添加微信客服',
      icon: 'service',
      kind: 'panel',
      tone: 'bg-success-soft text-success',
    },
    {
      key: 'community',
      title: '社群',
      summary: '扫码加入官方社群',
      icon: 'community',
      kind: 'panel',
      tone: 'bg-info-soft text-info',
    },
  ]

  if (showWechatCard.value) {
    items.push({
      key: 'wechat',
      title: '微信绑定',
      summary: wechatServiceSummary.value,
      icon: 'wechat',
      kind: 'panel',
      tone: 'bg-info-soft text-info',
    })
  }

  if (user.value && user.value.role !== 'ADMIN') {
    items.push({
      key: 'tag',
      title: '打手标签',
      summary: boosterTagServiceSummary.value,
      icon: 'tag',
      kind: 'panel',
      tone: 'bg-warning-soft text-warning',
    })
  }

  if (user.value && user.value.role !== 'ADMIN') {
    items.push({
      key: 'analytics',
      title: '我的发单数据',
      summary: '发单统计、状态与历史',
      icon: 'analytics',
      kind: 'link',
      to: { name: 'my-order-analytics' },
      tone: 'bg-primary-soft text-primary',
    })
  }

  if (authStore.canPublish) {
    items.push({
      key: 'blacklist',
      title: '黑名单',
      summary: '管理已拉黑用户',
      icon: 'blacklist',
      kind: 'link',
      to: { name: 'blacklist' },
      tone: 'bg-danger-soft text-danger',
    })
  }

  items.push({
    key: 'settings',
    title: '设置',
    summary: '通知、隐私与偏好',
    icon: 'settings',
    kind: 'link',
    to: { name: 'settings' },
    tone: 'bg-surface-3 text-ink-2',
  })

  if (user.value?.role === 'ADMIN') {
    items.push({
      key: 'admin',
      title: '管理后台',
      summary: '平台运营与用户管理',
      icon: 'admin',
      kind: 'link',
      to: { name: 'admin' },
      tone: 'bg-primary-soft text-primary',
    })
  }

  return items
})

watch(showWechatCard, (visible) => {
  // 微信状态从“可展示”变为不可展示（例如关闭总开关后解绑）时，收起已打开的面板。
  if (!visible && activeService.value === 'wechat') activeService.value = null
})

// 公开标签按 group_name 分组；空分组归入「未分组」，保持后端排序。
const boosterTagGroups = computed(() => {
  const groups = new Map()
  for (const tag of boosterTagsStore.publicTags) {
    const groupName = (tag.group_name || '').trim() || '未分组'
    if (!groups.has(groupName)) groups.set(groupName, [])
    groups.get(groupName).push(tag)
  }
  return [...groups.entries()].map(([name, tags]) => ({ name, tags }))
})

watch(
  () => boosterTagsStore.myTag,
  (tag) => {
    selectedBoosterTagId.value = tag?.id != null ? String(tag.id) : ''
  },
  // 首次进入时 store 可能已缓存 myTag（例如从其它页面返回），立即同步一次，
  // 否则下拉框会错误地停在「不绑定」，与上方「当前标签」不一致。
  { immediate: true },
)

async function loadBoosterTags() {
  boosterTagMessage.value = { type: '', text: '' }
  const [publicResult, mineResult] = await Promise.all([
    boosterTagsStore.fetchPublicTags(),
    boosterTagsStore.fetchMyTag(),
  ])
  const error = publicResult.error || mineResult.error
  if (error) {
    boosterTagMessage.value = { type: 'error', text: error }
  }
}

async function saveBoosterTag() {
  boosterTagMessage.value = { type: '', text: '' }
  savingBoosterTag.value = true
  const tagId = selectedBoosterTagId.value === '' ? null : Number(selectedBoosterTagId.value)
  const result = await boosterTagsStore.saveMyTag(tagId)
  if (result.success) {
    // 以服务端最新绑定为准（防止并发修改或后端归一化差异）。
    await boosterTagsStore.fetchMyTag()
    boosterTagMessage.value = {
      type: 'success',
      text: tagId == null ? '已清除打手标签' : '打手标签已保存',
    }
  } else {
    boosterTagMessage.value = { type: 'error', text: result.error || '标签保存失败，请稍后重试' }
  }
  savingBoosterTag.value = false
}

async function clearBoosterTag() {
  selectedBoosterTagId.value = ''
  await saveBoosterTag()
}

function messageClass(type) {
  if (type === 'success') return 'message-success'
  if (type === 'error') return 'message-error'
  return 'message-info'
}

function handleServiceSelect(item) {
  if (!item) return
  if (item.kind === 'link') {
    if (item.to) router.push(item.to)
    return
  }
  if (activeService.value === item.key) {
    activeService.value = null
    return
  }
  activeService.value = item.key
  nextTick(() => {
    servicePanel.value?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  })
}

function closeServicePanel() {
  activeService.value = null
}

function handleServiceKeydown(event) {
  if (event.key !== 'Escape' || !activeService.value) return
  // 密码/扫码弹窗自己处理 Esc，不能把它们打开时把下面的服务面板也收掉。
  if (bindPasswordVisible.value || unbindPasswordVisible.value || bindQrVisible.value) return
  activeService.value = null
}

function consumeWechatQuery() {
  let message = null
  if (route.query.wechat === 'bound') {
    message = { type: 'success', text: '微信绑定成功，之后可使用微信扫码登录。' }
  } else if (typeof route.query.wechat_error === 'string' && route.query.wechat_error) {
    message = { type: 'error', text: wechatErrorText(route.query.wechat_error) }
  }
  if (!message) return

  wechatMessage.value = message
  // 从微信回调回来时直接展开绑定面板，用户才能看到成功/失败原因。
  activeService.value = 'wechat'
  const query = { ...route.query }
  delete query.wechat
  delete query.wechat_error
  // 清掉回调参数，避免刷新页面时重复展示同一条提示。
  router.replace({ path: route.path, query })
}

async function loadWechatBinding() {
  wechatBindingError.value = ''
  const result = await authStore.fetchWechatBinding()
  if (result.success) {
    wechatBinding.value = result
  } else {
    wechatBinding.value = null
    wechatBindingError.value = result.error || '微信绑定状态加载失败'
  }
}

function openBindWechat() {
  if (!wechatBinding.value?.enabled) {
    wechatMessage.value = { type: 'error', text: '微信登录功能未开启，暂时无法绑定。' }
    return
  }
  bindPasswordError.value = ''
  bindPasswordVisible.value = true
}

async function confirmBindWechat(password) {
  bindPasswordError.value = ''
  bindPasswordLoading.value = true
  try {
    const result = await authStore.wechatBindAuthorize(password, '/profile')
    if (!result.success) {
      bindPasswordError.value = wechatErrorText(result.code, result.error)
      return
    }
    if (!result.data?.authorize_url) {
      bindPasswordError.value = '微信绑定暂不可用，请稍后重试。'
      return
    }
    bindPasswordVisible.value = false
    if (shouldRedirectWechatOnMobile()) {
      window.location.href = result.data.authorize_url
      return
    }
    bindQrConfig.value = result.data
    bindQrVisible.value = true
  } finally {
    bindPasswordLoading.value = false
  }
}

function openUnbindWechat() {
  unbindPasswordError.value = ''
  unbindPasswordVisible.value = true
}

async function confirmUnbindWechat(password) {
  unbindPasswordError.value = ''
  unbindPasswordLoading.value = true
  try {
    const result = await authStore.wechatUnbind(password)
    if (!result.success) {
      unbindPasswordError.value = wechatErrorText(result.code, result.error)
      return
    }
    unbindPasswordVisible.value = false
    wechatMessage.value = { type: 'success', text: result.message || '已解除微信绑定。' }
    await loadWechatBinding()
  } finally {
    unbindPasswordLoading.value = false
  }
}

function resetProfileForm() {
  profileForm.value = {
    username: user.value?.username || '',
    phone: user.value?.phone || '',
    bio: user.value?.bio || '',
  }
}

// 用户名改名冷却：90 天（三个月）仅可自助修改一次；管理员后台不受限
const USERNAME_COOLDOWN_DAYS = 90

const usernameCooldownDaysLeft = computed(() => {
  const changedAt = user.value?.username_changed_at
  if (!changedAt) return 0
  const iso = String(changedAt)
  const changed = new Date(iso.endsWith('Z') ? iso : `${iso}Z`)
  if (Number.isNaN(changed.getTime())) return 0
  const remainingMs = changed.getTime() + USERNAME_COOLDOWN_DAYS * 86400000 - Date.now()
  return remainingMs > 0 ? Math.ceil(remainingMs / 86400000) : 0
})

async function updateProfile() {
  profileMessage.value = { type: '', text: '' }
  savingProfile.value = true
  const result = await authStore.updateProfile(profileForm.value)
  profileMessage.value = result.success
    ? { type: 'success', text: '已保存' }
    : { type: 'error', text: result.error }
  savingProfile.value = false
}

async function handleLogout() {
  authStore.logout()
  router.push({ name: 'login' })
}

async function changePassword() {
  passwordMessage.value = { type: '', text: '' }
  if (!canSubmitPassword.value) {
    passwordMessage.value = { type: 'error', text: '请检查密码' }
    return
  }

  changingPassword.value = true
  const result = await authStore.changePassword(passwordForm.value.currentPassword, passwordForm.value.newPassword)
  if (result.success) {
    passwordMessage.value = { type: 'success', text: '密码已更新，其他设备的登录状态已失效' }
    passwordForm.value = { currentPassword: '', newPassword: '', confirmPassword: '' }
  } else {
    passwordMessage.value = { type: 'error', text: result.error }
  }
  changingPassword.value = false
}

onMounted(async () => {
  resetProfileForm()
  consumeWechatQuery()
  loadWechatBinding()
  // 客服/社群二维码来自公开站点设置：已拉取过则直接命中缓存，不会重复请求
  siteStore.fetchSettings()
  // 可用余额仅作展示，获取失败静默跳过
  walletStore.fetchWallet()
  if (user.value?.role !== 'ADMIN') {
    walletStore.fetchDepositOverview()
    loadBoosterTags()
  }
  document.addEventListener('keydown', handleServiceKeydown)
})

onBeforeUnmount(() => {
  document.removeEventListener('keydown', handleServiceKeydown)
})
</script>

<template>
  <div class="page-shell space-y-4 sm:space-y-5">
    <section class="hero-panel p-4 sm:p-5">
      <div class="flex items-start justify-between gap-3">
        <div class="flex min-w-0 items-center gap-3.5">
          <div class="flex h-12 w-12 shrink-0 items-center justify-center rounded-tile border border-line-1 bg-primary-soft text-xl font-semibold text-primary sm:h-14 sm:w-14">
            {{ avatarText }}
          </div>
          <div class="min-w-0">
            <div class="flex flex-wrap items-center gap-2">
              <p class="eyebrow">我的</p>
              <span :class="roleMeta.badgeClass">{{ roleMeta.label }}</span>
            </div>
            <h1 class="mt-1 truncate text-lg font-semibold leading-tight text-ink-1 sm:text-xl">{{ user?.username || '个人中心' }}</h1>
            <p class="mt-0.5 truncate text-xs text-ink-2">{{ user?.email }}</p>
          </div>
        </div>

        <button type="button" class="btn-ghost min-h-[40px] shrink-0 !px-3" @click="handleLogout">退出登录</button>
      </div>

      <!-- 三个数据压成一行小卡片，保持账户概览在首屏可见 -->
      <div class="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-3 sm:gap-2.5">
        <article class="stat-card min-w-0 p-3">
          <p class="truncate text-[11px] font-medium text-ink-3">可用余额</p>
          <p class="mt-1 truncate text-lg font-semibold leading-6 tabular-nums text-ink-1">{{ formatPrice(walletStore.wallet?.available_balance ?? 0) }}</p>
        </article>
        <router-link
          :to="{ name: 'deposit' }"
          class="stat-card group block min-w-0 border-primary/40 bg-primary-soft p-3 transition-colors duration-base hover:border-primary"
          aria-label="查看保证金权益"
        >
          <div class="flex items-center justify-between gap-1.5">
            <p class="truncate text-[11px] font-medium text-primary">保证金权益</p>
            <span class="shrink-0 text-sm text-primary transition-transform duration-base group-hover:translate-x-0.5" aria-hidden="true">→</span>
          </div>
          <p class="mt-1 truncate text-lg font-semibold leading-6 tabular-nums text-ink-1">{{ formatPrice(depositBalance) }}</p>
          <p class="mt-0.5 truncate text-[11px] text-ink-2">
            {{ depositTierLabel }}<span class="hidden sm:inline"> · 点击查看权益</span>
          </p>
        </router-link>
        <article class="stat-card col-span-2 flex min-w-0 items-center justify-between gap-3 p-3 sm:col-span-1">
          <p class="truncate text-[11px] font-medium text-ink-3">账号状态</p>
          <p class="truncate text-lg font-semibold leading-6 text-ink-1">{{ user?.is_active ? '正常' : '停用' }}</p>
        </article>
      </div>
    </section>

    <!-- 收纳式服务：默认只显示入口和状态摘要，点击才展开对应表单 -->
    <section class="surface-card p-4 sm:p-5" aria-labelledby="profile-services-title">
      <header class="flex items-end justify-between gap-3">
        <div>
          <p class="eyebrow">账户工具</p>
          <h2 id="profile-services-title" class="mt-1 text-lg font-semibold text-ink-1 sm:text-xl">我的服务</h2>
          <p class="mt-0.5 text-xs text-ink-3">常用账户能力与平台工具，点击查看详情</p>
        </div>
        <span class="shrink-0 text-xs text-ink-3">{{ profileServices.length }} 项</span>
      </header>

      <div class="mt-3">
        <ProfileServiceGrid
          :items="profileServices"
          :active-key="activeService || ''"
          @select="handleServiceSelect"
        />
      </div>

      <div
        v-if="activeService"
        id="profile-service-panel"
        ref="servicePanel"
        class="mt-4 scroll-mt-24 rounded-tile border border-line-1 bg-surface-2 p-4 sm:p-5"
        role="region"
        :aria-label="activeServiceTitle"
      >
        <div class="mb-3 flex items-center justify-between gap-3">
          <h3 class="text-lg font-semibold text-ink-1">{{ activeServiceTitle }}</h3>
          <button type="button" class="btn-ghost min-h-[40px] !px-3" @click="closeServicePanel">收起</button>
        </div>

        <template v-if="activeService === 'profile'">
          <div v-if="profileMessage.text" class="mb-3" :class="messageClass(profileMessage.type)">{{ profileMessage.text }}</div>

          <form class="grid gap-4 lg:grid-cols-2 lg:items-start" @submit.prevent="updateProfile">
            <div class="space-y-3">
              <div>
                <label class="label" for="profile-username">昵称</label>
                <input
                  id="profile-username"
                  v-model="profileForm.username"
                  type="text"
                  class="input"
                  :disabled="usernameCooldownDaysLeft > 0"
                />
                <p v-if="usernameCooldownDaysLeft > 0" class="mt-1 text-xs text-warning">
                  用户名每 90 天仅可修改一次，还需等待约 {{ usernameCooldownDaysLeft }} 天（如有需要可联系管理员修改）
                </p>
                <p v-else class="mt-1 text-xs text-ink-3">用户名每 90 天仅可修改一次，请谨慎修改</p>
              </div>
              <div>
                <label class="label" for="profile-phone">手机号</label>
                <input id="profile-phone" v-model="profileForm.phone" type="text" class="input" />
              </div>
            </div>
            <div class="flex flex-col gap-3">
              <div>
                <label class="label" for="profile-bio">简介</label>
                <textarea id="profile-bio" v-model="profileForm.bio" rows="4" class="input resize-none"></textarea>
              </div>
              <button class="btn-primary mt-auto min-h-[44px] w-full sm:w-auto sm:min-w-[160px]" :disabled="savingProfile">{{ savingProfile ? '保存中...' : '保存' }}</button>
            </div>
          </form>
        </template>

        <template v-else-if="activeService === 'password'">
          <div v-if="passwordMessage.text" class="mb-3" :class="messageClass(passwordMessage.type)">{{ passwordMessage.text }}</div>

          <form class="grid gap-4 lg:grid-cols-2 lg:items-start" @submit.prevent="changePassword">
            <div>
              <label class="label" for="current-password">当前密码</label>
              <input id="current-password" v-model="passwordForm.currentPassword" type="password" class="input" />
              <p v-if="passwordValidation.currentMissing && (passwordForm.newPassword || passwordForm.confirmPassword)" class="mt-1 text-xs text-danger">请输入当前密码</p>
              <p class="mt-2 text-xs leading-5 text-ink-3">修改后其他设备的登录状态会失效。</p>
            </div>
            <div class="space-y-3">
              <div>
                <label class="label" for="new-password">新密码</label>
                <input
                  id="new-password"
                  v-model="passwordForm.newPassword"
                  type="password"
                  class="input"
                  :class="{ 'input-error': passwordForm.newPassword && passwordValidation.newPasswordIssues.length }"
                />
                <p v-if="passwordForm.newPassword && passwordValidation.newPasswordIssues.length" class="mt-1 text-xs text-danger">
                  新密码还需要：{{ passwordValidation.newPasswordIssues.join('、') }}
                </p>
                <p v-else class="mt-1 text-xs text-ink-3">至少 8 位，包含大写字母和数字</p>
              </div>
              <div>
                <label class="label" for="confirm-new-password">确认</label>
                <input
                  id="confirm-new-password"
                  v-model="passwordForm.confirmPassword"
                  type="password"
                  class="input"
                  :class="{ 'input-error': passwordValidation.confirmMismatch }"
                />
                <p v-if="passwordValidation.confirmMismatch" class="mt-1 text-xs text-danger">两次输入的密码不一致</p>
              </div>
              <button class="btn-secondary min-h-[44px] w-full" :disabled="changingPassword || !canSubmitPassword">{{ changingPassword ? '提交中...' : '更新密码' }}</button>
            </div>
          </form>
        </template>

        <template v-else-if="activeService === 'wechat'">
          <div v-if="wechatMessage.text" class="mb-3" :class="messageClass(wechatMessage.type)">
            {{ wechatMessage.text }}
          </div>

          <div v-if="wechatBindingError && !wechatBinding" class="space-y-2.5">
            <div class="message-error">{{ wechatBindingError }}</div>
            <button type="button" class="btn-secondary min-h-[40px] !px-4" @click="loadWechatBinding">重试</button>
          </div>

          <template v-else-if="wechatBinding">
            <div class="grid gap-3 lg:grid-cols-[minmax(0,1.05fr)_minmax(0,0.95fr)] lg:items-start">
              <div v-if="wechatBinding.bound" class="info-tile p-4">
                <p class="info-tile__label">已绑定微信</p>
                <div class="mt-2 flex items-center gap-2.5">
                  <img
                    v-if="wechatBinding.avatar_url"
                    :src="wechatBinding.avatar_url"
                    alt="微信头像"
                    class="h-10 w-10 rounded-full object-cover"
                  />
                  <div v-else class="flex h-10 w-10 items-center justify-center rounded-full bg-primary-soft text-base font-semibold text-primary">
                    {{ wechatAvatarText }}
                  </div>
                  <div class="min-w-0">
                    <p class="truncate text-sm font-semibold text-ink-1">{{ wechatBinding.nickname || '微信用户' }}</p>
                    <span class="mt-0.5 inline-flex rounded-full bg-success-soft px-2 py-0.5 text-[11px] font-medium text-success">已绑定</span>
                  </div>
                </div>
                <dl class="mt-3 grid gap-1.5 text-xs text-ink-3 sm:grid-cols-2">
                  <div>
                    <dt>绑定时间</dt>
                    <dd class="mt-0.5 text-ink-2">{{ formatDateTime(wechatBinding.bound_at) }}</dd>
                  </div>
                  <div v-if="wechatBinding.last_login_at">
                    <dt>最近微信登录</dt>
                    <dd class="mt-0.5 text-ink-2">{{ formatDateTime(wechatBinding.last_login_at) }}</dd>
                  </div>
                </dl>
              </div>

              <div v-else class="info-tile p-4">
                <p class="info-tile__label">微信</p>
                <p class="mt-1.5 text-xs leading-5 text-ink-2">
                  尚未绑定微信。绑定后可在登录页使用微信扫码登录。
                </p>
              </div>

              <div class="space-y-2.5 rounded-tile border border-line-1 bg-surface p-4">
                <p class="text-sm font-semibold text-ink-1">
                  {{ wechatBinding.bound ? '微信登录已关联' : '绑定微信' }}
                </p>
                <p class="text-xs leading-5 text-ink-2">
                  {{ wechatBinding.bound
                    ? '该微信可用于登录当前账号；解除后需重新绑定。'
                    : '绑定后可在登录页直接使用微信扫码登录。' }}
                </p>
                <p v-if="!wechatBinding.enabled" class="message-warning text-xs">
                  {{ wechatBinding.bound
                    ? '微信登录已关闭，可解除绑定；关闭期间无法使用微信登录。'
                    : '微信功能未开启。' }}
                </p>
                <div v-if="wechatBinding.enabled || wechatBinding.bound" class="flex flex-wrap items-center gap-2.5 pt-1">
                  <button
                    v-if="!wechatBinding.bound"
                    type="button"
                    class="btn-primary min-h-[40px] !px-4"
                    @click="openBindWechat"
                  >
                    绑定微信
                  </button>
                  <button
                    v-else
                    type="button"
                    class="btn-secondary min-h-[40px] !px-4 text-danger"
                    @click="openUnbindWechat"
                  >
                    解除绑定
                  </button>
                  <p class="text-xs leading-5 text-ink-3">
                    {{ wechatBinding.bound ? '绑定或解除前需要验证当前密码。' : '绑定前需要验证当前密码。' }}
                  </p>
                </div>
              </div>
            </div>
          </template>

          <p v-else class="text-sm text-ink-2">正在加载微信绑定状态...</p>
        </template>

        <template v-else-if="activeService === 'tag'">
          <div class="grid gap-4 lg:grid-cols-[minmax(0,320px)_minmax(0,1fr)] lg:items-start">
            <div>
              <p class="text-xs leading-5 text-ink-2">绑定一次即可，接单时展示给发单方；未绑定不影响接单。</p>

              <div v-if="boosterTagMessage.text" class="mt-3" :class="messageClass(boosterTagMessage.type)">{{ boosterTagMessage.text }}</div>

              <div class="info-tile mt-3 p-4">
                <p class="info-tile__label">当前标签</p>
                <div class="mt-1.5 flex flex-wrap items-center gap-2">
                  <BoosterTagBadge v-if="boosterTagsStore.myTag" :tag="boosterTagsStore.myTag" />
                  <span v-else class="text-sm text-ink-3">未绑定标签（可选）</span>
                  <span v-if="boosterTagsStore.myTag?.group_name" class="text-xs text-ink-3">{{ boosterTagsStore.myTag.group_name }}</span>
                </div>
              </div>
            </div>

            <form class="space-y-3" @submit.prevent="saveBoosterTag">
              <div>
                <label class="label" for="profile-booster-tag">选择标签</label>
                <select
                  id="profile-booster-tag"
                  v-model="selectedBoosterTagId"
                  class="input"
                  :disabled="savingBoosterTag || boosterTagsStore.loading"
                >
                  <option value="">不绑定</option>
                  <optgroup v-for="group in boosterTagGroups" :key="group.name" :label="group.name">
                    <option v-for="tag in group.tags" :key="tag.id" :value="String(tag.id)">{{ tag.name }}</option>
                  </optgroup>
                </select>
                <p v-if="boosterTagsStore.loading" class="helper-text">标签加载中...</p>
                <p v-else-if="!boosterTagsStore.publicTags.length" class="helper-text">暂无可选标签，请联系管理员创建。</p>
              </div>
              <div class="flex flex-wrap gap-2.5">
                <button type="submit" class="btn-primary min-h-[40px] !px-4" :disabled="savingBoosterTag || boosterTagsStore.loading">
                  {{ savingBoosterTag ? '保存中...' : '保存标签' }}
                </button>
                <button
                  type="button"
                  class="btn-secondary min-h-[40px] !px-4"
                  :disabled="savingBoosterTag || !boosterTagsStore.myTag"
                  @click="clearBoosterTag"
                >
                  清除标签
                </button>
              </div>
            </form>
          </div>
        </template>

        <!-- 客服二维码：后台「站点管理」上传，未配置时展示空状态 -->
        <template v-else-if="activeService === 'service'">
          <div v-if="siteStore.settings.customer_service_qr_url" class="text-center">
            <img
              :src="siteStore.settings.customer_service_qr_url"
              alt="客服二维码"
              class="mx-auto w-48 max-w-full rounded-tile border border-line-1"
            />
            <p class="mt-3 text-sm text-ink-2">使用微信扫码添加客服</p>
          </div>
          <div v-else class="empty-panel">
            <p class="empty-state__copy">二维码未配置</p>
            <p class="mt-1 text-xs text-ink-3">管理员上传后即可在此扫码联系客服。</p>
          </div>
        </template>

        <!-- 社群二维码：后台「站点管理」上传，未配置时展示空状态 -->
        <template v-else-if="activeService === 'community'">
          <div v-if="siteStore.settings.community_qr_url" class="text-center">
            <img
              :src="siteStore.settings.community_qr_url"
              alt="社群二维码"
              class="mx-auto w-48 max-w-full rounded-tile border border-line-1"
            />
            <p class="mt-3 text-sm text-ink-2">使用微信扫码加入官方社群</p>
          </div>
          <div v-else class="empty-panel">
            <p class="empty-state__copy">二维码未配置</p>
            <p class="mt-1 text-xs text-ink-3">管理员上传后即可在此扫码加入官方社群。</p>
          </div>
        </template>
      </div>
    </section>

    <PasswordConfirmModal
      :visible="bindPasswordVisible"
      title="绑定微信"
      description="为保护账号安全，请先输入当前密码"
      confirm-text="继续绑定"
      :loading="bindPasswordLoading"
      :error="bindPasswordError"
      @confirm="confirmBindWechat"
      @close="bindPasswordVisible = false"
    />

    <WechatQrModal
      :visible="bindQrVisible"
      :config="bindQrConfig"
      title="绑定微信"
      @close="bindQrVisible = false"
    />

    <PasswordConfirmModal
      :visible="unbindPasswordVisible"
      title="解除微信绑定"
      description="解除后该微信将无法登录当前账号"
      confirm-text="解除绑定"
      :loading="unbindPasswordLoading"
      :error="unbindPasswordError"
      @confirm="confirmUnbindWechat"
      @close="unbindPasswordVisible = false"
    />
  </div>
</template>

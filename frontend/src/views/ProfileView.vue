<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import BoosterTagBadge from '@/components/BoosterTagBadge.vue'
import PasswordConfirmModal from '@/components/PasswordConfirmModal.vue'
import WechatQrModal from '@/components/WechatQrModal.vue'
import { useAuthStore } from '@/stores/auth'
import { useBoosterTagsStore } from '@/stores/boosterTags'
import { useWalletStore } from '@/stores/wallet'
import { formatDateTime, formatPrice } from '@/utils/display'
import { getUserRoleMeta } from '@/utils/order'
import { shouldRedirectWechatOnMobile, wechatErrorText } from '@/utils/wechat'

const route = useRoute()
const router = useRouter()

const authStore = useAuthStore()
const walletStore = useWalletStore()
const boosterTagsStore = useBoosterTagsStore()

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

function consumeWechatQuery() {
  let message = null
  if (route.query.wechat === 'bound') {
    message = { type: 'success', text: '微信绑定成功，之后可使用微信扫码登录。' }
  } else if (typeof route.query.wechat_error === 'string' && route.query.wechat_error) {
    message = { type: 'error', text: wechatErrorText(route.query.wechat_error) }
  }
  if (!message) return

  wechatMessage.value = message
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
  // 可用余额仅作展示，获取失败静默跳过
  walletStore.fetchWallet()
  if (user.value?.role !== 'ADMIN') {
    walletStore.fetchDepositOverview()
    loadBoosterTags()
  }
})
</script>

<template>
  <div class="page-shell space-y-4 sm:space-y-5">
    <!-- 单一根元素：App.vue 的 out-in 过渡要求页面组件只有一个根节点；
         模板顶层不能留裸注释（注释也会编译成根 vnode），否则会退化成
         Fragment，离开 /profile 后下一页会一直不可见。 -->
    <section class="hero-panel p-4 sm:p-5">
      <div class="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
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

        <!-- “我的”页快捷入口：个人发单数据和发单辅助功能 -->
        <nav class="profile-shortcuts lg:justify-end" aria-label="快捷入口">
          <router-link v-if="user && user.role !== 'ADMIN'" to="/my-order-analytics" class="btn-secondary min-h-[40px] !px-3.5">我的发单数据</router-link>
          <!-- 黑名单仅发单用户（管理员也算）可用，后端同样按权限 403 兜底 -->
          <router-link v-if="authStore.canPublish" to="/blacklist" class="btn-secondary min-h-[40px]">黑名单</router-link>
          <router-link v-if="user?.role === 'ADMIN'" to="/admin" class="btn-secondary min-h-[40px] !px-3.5">管理后台</router-link>
          <router-link to="/settings" class="btn-secondary min-h-[40px] !px-3.5">设置</router-link>
          <button type="button" class="btn-ghost min-h-[40px] !px-3" @click="handleLogout">退出登录</button>
        </nav>
      </div>

      <!-- 三个数据压成一行小卡片，避免顶部大面积留白 -->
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

    <!-- lg+ 双栏：主栏资料/密码，侧栏账号绑定/打手标签；无侧栏内容时主栏占满宽度 -->
    <div
      class="grid items-start gap-4"
      :class="showWechatCard || (user && user.role !== 'ADMIN') ? 'lg:grid-cols-[minmax(0,1.15fr)_minmax(0,0.85fr)]' : ''"
    >
      <section class="space-y-4">
        <article class="surface-card p-4 sm:p-5">
          <div class="flex items-center justify-between gap-3">
            <h2 class="text-lg font-semibold text-ink-1 sm:text-xl">资料</h2>
            <span class="text-xs text-ink-3">编辑</span>
          </div>

          <div v-if="profileMessage.text" class="mt-3" :class="messageClass(profileMessage.type)">{{ profileMessage.text }}</div>

          <form class="mt-4 space-y-3" @submit.prevent="updateProfile">
            <div class="grid gap-3 sm:grid-cols-2">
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
            <div>
              <label class="label" for="profile-bio">简介</label>
              <textarea id="profile-bio" v-model="profileForm.bio" rows="3" class="input resize-none"></textarea>
            </div>
            <button class="btn-primary min-h-[44px] w-full" :disabled="savingProfile">{{ savingProfile ? '保存中...' : '保存' }}</button>
          </form>
        </article>

        <article class="surface-card p-4 sm:p-5">
          <div class="flex items-center justify-between gap-3">
            <h2 class="text-lg font-semibold text-ink-1 sm:text-xl">密码</h2>
            <span class="text-xs text-ink-3">安全</span>
          </div>

          <div v-if="passwordMessage.text" class="mt-3" :class="messageClass(passwordMessage.type)">{{ passwordMessage.text }}</div>

          <form class="mt-4 space-y-3" @submit.prevent="changePassword">
            <div>
              <label class="label" for="current-password">当前密码</label>
              <input id="current-password" v-model="passwordForm.currentPassword" type="password" class="input" />
              <p v-if="passwordValidation.currentMissing && (passwordForm.newPassword || passwordForm.confirmPassword)" class="mt-1 text-xs text-danger">请输入当前密码</p>
            </div>
            <div class="grid gap-3 sm:grid-cols-2">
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
            </div>
            <button class="btn-secondary min-h-[44px] w-full" :disabled="changingPassword || !canSubmitPassword">{{ changingPassword ? '提交中...' : '更新密码' }}</button>
          </form>
        </article>
      </section>

      <aside v-if="showWechatCard || (user && user.role !== 'ADMIN')" class="space-y-4">
        <article v-if="showWechatCard" class="surface-card p-4 sm:p-5">
          <div class="flex items-center justify-between gap-3">
            <h2 class="text-lg font-semibold text-ink-1 sm:text-xl">账号绑定</h2>
            <span class="text-xs text-ink-3">微信</span>
          </div>

          <div v-if="wechatMessage.text" class="mt-3" :class="messageClass(wechatMessage.type)">
            {{ wechatMessage.text }}
          </div>

          <div v-if="wechatBindingError && !wechatBinding" class="mt-3 space-y-2.5">
            <div class="message-error">{{ wechatBindingError }}</div>
            <button type="button" class="btn-secondary min-h-[40px] !px-4" @click="loadWechatBinding">重试</button>
          </div>

          <template v-else-if="wechatBinding">
            <div v-if="wechatBinding.bound" class="info-tile mt-3 p-3">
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

            <div v-else class="info-tile mt-3 p-3">
              <p class="info-tile__label">微信</p>
              <p class="mt-1.5 text-xs leading-5 text-ink-2">
                尚未绑定微信。绑定后可在登录页使用微信扫码登录。
              </p>
            </div>

            <p v-if="!wechatBinding.enabled && wechatBinding.bound" class="message-warning mt-3 text-xs">
              微信登录已关闭，可解除绑定；关闭期间无法使用微信登录。
            </p>
            <p v-else-if="!wechatBinding.enabled && !wechatBinding.bound" class="message-warning mt-3 text-xs">
              微信功能未开启。
            </p>

            <div v-if="wechatBinding.enabled || wechatBinding.bound" class="mt-4 flex flex-wrap items-center gap-2.5">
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
              <p class="text-xs leading-5 text-ink-3">绑定或解除前需要验证当前密码。</p>
            </div>
          </template>
        </article>

        <article v-if="user && user.role !== 'ADMIN'" class="surface-card p-4 sm:p-5">
          <div class="flex items-center justify-between gap-3">
            <h2 class="text-lg font-semibold text-ink-1 sm:text-xl">打手标签</h2>
            <span class="text-xs text-ink-3">可选</span>
          </div>
          <p class="mt-1 text-xs leading-5 text-ink-2">绑定一次即可，接单时展示给发单方；未绑定不影响接单。</p>

          <div v-if="boosterTagMessage.text" class="mt-3" :class="messageClass(boosterTagMessage.type)">{{ boosterTagMessage.text }}</div>

          <div class="info-tile mt-3 p-3">
            <p class="info-tile__label">当前标签</p>
            <div class="mt-1.5 flex flex-wrap items-center gap-2">
              <BoosterTagBadge v-if="boosterTagsStore.myTag" :tag="boosterTagsStore.myTag" />
              <span v-else class="text-sm text-ink-3">未绑定标签（可选）</span>
              <span v-if="boosterTagsStore.myTag?.group_name" class="text-xs text-ink-3">{{ boosterTagsStore.myTag.group_name }}</span>
            </div>
          </div>

          <form class="mt-3 space-y-3" @submit.prevent="saveBoosterTag">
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
        </article>
      </aside>
    </div>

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

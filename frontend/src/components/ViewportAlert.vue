<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'

/**
 * 视口顶部浮动提示。
 * 只负责展示、自动消失与关闭；字段滚动/聚焦/高亮由调用页面处理。
 * 设计约束：
 * - position: fixed，贴在当前可视区域顶部（避让顶栏与移动端安全区）；
 * - z-index 45：高于普通内容、sticky 操作栏，低于全站 modal（z-50）；
 * - 外层 pointer-events: none，不拦截滚动；仅卡片本身可点关闭。
 */
const props = defineProps({
  message: {
    type: String,
    default: '',
  },
  // danger：字段校验/错误；warning：需要关注但可继续
  tone: {
    type: String,
    default: 'danger',
  },
  // 自动消失时长，收敛在 8-10 秒
  duration: {
    type: Number,
    default: 9000,
  },
  // 父级每次重新触发时递增，同一文案再次出现也会重新计时
  nonce: {
    type: Number,
    default: 0,
  },
})

const emit = defineEmits(['close'])

const open = ref(false)
let closeTimer = null

const autoCloseMs = computed(() => (
  Math.min(10_000, Math.max(8_000, Number(props.duration) || 9_000))
))

function clearCloseTimer() {
  if (closeTimer != null) {
    window.clearTimeout(closeTimer)
    closeTimer = null
  }
}

function closeAlert() {
  if (!open.value) return
  clearCloseTimer()
  open.value = false
  emit('close')
}

function scheduleClose() {
  clearCloseTimer()
  closeTimer = window.setTimeout(closeAlert, autoCloseMs.value)
}

watch(
  [() => props.message, () => props.nonce],
  ([message]) => {
    clearCloseTimer()
    if (!message) {
      open.value = false
      return
    }
    open.value = true
    scheduleClose()
  },
  { immediate: true },
)

onBeforeUnmount(clearCloseTimer)
</script>

<template>
  <Teleport to="body">
    <div class="viewport-alert-root">
      <Transition name="viewport-alert-fade">
        <div
          v-if="open && message"
          role="alert"
          aria-live="assertive"
          aria-atomic="true"
          :class="[
            'viewport-alert-card',
            tone === 'warning' ? 'message-warning' : 'message-error',
          ]"
        >
          <svg
            class="viewport-alert-icon"
            viewBox="0 0 20 20"
            fill="none"
            stroke="currentColor"
            stroke-width="1.8"
            aria-hidden="true"
          >
            <path d="M10 3 2.8 16.5h14.4L10 3Z" stroke-linejoin="round" />
            <path d="M10 8v4.5M10 15v.01" stroke-linecap="round" />
          </svg>
          <p class="viewport-alert-message">{{ message }}</p>
          <button
            type="button"
            class="viewport-alert-close"
            aria-label="关闭提示"
            @click="closeAlert"
          >
            <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <path d="m5 5 10 10M15 5 5 15" stroke-linecap="round" />
            </svg>
          </button>
        </div>
      </Transition>
    </div>
  </Teleport>
</template>

<style scoped>
/* 顶栏实际高度：移动端约 60px、桌面约 68px，再留 8-12px 呼吸；
   同时叠加 iOS 安全区，避免刘海/状态栏覆盖。 */
.viewport-alert-root {
  position: fixed;
  inset-inline: 0;
  top: calc(env(safe-area-inset-top, 0px) + 68px);
  z-index: 45;
  display: flex;
  justify-content: center;
  padding-inline: 1rem;
  pointer-events: none;
}

@media (min-width: 768px) {
  .viewport-alert-root {
    top: calc(env(safe-area-inset-top, 0px) + 80px);
    padding-inline: 1.5rem;
  }
}

.viewport-alert-card {
  display: flex;
  align-items: flex-start;
  gap: 0.75rem;
  width: 100%;
  max-width: 42rem;
  border: 1px solid var(--line-1);
  border-radius: 14px;
  box-shadow: var(--shadow-pop);
  pointer-events: auto;
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
}

.viewport-alert-icon {
  width: 20px;
  height: 20px;
  flex: 0 0 auto;
  margin-top: 2px;
}

.viewport-alert-message {
  min-width: 0;
  flex: 1 1 auto;
  font-size: 0.875rem;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.viewport-alert-close {
  display: inline-flex;
  width: 32px;
  height: 32px;
  flex: 0 0 auto;
  align-items: center;
  justify-content: center;
  border-radius: 8px;
  color: inherit;
  background: transparent;
  transition: background-color 150ms ease;
}

.viewport-alert-close:hover {
  background: var(--surface-3);
}

.viewport-alert-close:focus-visible {
  outline: 2px solid currentColor;
  outline-offset: 2px;
}

.viewport-alert-close svg {
  width: 16px;
  height: 16px;
}

.viewport-alert-fade-enter-active,
.viewport-alert-fade-leave-active {
  transition: opacity 160ms ease, transform 160ms ease;
}

.viewport-alert-fade-enter-from,
.viewport-alert-fade-leave-to {
  opacity: 0;
  transform: translateY(-6px);
}

@media (prefers-reduced-motion: reduce) {
  .viewport-alert-fade-enter-active,
  .viewport-alert-fade-leave-active {
    transition: none;
  }
}
</style>

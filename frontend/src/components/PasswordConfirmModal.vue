<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps({
  visible: { type: Boolean, default: false },
  title: { type: String, default: '请输入当前密码' },
  description: { type: String, default: '' },
  confirmText: { type: String, default: '确认' },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
})

const emit = defineEmits(['confirm', 'close'])

const password = ref('')
const localError = ref('')
const inputEl = ref(null)

function reset() {
  password.value = ''
  localError.value = ''
}

function close() {
  if (props.loading) return
  reset()
  emit('close')
}

function submit() {
  if (props.loading) return
  localError.value = ''
  if (!password.value) {
    localError.value = '请输入当前密码'
    return
  }
  emit('confirm', password.value)
}

function handleKeydown(event) {
  if (event.key === 'Escape' && props.visible) close()
}

watch(
  () => props.visible,
  async (visible) => {
    reset()
    if (visible) {
      document.addEventListener('keydown', handleKeydown)
      document.body.style.overflow = 'hidden'
      await nextTick()
      inputEl.value?.focus()
    } else {
      document.removeEventListener('keydown', handleKeydown)
      document.body.style.overflow = ''
    }
  },
)

onMounted(() => {
  if (props.visible) document.addEventListener('keydown', handleKeydown)
})

onBeforeUnmount(() => {
  document.removeEventListener('keydown', handleKeydown)
  document.body.style.overflow = ''
})
</script>

<template>
  <Teleport to="body">
    <div v-if="visible" class="modal-scrim" role="presentation" @click.self="close">
      <section
        class="modal-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="password-confirm-title"
      >
        <div class="flex items-start justify-between gap-4">
          <div>
            <p class="eyebrow">安全验证</p>
            <h2 id="password-confirm-title" class="mt-2 text-xl font-semibold text-ink-1">{{ title }}</h2>
          </div>
          <button
            type="button"
            class="btn-ghost !h-10 !w-10 !p-0"
            aria-label="关闭"
            :disabled="loading"
            @click="close"
          >
            <svg viewBox="0 0 24 24" class="mx-auto h-5 w-5" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
              <path d="M6 6l12 12M18 6L6 18" stroke-linecap="round" />
            </svg>
          </button>
        </div>

        <p v-if="description" class="mt-3 text-sm leading-6 text-ink-2">{{ description }}</p>

        <p v-if="error || localError" class="message-error mt-4 text-sm">{{ localError || error }}</p>

        <form class="mt-5 space-y-4" @submit.prevent="submit">
          <div>
            <label class="label" for="password-confirm-input">当前密码</label>
            <input
              id="password-confirm-input"
              ref="inputEl"
              v-model="password"
              type="password"
              class="input min-h-[44px]"
              autocomplete="current-password"
              :disabled="loading"
              required
            />
          </div>

          <div class="flex gap-3">
            <button type="button" class="btn-secondary min-h-[44px] flex-1" :disabled="loading" @click="close">
              取消
            </button>
            <button type="submit" class="btn-primary min-h-[44px] flex-1" :disabled="loading">
              {{ loading ? '提交中...' : confirmText }}
            </button>
          </div>
        </form>
      </section>
    </div>
  </Teleport>
</template>

<script setup>
/**
 * 接单前未绑定打手标签的强制选择弹窗。
 *
 * 标签是账号级绑定：绑定一次后续接单默认沿用，个人资料仍可改绑/清除。
 * 若管理员尚未配置任何启用标签，后端允许直接接单，此时弹窗只做说明，
 * 确认按钮禁用，调用方不应在没有标签时打开本弹窗。
 */
import { computed, ref, watch } from 'vue'

import BoosterTagBadge from '@/components/BoosterTagBadge.vue'

const props = defineProps({
  modelValue: {
    type: Boolean,
    default: false,
  },
  tags: {
    type: Array,
    default: () => [],
  },
  saving: {
    type: Boolean,
    default: false,
  },
  error: {
    type: String,
    default: '',
  },
})

const emit = defineEmits(['update:modelValue', 'confirm'])

const selectedTagId = ref(null)

// 默认选中第一个：用户还没点选时按列表首项提交，避免多一次无效点击。
const effectiveSelectedId = computed(() => {
  const selected = props.tags.find((tag) => tag?.id === selectedTagId.value)
  if (selected) return selected.id
  return props.tags[0]?.id ?? null
})

watch(
  () => props.modelValue,
  (open) => {
    if (!open) return
    selectedTagId.value = props.tags[0]?.id ?? null
  },
)

// 标签可能异步到达，或被管理员改动；选中项失效时回退到第一个有效标签。
watch(
  () => props.tags,
  (tags) => {
    if (tags.some((tag) => tag?.id === selectedTagId.value)) return
    selectedTagId.value = tags[0]?.id ?? null
  },
)

function isSelected(tag) {
  return tag?.id != null && tag.id === effectiveSelectedId.value
}

function close() {
  if (props.saving) return
  emit('update:modelValue', false)
}

function confirm() {
  if (props.saving || effectiveSelectedId.value == null) return
  emit('confirm', effectiveSelectedId.value)
}
</script>

<template>
  <teleport to="body">
    <div v-if="modelValue" class="modal-scrim" @click.self="close">
      <div class="modal-card" role="dialog" aria-modal="true" aria-label="先绑定打手标签">
        <h3 class="text-lg font-semibold text-ink-1">先绑定打手标签</h3>
        <p class="mt-3 text-sm leading-6 text-ink-2">
          选择一个标签后即可继续接单。绑定一次即可，后续接单默认沿用；可在个人资料修改或清除。
        </p>

        <div
          v-if="tags.length"
          class="mt-4 max-h-64 space-y-2 overflow-y-auto pr-1"
          role="radiogroup"
          aria-label="选择打手标签"
        >
          <button
            v-for="tag in tags"
            :key="tag.id"
            type="button"
            role="radio"
            :aria-checked="isSelected(tag)"
            :disabled="saving"
            class="flex w-full min-w-0 items-center gap-3 rounded-field border px-3 py-2.5 text-left transition-colors disabled:opacity-60"
            :class="isSelected(tag)
              ? 'border-primary bg-primary/5'
              : 'border-line-1 bg-surface-2 hover:border-line-2'"
            @click="selectedTagId = tag.id"
          >
            <span
              class="flex h-4 w-4 shrink-0 items-center justify-center rounded-full border"
              :class="isSelected(tag) ? 'border-primary bg-primary' : 'border-line-2 bg-surface'"
              aria-hidden="true"
            >
              <span v-if="isSelected(tag)" class="h-1.5 w-1.5 rounded-full bg-on-primary"></span>
            </span>
            <BoosterTagBadge :tag="tag" />
            <span v-if="tag.group_name" class="min-w-0 truncate text-xs text-ink-3">{{ tag.group_name }}</span>
          </button>
        </div>
        <p v-else class="helper-text mt-4">管理员尚未配置标签，暂不需要绑定。</p>

        <p v-if="error" class="message-error mt-3 text-sm">{{ error }}</p>

        <div class="mt-6 flex gap-3">
          <button type="button" class="btn-secondary flex-1" :disabled="saving" @click="close">取消</button>
          <button
            type="button"
            class="btn-primary flex-1"
            :disabled="saving || !tags.length"
            @click="confirm"
          >
            {{ saving ? '绑定中…' : '绑定并继续接单' }}
          </button>
        </div>
      </div>
    </div>
  </teleport>
</template>

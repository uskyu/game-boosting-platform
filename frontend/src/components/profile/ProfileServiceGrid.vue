<script setup>
import { computed } from 'vue'

const props = defineProps({
  items: {
    type: Array,
    default: () => [],
  },
  activeKey: {
    type: String,
    default: '',
  },
})

const emit = defineEmits(['select'])

// 简单线性图标路径，避免为个人中心再引入图标库；保持 1.8px 线宽与项目现有图标一致。
const ICON_PATHS = {
  profile: [
    'M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8Z',
    'M4 20c0-3.9 3.6-6 8-6s8 2.1 8 6',
  ],
  lock: [
    'M7 10V8a5 5 0 0 1 10 0v2',
    'M5 10h14v10H5z',
    'M9 15h6',
  ],
  wechat: [
    'M21 11.5a8.5 8.5 0 0 1-8.5 8.5c-1.5 0-3-.4-4.2-1.1L3 21l1.8-5.3A8.5 8.5 0 1 1 21 11.5Z',
    'M8 10.5h.01',
    'M13 10.5h.01',
  ],
  tag: [
    'M20.6 13.4 13.4 20.6a2 2 0 0 1-2.8 0L3 13V3h10l7.6 7.6a2 2 0 0 1 0 2.8Z',
    'M7.5 7.5h.01',
  ],
  analytics: [
    'M4 20V10',
    'M10 20V4',
    'M16 20v-7',
    'M22 20H2',
  ],
  blacklist: [
    'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Z',
    'M5.6 5.6l12.8 12.8',
  ],
  settings: [
    'M4 7h16',
    'M4 12h16',
    'M4 17h16',
    'M8 4v6',
    'M16 9v6',
    'M10 14v6',
  ],
  // 客服：耳机 + 对话气泡，示意「联系客服」。
  service: [
    'M4 15v-3a8 8 0 0 1 16 0v3',
    'M4 15a2 2 0 0 1 2-2h1v6H6a2 2 0 0 1-2-2v-2Z',
    'M20 15a2 2 0 0 1-2 2h-1v-6h1a2 2 0 0 1 2 2v2Z',
    'M12 20h3',
  ],
  // 社群：三个人（一组用户）示意群组/社群。
  community: [
    'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Z',
    'M2 20c0-3.2 3.1-5 7-5s7 1.8 7 5',
    'M16 4.3a3.5 3.5 0 0 1 0 6.4',
    'M18 15.2c2.4.6 4 2.1 4 4.8',
  ],
  admin: [
    'M4 5h6v6H4z',
    'M14 5h6v6h-6z',
    'M4 13h6v6H4z',
    'M14 13h6v6h-6z',
  ],
}

function iconPaths(name) {
  return ICON_PATHS[name] || ICON_PATHS.profile
}

const hasItems = computed(() => props.items.length > 0)
</script>

<template>
  <div v-if="hasItems" class="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
    <template v-for="item in items" :key="item.key">
      <router-link
        v-if="item.kind === 'link'"
        :to="item.to"
        class="group flex min-h-[64px] min-w-0 items-center gap-3 rounded-tile border border-line-1 bg-surface-2 p-3 text-left transition-colors duration-base hover:border-primary/40 hover:bg-surface-3"
      >
        <span class="flex h-10 w-10 shrink-0 items-center justify-center rounded-field" :class="item.tone">
          <svg viewBox="0 0 24 24" class="h-5 w-5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path v-for="path in iconPaths(item.icon)" :key="path" :d="path" />
          </svg>
        </span>
        <span class="min-w-0 flex-1">
          <span class="block truncate text-sm font-semibold text-ink-1">{{ item.title }}</span>
          <span class="mt-0.5 block truncate text-xs text-ink-3">{{ item.summary }}</span>
        </span>
        <span class="shrink-0 text-sm text-ink-3 transition-transform duration-base group-hover:translate-x-0.5" aria-hidden="true">→</span>
      </router-link>

      <button
        v-else
        type="button"
        class="group flex min-h-[64px] min-w-0 items-center gap-3 rounded-tile border border-line-1 bg-surface-2 p-3 text-left transition-colors duration-base hover:border-primary/40 hover:bg-surface-3"
        :class="{ '!border-primary/50 !bg-primary-soft': activeKey === item.key }"
        :aria-expanded="activeKey === item.key"
        aria-controls="profile-service-panel"
        @click="emit('select', item)"
      >
        <span class="flex h-10 w-10 shrink-0 items-center justify-center rounded-field" :class="item.tone">
          <svg viewBox="0 0 24 24" class="h-5 w-5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path v-for="path in iconPaths(item.icon)" :key="path" :d="path" />
          </svg>
        </span>
        <span class="min-w-0 flex-1">
          <span class="block truncate text-sm font-semibold text-ink-1">{{ item.title }}</span>
          <span class="mt-0.5 block truncate text-xs text-ink-3">{{ item.summary }}</span>
        </span>
        <svg
          viewBox="0 0 24 24"
          class="h-4 w-4 shrink-0 text-ink-3 transition-transform duration-base"
          :class="{ 'rotate-180': activeKey === item.key }"
          fill="none"
          stroke="currentColor"
          stroke-width="1.8"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <path d="m7 10 5 5 5-5" />
        </svg>
      </button>
    </template>
  </div>
</template>

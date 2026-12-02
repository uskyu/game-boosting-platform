<script setup>
defineProps({
  // 后端返回 { id, name, color, group_name }；缺失时传 null 即不渲染。
  tag: {
    type: Object,
    default: null,
  },
})
</script>

<template>
  <span
    v-if="tag && tag.name"
    class="inline-flex max-w-full items-center rounded-full border px-2 py-0.5 text-[11px] font-medium leading-4"
    :style="{
      color: tag.color || '#667085',
      borderColor: tag.color || '#667085',
      backgroundColor: (tag.color || '#667085') + '1A',
    }"
  >
    <span class="truncate">{{ tag.name }}</span>
  </span>
</template>

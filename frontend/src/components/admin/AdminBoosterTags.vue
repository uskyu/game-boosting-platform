<script setup>
import { computed, onMounted, reactive, ref } from 'vue'

import BoosterTagBadge from '@/components/BoosterTagBadge.vue'
import api from '@/utils/api'

// 预设色板：与订单/名额徽标共用同一套颜色。
const COLOR_PRESETS = [
  { value: '#12B76A', label: '绿色' },
  { value: '#2E90FA', label: '蓝色' },
  { value: '#7A5AF8', label: '紫色' },
  { value: '#F79009', label: '橙色' },
  { value: '#F04438', label: '红色' },
  { value: '#667085', label: '灰色' },
]

const emptyForm = () => ({
  name: '',
  group_name: '',
  color: COLOR_PRESETS[0].value,
  sort_order: 0,
  is_active: true,
})

const tags = ref([])
const loading = ref(false)
const saving = ref(false)
const editingId = ref(null)
const notice = ref({ type: '', text: '' })
const form = reactive(emptyForm())

const isCustomColor = computed(() => (
  Boolean(form.color) && !COLOR_PRESETS.some((item) => item.value.toLowerCase() === form.color.toLowerCase())
))

const previewTag = computed(() => ({
  name: form.name.trim() || '标签预览',
  color: form.color || '#667085',
}))

function messageClass(type) {
  return type === 'success' ? 'message-success' : 'message-error'
}

async function load() {
  loading.value = true
  try {
    const response = await api.get('/admin/booster-tags')
    tags.value = Array.isArray(response.data?.items) ? response.data.items : []
  } catch (error) {
    notice.value = { type: 'error', text: error.message || '标签列表加载失败' }
  } finally {
    loading.value = false
  }
}

function resetForm() {
  Object.assign(form, emptyForm())
  editingId.value = null
}

function editTag(item) {
  editingId.value = item.id
  Object.assign(form, {
    name: item.name || '',
    group_name: item.group_name || '',
    color: item.color || '#667085',
    sort_order: item.sort_order ?? 0,
    is_active: item.is_active !== false,
  })
  notice.value = { type: '', text: '' }
  window.scrollTo({ top: 0, behavior: 'smooth' })
}

function validateForm() {
  const name = form.name.trim()
  if (!name) return '请填写标签名称'
  if (name.length > 30) return '标签名称不能超过 30 个字'
  if (form.group_name.trim().length > 50) return '分组名称不能超过 50 个字'
  if (!/^#[0-9A-Fa-f]{6}$/.test(form.color || '')) return '请选择有效的标签颜色'
  if (!Number.isInteger(Number(form.sort_order))) return '排序必须是整数'
  return ''
}

async function save() {
  const error = validateForm()
  if (error) {
    notice.value = { type: 'error', text: error }
    return
  }
  saving.value = true
  notice.value = { type: '', text: '' }
  const payload = {
    name: form.name.trim(),
    color: form.color,
    group_name: form.group_name.trim() || null,
    sort_order: Number(form.sort_order),
    is_active: Boolean(form.is_active),
  }
  try {
    if (editingId.value) {
      await api.put(`/admin/booster-tags/${editingId.value}`, payload)
      notice.value = { type: 'success', text: '标签已更新' }
    } else {
      await api.post('/admin/booster-tags', payload)
      notice.value = { type: 'success', text: '标签已创建' }
    }
    resetForm()
    await load()
  } catch (saveError) {
    notice.value = { type: 'error', text: saveError.message || '标签保存失败' }
  } finally {
    saving.value = false
  }
}

async function remove(item) {
  const confirmed = window.confirm(
    `确定删除标签“${item.name}”吗？\n\n删除后已绑定用户的标签会被清空，此操作不可恢复。`,
  )
  if (!confirmed) return
  try {
    await api.delete(`/admin/booster-tags/${item.id}`)
    notice.value = { type: 'success', text: '标签已删除' }
    if (editingId.value === item.id) resetForm()
    await load()
  } catch (error) {
    notice.value = { type: 'error', text: error.message || '标签删除失败' }
  }
}

onMounted(load)
</script>

<template>
  <section class="space-y-6">
    <article class="surface-card p-4 sm:p-6">
      <div class="flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h2 class="text-2xl font-semibold text-ink-1">标签管理</h2>
          <p class="mt-2 text-sm text-ink-2">打手标签会展示在订单与接单名单中；一个用户最多绑定一个标签，删除标签会清空已绑定的用户。</p>
        </div>
        <button v-if="editingId" type="button" class="btn-secondary !px-4 !py-2" @click="resetForm">新建标签</button>
      </div>

      <div v-if="notice.text" class="mt-4" :class="messageClass(notice.type)">{{ notice.text }}</div>

      <form class="mt-6 grid gap-5" @submit.prevent="save">
        <div class="grid gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_120px_auto]">
          <div>
            <label class="label" for="booster-tag-name">标签名称</label>
            <input
              id="booster-tag-name"
              v-model="form.name"
              class="input min-h-[44px]"
              maxlength="30"
              placeholder="如：微信9群"
              required
            />
            <p class="helper-text">{{ form.name.trim().length }}/30</p>
          </div>
          <div>
            <label class="label" for="booster-tag-group">分组（可选）</label>
            <input
              id="booster-tag-group"
              v-model="form.group_name"
              class="input min-h-[44px]"
              maxlength="50"
              placeholder="如：微信社群"
            />
            <p class="helper-text">不填写时前台归入“未分组”。</p>
          </div>
          <div>
            <label class="label" for="booster-tag-sort">排序</label>
            <input
              id="booster-tag-sort"
              v-model="form.sort_order"
              class="input min-h-[44px]"
              type="number"
              step="1"
            />
            <p class="helper-text">数字越小越靠前。</p>
          </div>
          <label class="inline-flex min-h-[44px] cursor-pointer items-center gap-3 self-start pt-7 text-sm text-ink-1">
            <input v-model="form.is_active" type="checkbox" class="h-4 w-4 accent-primary" />
            启用
          </label>
        </div>

        <div>
          <p class="label">标签颜色</p>
          <div class="mt-2 flex flex-wrap items-center gap-2">
            <button
              v-for="preset in COLOR_PRESETS"
              :key="preset.value"
              type="button"
              class="h-9 w-9 rounded-full border-2 border-transparent transition-transform duration-base ease-smooth"
              :class="form.color.toLowerCase() === preset.value.toLowerCase() ? 'scale-110 ring-2 ring-primary ring-offset-2 ring-offset-surface' : 'opacity-80 hover:opacity-100'"
              :style="{ backgroundColor: preset.value }"
              :aria-label="preset.label"
              :aria-pressed="form.color.toLowerCase() === preset.value.toLowerCase()"
              @click="form.color = preset.value"
            />
            <button
              v-if="isCustomColor"
              type="button"
              class="h-9 w-9 rounded-full border-2 border-transparent ring-2 ring-primary ring-offset-2 ring-offset-surface"
              :style="{ backgroundColor: form.color }"
              aria-label="当前颜色"
              aria-pressed="true"
            />
          </div>
          <div class="mt-3 flex flex-wrap items-center gap-3">
            <BoosterTagBadge :tag="previewTag" />
            <span class="text-xs tabular-nums text-ink-3">{{ form.color }}</span>
          </div>
        </div>

        <div class="flex flex-wrap gap-3">
          <button type="submit" class="btn-primary min-h-[44px] !px-6" :disabled="saving">
            {{ saving ? '保存中...' : editingId ? '保存修改' : '创建标签' }}
          </button>
          <button v-if="editingId" type="button" class="btn-secondary min-h-[44px] !px-6" :disabled="saving" @click="resetForm">
            取消编辑
          </button>
        </div>
      </form>
    </article>

    <article class="surface-card p-4 sm:p-6">
      <div class="flex items-center justify-between gap-4">
        <h3 class="text-xl font-semibold text-ink-1">标签列表</h3>
        <span class="text-sm text-ink-3">{{ tags.length }} 个</span>
      </div>

      <div v-if="loading" class="mt-5 space-y-3" aria-busy="true">
        <div v-for="n in 3" :key="n" class="skeleton h-20 !rounded-tile"></div>
      </div>
      <div v-else-if="!tags.length" class="empty-state mt-5">
        <h4 class="empty-state__title">暂时没有打手标签</h4>
        <p class="empty-state__copy">创建并启用后，打手可以在个人资料中绑定，订单里会展示对应徽标。</p>
      </div>
      <div v-else class="mt-5 space-y-3">
        <article
          v-for="item in tags"
          :key="item.id"
          class="info-tile flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between"
        >
          <div class="min-w-0">
            <div class="flex flex-wrap items-center gap-2">
              <BoosterTagBadge :tag="item" />
              <span v-if="item.group_name" class="tag">{{ item.group_name }}</span>
              <span v-else class="tag !bg-surface-3 !text-ink-2">未分组</span>
              <span :class="item.is_active ? 'tag !bg-success-soft !text-success' : 'tag !bg-surface-3 !text-ink-2'">
                {{ item.is_active ? '已启用' : '未启用' }}
              </span>
            </div>
            <div class="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-ink-3">
              <span class="inline-flex items-center gap-1.5 tabular-nums">
                <span class="h-3 w-3 rounded-full border border-line-1" :style="{ backgroundColor: item.color || '#667085' }" aria-hidden="true"></span>
                {{ item.color || '未设置' }}
              </span>
              <span>排序 {{ item.sort_order ?? 0 }}</span>
            </div>
          </div>
          <div class="flex shrink-0 gap-2">
            <button type="button" class="btn-secondary !px-4 !py-2" @click="editTag(item)">编辑</button>
            <button type="button" class="btn-danger !px-4 !py-2" @click="remove(item)">删除</button>
          </div>
        </article>
      </div>
    </article>
  </section>
</template>

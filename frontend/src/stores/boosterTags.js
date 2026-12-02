/**
 * 打手标签 store。
 *
 * 公开接口只返回启用标签；当前用户最多绑定一个标签（v1）。
 * 后端未就绪时所有方法都返回 { success: false, error }，页面按空值降级，
 * 不抛异常、不影响接单流程。
 */

import { ref } from 'vue'
import { defineStore } from 'pinia'
import api from '@/utils/api'

export const useBoosterTagsStore = defineStore('boosterTags', () => {
  const publicTags = ref([])
  const myTag = ref(null)
  const loading = ref(false)
  const saving = ref(false)
  // 空列表也是有效结果：用独立标记避免每次进入页面都重复请求。
  const publicTagsFetched = ref(false)
  // 未绑定同样是有效结果（myTag=null），因此不能只看 myTag 判断是否需要请求；
  // 只有请求成功后才置位，失败保持原状，避免把网络故障误当成「未绑定」。
  const myTagLoaded = ref(false)

  async function fetchPublicTags(force = false) {
    if (publicTagsFetched.value && !force) {
      return { success: true, data: publicTags.value }
    }
    loading.value = true
    try {
      const response = await api.get('/site/booster-tags')
      const items = response.data?.items
      publicTags.value = Array.isArray(items) ? items : []
      publicTagsFetched.value = true
      return { success: true, data: publicTags.value }
    } catch (error) {
      return { success: false, error: error.message || '标签加载失败' }
    } finally {
      loading.value = false
    }
  }

  async function fetchMyTag(force = false) {
    if (myTagLoaded.value && !force) {
      return { success: true, data: myTag.value }
    }
    try {
      const response = await api.get('/users/me/booster-tag')
      myTag.value = response.data?.tag || null
      myTagLoaded.value = true
      return { success: true, data: myTag.value }
    } catch (error) {
      return { success: false, error: error.message || '当前标签加载失败' }
    }
  }

  async function saveMyTag(tagId) {
    saving.value = true
    try {
      const response = await api.put('/users/me/booster-tag', {
        tag_id: tagId == null ? null : Number(tagId),
      })
      myTag.value = response.data?.tag || null
      myTagLoaded.value = true
      return { success: true, data: myTag.value }
    } catch (error) {
      return { success: false, error: error.message || '标签保存失败' }
    } finally {
      saving.value = false
    }
  }

  return {
    publicTags,
    myTag,
    myTagLoaded,
    loading,
    saving,
    fetchPublicTags,
    fetchMyTag,
    saveMyTag,
  }
})

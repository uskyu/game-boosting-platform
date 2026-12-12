import { defineStore } from 'pinia'
import { ref } from 'vue'
import api from '@/utils/api'
import { configureSounds } from '@/utils/sound'

export const useSiteStore = defineStore('site', () => {
  // 安全设置由后端公开下发：注册/接单验证码开关与同时在线设备上限。
  // 默认值与后端 SiteSettingResponse 保持一致，避免首次请求返回前闪错。
  const settings = ref({
    site_name: '游戏服务平台',
    site_description: '',
    site_logo_url: null,
    favicon_url: null,
    // 客服 / 社群二维码（后台「站点管理」上传，个人中心「我的服务」展示）：
    // null 表示未配置，前台渲染「二维码未配置」空状态。
    customer_service_qr_url: null,
    community_qr_url: null,
    registration_captcha_enabled: true,
    accept_captcha_enabled: false,
    // 注册权限默认值（与后端 SiteSettingResponse 一致）：生产站默认可发单，
    // 新站可由管理员关闭注册默认发单并开启自助申请。
    registration_default_can_publish: true,
    registration_default_can_accept: true,
    publish_permission_apply_enabled: true,
    // 全站发单权限管控总开关：true=按个人发单权限管控；false=全站开放
    // （个人封禁仍然生效）。默认与后端一致，未拉到设置时按管控开启处理。
    publish_permission_required: true,
    // 大厅排序模式：NEWEST=最新发布优先（默认），OLDEST=最早发布优先。
    // 仅影响公开大厅的订单排序，不改变「我的派单」「我的接单」和后台派单管理。
    hall_sort_mode: 'NEWEST',
    max_online_devices: 2,
    // 微信扫码登录总开关：默认关闭，后台开启且服务端配置 AppID/Secret 后生效。
    wechat_auth_enabled: false,
    // 登录保持天数（刷新令牌/设备会话有效期），与后端默认值一致
    login_session_days: 7,
    order_title_replacements: [
      { original: '名牌', replacement: '【MP】' },
      { original: '明牌', replacement: '【MP】' },
    ],
    // 页脚最底部自定义 HTML（备案号）；空串表示不显示
    footer_html: '',
    // 「申请平台介入」弹窗标题下方的提示 HTML（后台可编辑）；
    // 空串表示前台不显示，默认文案与后端默认值保持一致。
    intervention_notice_html: '对发单人处理订单结果产生纠纷发起平台介入，如果并非纠纷问题，请勿申请客服介入！恶意申请或非纠纷问题申请将扣除申请人10元服务费。',
    // 通知提示音配置：后台按槽位下发（url=null 表示使用内置默认音频）。
    // 空对象=尚未拉到配置，sound.js 按内置默认播放。
    notification_sounds: {},
  })
  const loading = ref(false)
  const fetched = ref(false)
  // force=true 绕过已拉取缓存：站点设置可能在后台被改（验证码开关），
  // 注册页挂载时必须重新确认一次，不能沿用启动时缓存的旧值。
  async function fetchSettings(force = false) {
    if (fetched.value && !force) {
      // 已拉过也要保证音效配置生效（首次挂载可能在本 store 之外先读 settings）
      configureSounds(settings.value.notification_sounds)
      return { success: true, data: settings.value }
    }
    loading.value = true
    try {
      const r = await api.get('/site/settings')
      settings.value = { ...settings.value, ...(r.data || {}) }
      // 站点设置里带通知提示音配置：交给 sound.js 合并（缺字段按默认补齐）
      configureSounds(settings.value.notification_sounds)
      fetched.value = true
      return { success: true, data: settings.value }
    }
    catch (e) { return { success: false, error: e.message || '加载站点设置失败' } }
    finally { loading.value = false }
  }
  async function updateSettings(payload) {
    loading.value = true
    try {
      const r = await api.put('/admin/site/settings', payload)
      settings.value = { ...settings.value, ...r.data }
      return { success: true, data: settings.value }
    } catch (e) {
      return { success: false, error: e.message || '保存失败' }
    } finally {
      loading.value = false
    }
  }
  async function uploadLogo(file) { const form = new FormData(); form.append('logo', file); try { const r = await api.put('/admin/site/logo', form, { headers: { 'Content-Type': 'multipart/form-data' } }); settings.value = { ...settings.value, ...r.data }; return { success: true, data: settings.value } } catch (e) { return { success: false, error: e.message || '上传失败' } } }
  async function removeLogo() { try { await api.delete('/admin/site/logo'); settings.value = { ...settings.value, site_logo_url: null, favicon_url: null }; return { success: true } } catch (e) { return { success: false, error: e.message || '删除失败' } } }
  // 客服 / 社群二维码：kind 只接受 'customer-service' | 'community'，
  // 映射到 /admin/site/<kind>-qr 的 PUT/DELETE；上传响应是整个站点设置，
  // 直接合并回 settings（与 uploadLogo 一致）。
  const QR_KINDS = {
    'customer-service': { url: '/admin/site/customer-service-qr', field: 'customer_service_qr_url' },
    community: { url: '/admin/site/community-qr', field: 'community_qr_url' },
  }
  async function uploadQr(kind, file) {
    const target = QR_KINDS[kind]
    if (!target || !file) return { success: false, error: '无效的二维码类型' }
    const form = new FormData()
    form.append('qr', file)
    try {
      const r = await api.put(target.url, form, { headers: { 'Content-Type': 'multipart/form-data' } })
      settings.value = { ...settings.value, ...r.data }
      return { success: true, data: settings.value }
    } catch (e) { return { success: false, error: e.message || '上传失败' } }
  }
  async function removeQr(kind) {
    const target = QR_KINDS[kind]
    if (!target) return { success: false, error: '无效的二维码类型' }
    try {
      const r = await api.delete(target.url)
      settings.value = { ...settings.value, ...(r.data || {}), [target.field]: null }
      return { success: true }
    } catch (e) { return { success: false, error: e.message || '删除失败' } }
  }
  return { settings, loading, fetchSettings, updateSettings, uploadLogo, removeLogo, uploadQr, removeQr }
})

export const ORDER_TEMPLATE_FIELDS = [
  'game_id', 'game_name', 'title', 'price', 'service_type', 'notes',
  'description_raw', 'boss_contact', 'max_claims', 'compensation_amount',
  'payout_delay_days', 'payout_delay_hours', 'min_deposit_required',
]

export function cleanTemplatePayload(fields = {}) {
  const payload = {}
  ORDER_TEMPLATE_FIELDS.forEach((key) => {
    const value = fields[key]
    if (value === undefined || value === null) return
    if (typeof value === 'string' && value.trim() === '') return
    payload[key] = typeof value === 'string' ? value.trim() : value
  })
  if (payload.compensation_amount === undefined) delete payload.compensation_amount
  return payload
}

export function resetOrderForm(defaults, template = {}) {
  const payload = template.payload || template
  const next = { ...defaults }
  ORDER_TEMPLATE_FIELDS.forEach((key) => {
    if (payload[key] !== undefined && payload[key] !== null && !(typeof payload[key] === 'string' && payload[key].trim() === '')) {
      next[key] = payload[key]
    }
  })
  next.compensation_enabled = payload.compensation_amount !== undefined && payload.compensation_amount !== null && payload.compensation_amount !== ''
  if (!next.compensation_enabled) next.compensation_amount = ''
  // 最低保证金要求同样是「开关 + 金额」：模板只存金额，开关必须由金额反推，
  // 否则模板带了金额却还是关闭状态，会被静默丢掉。
  const hasMinDepositFields = Object.prototype.hasOwnProperty.call(defaults, 'min_deposit_enabled')
    || Object.prototype.hasOwnProperty.call(defaults, 'min_deposit_required')
    || (payload.min_deposit_required !== undefined && payload.min_deposit_required !== null)
  if (hasMinDepositFields) {
    // 只有 >0 的金额才算开启，与发单页「大于 0」的校验和后端语义一致
    next.min_deposit_enabled = payload.min_deposit_required !== undefined
      && payload.min_deposit_required !== null
      && payload.min_deposit_required !== ''
      && Number(payload.min_deposit_required) > 0
    if (!next.min_deposit_enabled) next.min_deposit_required = ''
  }
  return next
}

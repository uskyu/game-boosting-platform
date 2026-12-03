import { readFileSync } from 'node:fs'
import { compileScript, parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

const walletSource = readFileSync(new URL('../WalletView.vue', import.meta.url), 'utf8')
const routerSource = readFileSync(new URL('../../router/index.js', import.meta.url), 'utf8')

function compileView(source, id) {
  const { descriptor, errors } = parse(source, { filename: id })
  expect(errors).toEqual([])
  expect(() => compileScript(descriptor, { id })).not.toThrow()
}

function slice(source, startMarker, endMarker) {
  const start = source.indexOf(startMarker)
  expect(start, `missing start marker: ${startMarker}`).toBeGreaterThan(-1)
  const end = source.indexOf(endMarker, start + startMarker.length)
  expect(end, `missing end marker: ${endMarker}`).toBeGreaterThan(start)
  return source.slice(start, end)
}

describe('钱包页售后提示条跳转售后订单（WalletView）', () => {
  it('compiles WalletView with the after-sale jump', () => {
    compileView(walletSource, 'WalletView.vue')
  })

  it('shows the 查看售后订单 button without leaving the after-sale notice', () => {
    // 原提示文案保留，按钮改为「查看售后订单」并仅在存在进行中售后时出现
    expect(walletSource).toMatch(/v-if="afterSaleWithdrawBlocked" class="message-warning mt-4">售后处理中，暂不能提现，请等待售后结案/)
    expect(walletSource).toMatch(/v-if="pendingAfterSale"/)
    expect(walletSource).toMatch(/@click="openAfterSaleOrders"/)
    expect(walletSource).toMatch(/查看售后订单/)
    expect(walletSource).not.toMatch(/联系平台协助处理/)
  })

  it('navigates to 我的订单 claims tab filtered to AFTER_SALE', () => {
    const jump = slice(walletSource, 'function openAfterSaleOrders()', '\n}')
    expect(jump).toMatch(/router\.push\(\{ name: 'orders', query: \{ tab: 'claims', claim_status: 'AFTER_SALE' \} \}\)/)
    // /orders 路由 name 必须存在，跳转目标才有效
    expect(routerSource).toMatch(/path: '\/orders',[\s\S]*?name: 'orders'/)
  })

  it('no longer creates an admin conversation for after-sales', () => {
    expect(walletSource).not.toMatch(/startAdminConversation/)
    expect(walletSource).not.toMatch(/contactPlatformForAfterSale/)
    expect(walletSource).not.toMatch(/afterSaleAssistLoading/)
    // 只被旧路径使用的 import/const 一并移除，避免未使用引用
    expect(walletSource).not.toMatch(/useChatStore/)
    expect(walletSource).not.toMatch(/buildAfterSaleAssistMessage/)
  })
})

import { readFileSync } from 'node:fs'
import { compileScript, parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

const walletSource = readFileSync(new URL('../WalletView.vue', import.meta.url), 'utf8')
const adminSource = readFileSync(new URL('../AdminView.vue', import.meta.url), 'utf8')
const walletStoreSource = readFileSync(new URL('../../stores/wallet.js', import.meta.url), 'utf8')
const withdrawalSettingsSource = readFileSync(new URL('../../stores/withdrawalSettings.js', import.meta.url), 'utf8')

function compileView(source, id) {
  const { descriptor, errors } = parse(source, { filename: id })
  expect(errors).toEqual([])
  expect(() => compileScript(descriptor, { id })).not.toThrow()
}

describe('银行卡提现渠道下线（用户端）', () => {
  it('WalletView / AdminView 可正常编译', () => {
    compileView(walletSource, 'WalletView.vue')
    compileView(adminSource, 'AdminView.vue')
  })

  it('钱包页提现渠道选项过滤掉 BANK，表单默认值为支付宝', () => {
    expect(walletSource).toContain("WITHDRAWAL_CHANNELS.filter((channel) => channel.value !== 'BANK')")
    expect(walletSource).toContain('USER_WITHDRAWAL_CHANNELS.map(')
    expect(walletSource).toContain("channel: 'ALIPAY'")
    // 历史表单值若指向 BANK / 非法渠道，回退到过滤后列表的首项
    expect(walletSource).toContain('if (!options.some((item) => item.value === withdrawForm.value.channel))')
  })

  it('钱包页收款账号 placeholder 不再出现银行卡号', () => {
    expect(walletSource).toContain('placeholder="支付宝 / 微信账号"')
    expect(walletSource).not.toContain('银行卡号')
  })

  it('后台提现分类仍保留 BANK 历史入口，并提示渠道已下线', () => {
    expect(adminSource).toContain("{ value: 'BANK', label: '银行卡（历史）' }")
    expect(adminSource).toContain('银行卡渠道已下线，仅处理历史提现单')
    // 银行卡仍不参与批量打款
    expect(adminSource).toContain(':disabled="withdrawalChannel === \'BANK\'"')
  })

  it('渠道标签表保留 BANK，避免历史记录显示英文枚举值', () => {
    expect(walletStoreSource).toContain("{ value: 'BANK', label: '银行卡' }")
    expect(walletStoreSource).toContain('仅用于历史提现单和后台展示')
    expect(withdrawalSettingsSource).toContain('BANK 已下线')
  })
})

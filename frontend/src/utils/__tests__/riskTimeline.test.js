/**
 * 后台嫌疑排查的耗时展示（老板 2026-12-12）。
 *
 * 需求原话：「搜索出来订单对应的用户，也没显示是多少秒接的单，中间间隔多少
 * 秒，每一个阶段多少秒都没显示」。所以这里钉死两件事：
 *   1. 秒数必须转成人话（45秒 / 3分12秒 / 1小时2分 / 1天3小时）；
 *   2. 异常节奏要有提示语（秒接 / 极快交付），否则管理员还得自己判断。
 */
import { describe, expect, it } from 'vitest'

import { formatDurationSeconds, timelineGapHint } from '@/utils/display'

describe('formatDurationSeconds', () => {
  it('1 分钟以内按秒显示', () => {
    expect(formatDurationSeconds(0)).toBe('0秒')
    expect(formatDurationSeconds(45)).toBe('45秒')
    expect(formatDurationSeconds(59)).toBe('59秒')
  })

  it('1 分钟到 1 小时给分秒，整分不带秒', () => {
    expect(formatDurationSeconds(60)).toBe('1分')
    expect(formatDurationSeconds(95)).toBe('1分35秒')
    expect(formatDurationSeconds(600)).toBe('10分')
    expect(formatDurationSeconds(3599)).toBe('59分59秒')
  })

  it('1 小时以上给时分，整小时不带分', () => {
    expect(formatDurationSeconds(3600)).toBe('1小时')
    expect(formatDurationSeconds(3725)).toBe('1小时2分')
    expect(formatDurationSeconds(86399)).toBe('23小时59分')
  })

  it('超过 1 天给天和小时', () => {
    expect(formatDurationSeconds(86400)).toBe('1天')
    expect(formatDurationSeconds(90000)).toBe('1天1小时')
    expect(formatDurationSeconds(3 * 86400 + 5 * 3600)).toBe('3天5小时')
  })

  it('缺失或非法值给破折号，不显示 NaN', () => {
    expect(formatDurationSeconds(null)).toBe('—')
    expect(formatDurationSeconds(undefined)).toBe('—')
    expect(formatDurationSeconds('')).toBe('—')
    expect(formatDurationSeconds('abc')).toBe('—')
    expect(formatDurationSeconds(-5)).toBe('—')
  })
})

describe('timelineGapHint', () => {
  it('发布后 5 秒内被接单提示「秒接」', () => {
    expect(timelineGapHint('claimed', 3)).toBe('秒接')
    expect(timelineGapHint('claimed', 30)).toBe('')
  })

  it('接单后 5 分钟内交付提示「极快交付」', () => {
    expect(timelineGapHint('delivered', 60)).toBe('极快交付')
    expect(timelineGapHint('delivered', 300)).toBe('极快交付')
    expect(timelineGapHint('delivered', 301)).toBe('很快')
    expect(timelineGapHint('delivered', 1800)).toBe('很快')
    expect(timelineGapHint('delivered', 1801)).toBe('')
  })

  it('审核通过后立刻结算提示「秒结」', () => {
    expect(timelineGapHint('settled', 30)).toBe('秒结')
    expect(timelineGapHint('settled', 120)).toBe('')
  })

  it('缺失间隔不给提示', () => {
    expect(timelineGapHint('claimed', null)).toBe('')
    expect(timelineGapHint('approved', 100)).toBe('')
  })
})

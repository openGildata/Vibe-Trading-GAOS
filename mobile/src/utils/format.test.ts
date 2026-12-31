import { describe, it, expect } from 'vitest'
import { fmtPct, pnlClass, fmtDate, toYMD, fromInputDate, toInputDate, fmtMoney } from './format'

describe('format', () => {
  it('fmtPct 带正负号与百分号', () => {
    expect(fmtPct(26.8)).toBe('+26.80%')
    expect(fmtPct(-8.4)).toBe('-8.40%')
    expect(fmtPct(0)).toBe('0.00%')
    expect(fmtPct(null)).toBe('--')
  })

  it('pnlClass 遵循 A 股红涨绿跌', () => {
    expect(pnlClass(1.2)).toBe('up')
    expect(pnlClass(-1.2)).toBe('down')
    expect(pnlClass(0)).toBe('')
    expect(pnlClass(null)).toBe('')
  })

  it('日期 YYYYMMDD 与 input 互转', () => {
    expect(fmtDate('20240101')).toBe('2024-01-01')
    expect(fromInputDate('2024-01-01')).toBe('20240101')
    expect(toInputDate('20240630')).toBe('2024-06-30')
    expect(toYMD(new Date(2024, 0, 1))).toBe('20240101')
  })

  it('fmtMoney 千分位', () => {
    expect(fmtMoney(1268400)).toBe('¥1,268,400')
    expect(fmtMoney(null)).toBe('--')
  })
})
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import BacktestForm from './BacktestForm.vue'

const factory = () => mount(BacktestForm, { props: { versionId: 'v1' } })

describe('BacktestForm', () => {
  it('默认区间与 PC 版一致（2025 全年）', () => {
    const w = factory()
    const dates = w.findAll('input[type=date]')
    expect((dates[0].element as HTMLInputElement).value).toBe('2025-01-01')
    expect((dates[1].element as HTMLInputElement).value).toBe('2025-12-31')
  })

  it('开始日期不早于结束日期时内联报错且不提交', async () => {
    const w = factory()
    const dates = w.findAll('input[type=date]')
    await dates[0].setValue('2025-12-31')
    await dates[1].setValue('2025-01-01')
    await w.find('button.btn-pri').trigger('click')
    expect(w.emitted('submit')).toBeUndefined()
    expect(w.find('.err-note').text()).toBe('开始日期需早于结束日期')
  })

  it('资金非正数时拦截', async () => {
    const w = factory()
    await w.find('input[type=number]').setValue('0')
    await w.find('button.btn-pri').trigger('click')
    expect(w.emitted('submit')).toBeUndefined()
    expect(w.find('.err-note').text()).toBe('初始资金需大于 0')
  })

  it('合法输入按 YYYYMMDD 提交', async () => {
    const w = factory()
    await w.find('button.btn-pri').trigger('click')
    expect(w.emitted('submit')?.[0]).toEqual([
      { version_id: 'v1', start: '20250101', end: '20251231', cash: 1000000, benchmark: '000300.SH' },
    ])
  })

  it('快捷区间近 1 年把结束日期设为今天', async () => {
    const w = factory()
    await w.findAll('.chip.tap')[0].trigger('click')
    const dates = w.findAll('input[type=date]')
    const today = new Date()
    const ymd = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
    expect((dates[1].element as HTMLInputElement).value).toBe(ymd)
  })
})
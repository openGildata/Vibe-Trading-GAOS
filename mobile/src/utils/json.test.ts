import { describe, it, expect } from 'vitest'
import { safeParse, parseRun } from './json'

describe('json', () => {
  it('safeParse 解析字符串/对象/非法回退', () => {
    expect(safeParse('{"a":1}', {})).toEqual({ a: 1 })
    expect(safeParse({ a: 1 }, {})).toEqual({ a: 1 })
    expect(safeParse('not json', { fallback: true })).toEqual({ fallback: true })
    expect(safeParse(null, [])).toEqual([])
  })

  it('parseRun 解析 *_json 字段', () => {
    const r = parseRun({
      id: 'r1',
      metrics_json: '{"total_return":26.8}',
      equity_curve_json: '[{"date":"20240101","equity":100}]',
      trades_json: '[]',
      positions_json: null,
      params_snapshot: '{"benchmark":"000300.SH"}',
    })
    expect(r.metrics.total_return).toBe(26.8)
    expect(r.curve[0].equity).toBe(100)
    expect(r.trades).toEqual([])
    expect(r.positions).toEqual([])
    expect(r.params_snapshot.benchmark).toBe('000300.SH')
  })
})
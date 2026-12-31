import { describe, it, expect, vi } from 'vitest'
import { poll } from './poll'

describe('poll', () => {
  it('达到终止条件即返回', async () => {
    let n = 0
    const fetcher = vi.fn(async () => ({ status: ++n >= 3 ? 'done' : 'running' }))
    const r = await poll(fetcher, (d) => d.status === 'done', { interval: 1, max: 10 })
    expect(r.status).toBe('done')
    expect(fetcher).toHaveBeenCalledTimes(3)
  })

  it('容忍瞬时网络错误（连续未超阈值）', async () => {
    let n = 0
    const fetcher = vi.fn(async () => {
      n++
      if (n <= 2) throw new Error('network')
      return { status: 'done' }
    })
    const r = await poll(fetcher, (d) => d.status === 'done', { interval: 1, max: 10, errTolerance: 3 })
    expect(r.status).toBe('done')
  })

  it('「不存在」直接抛出不重试', async () => {
    const fetcher = vi.fn(async () => {
      throw new Error('回测不存在')
    })
    await expect(poll(fetcher, () => true, { interval: 1, max: 10 })).rejects.toThrow('不存在')
    expect(fetcher).toHaveBeenCalledTimes(1)
  })

  it('超过最大次数抛轮询超时', async () => {
    const fetcher = vi.fn(async () => ({ status: 'running' }))
    await expect(poll(fetcher, (d) => d.status === 'done', { interval: 1, max: 3 })).rejects.toThrow('轮询超时')
    expect(fetcher).toHaveBeenCalledTimes(3)
  })
})
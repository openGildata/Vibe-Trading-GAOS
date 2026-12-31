export interface PollOptions {
  interval?: number
  max?: number
  onUpdate?: (data: any) => void
  /** 连续网络错误容忍次数，超过才抛（与桌面 waitRun 一致） */
  errTolerance?: number
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

/** 通用轮询：fetcher 取数据，isDone 判终止。网络抖动容错，「不存在」直接抛。 */
export async function poll<T = any>(
  fetcher: () => Promise<T>,
  isDone: (data: T) => boolean,
  opts: PollOptions = {},
): Promise<T> {
  const { interval = 3000, max = 240, onUpdate, errTolerance = 3 } = opts
  let errc = 0
  for (let i = 0; i < max; i++) {
    let data: T
    try {
      data = await fetcher()
      errc = 0
    } catch (e: any) {
      if (/不存在|已过期/.test(String(e?.message || e)) || ++errc >= errTolerance) throw e
      await sleep(interval)
      continue
    }
    onUpdate?.(data)
    if (isDone(data)) return data
    await sleep(interval)
  }
  throw new Error('轮询超时')
}
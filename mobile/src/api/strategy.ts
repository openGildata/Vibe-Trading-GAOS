import { get, post, patch, del } from './client'
import type { Job, Strategy, Version } from './types'

export const listStrategies = () => get<Strategy[]>('/api/strategies')

export const strategyDetail = (sid: string) =>
  get<{ strategy: Strategy; versions: Version[]; runs: any[]; latest_code?: string; latest_version_id?: string; params?: any }>(
    `/api/strategies/${sid}`,
  )

export const renameStrategy = (sid: string, name: string) => patch(`/api/strategies/${sid}`, { name })

export const pinStrategy = (sid: string, pinned: boolean) => post(`/api/strategies/${sid}/pin`, { pinned })

export const deleteStrategy = (sid: string) => del(`/api/strategies/${sid}`)

export const getVersion = (vid: string) => get<Version>(`/api/versions/${vid}`)

export const generate = (prompt: string) => post<{ job_id: string; status: string }>('/api/generate', { prompt })

export const jobStatus = (jid: string) => get<Job>(`/api/generate/${jid}`)

export const iterate = (sid: string, prompt: string) =>
  post<{ job_id: string; status: string }>(`/api/strategies/${sid}/iterate`, { prompt })

export const fix = (sid: string, run_id: string) =>
  post<{ ok: boolean; version_id: string; ver: number; rounds: number }>(
    `/api/strategies/${sid}/fix`,
    { run_id },
    { timeout: 240000 },
  )

export interface OptimizePayload {
  run_id?: string
  version_id?: string
  max_trials?: number
}

export const optimize = (sid: string, p: OptimizePayload = {}) =>
  post<{ job_id: string; status: string }>(`/api/strategies/${sid}/optimize`, p)
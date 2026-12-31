import { get, post, del } from './client'
import type { ShadowAccount } from './types'

export const listShadow = () => get<ShadowAccount[]>('/api/shadow')

export const shadowRealtime = () =>
  get<{ time: string; session: string; bench: any; accounts: any[] }>('/api/shadow/realtime')

export interface ShadowCreatePayload {
  strategy_id: string
  cash: number
  name?: string
}

export const createShadow = (p: ShadowCreatePayload) =>
  post<{ account_id: string; name: string }>('/api/shadow', p)

export const shadowDetail = (aid: string) => get<any>(`/api/shadow/${aid}`)

export const shadowIntraday = (aid: string) => get<any>(`/api/shadow/${aid}/intraday`)

export const runShadow = (aid: string) => post<any>(`/api/shadow/${aid}/run`, undefined, { timeout: 240000 })

export const syncShadow = (aid: string) =>
  post<{ ok: boolean; changed: boolean; ver: number; version_id?: string }>(`/api/shadow/${aid}/sync`)

export const pauseShadow = (aid: string, active: boolean) =>
  post<{ ok: boolean; status: string }>(`/api/shadow/${aid}/pause`, { active })

export const deleteShadow = (aid: string) => del(`/api/shadow/${aid}`)
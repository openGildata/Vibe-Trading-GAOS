import { get, post } from './client'
import { parseRun } from '@/utils/json'
import type { DiagnosisInfo, Run } from './types'

export interface BacktestPayload {
  version_id: string
  start: string // YYYYMMDD
  end: string
  cash: number
  benchmark: string
}

export const createBacktest = (p: BacktestPayload) =>
  post<{ run_id: string; status: string }>('/api/backtests', p)

export const getBacktest = async (rid: string): Promise<Run> => {
  const r = await get(`/api/backtests/${rid}`)
  return parseRun(r)
}

export const startDiagnosis = (rid: string) =>
  post<{ status: string }>(`/api/backtests/${rid}/diagnose`, { universe: 'all' })

export const getDiagnosis = (rid: string) => get<DiagnosisInfo>(`/api/backtests/${rid}/diagnosis`)
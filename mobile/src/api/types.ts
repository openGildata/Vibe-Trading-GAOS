export interface User {
  id: string
  phone: string
  person_name: string
  org_name: string
  is_admin?: boolean
  has_mcp_token?: boolean      // 已自备聚源问数 MCP 密钥（接口不回传密钥本身）
}

export interface AppConfig {
  model: string
  has_llm: boolean
  shannon_available: boolean
}

export interface Strategy {
  id: string
  name: string
  description: string
  pinned: number | boolean
  created_at: string
  n_versions: number
  n_runs: number
  last_metrics?: string | null
  [k: string]: any
}

export interface Version {
  id: string
  ver: number
  source: string
  code_hash: string
  created_at: string
  code?: string
  params?: Record<string, any>
}

export interface JobStep {
  kind: string
  text: string
}

export interface Job {
  id: string
  status: 'running' | 'done' | 'failed' | string
  steps: JobStep[]
  result?: any
  error?: string
}

export interface Run {
  id: string
  strategy_id: string
  version_id: string
  status: 'pending' | 'running' | 'done' | 'failed' | 'timeout' | string
  start_dt: string
  end_dt: string
  init_cash: number
  duration_sec?: number
  error?: string
  version_ver?: number
  version_source?: string
  metrics: Record<string, any>
  curve: any[]
  trades: any[]
  positions: any[]
  params_snapshot: Record<string, any>
  [k: string]: any
}

export interface DiagnosisInfo {
  status: 'running' | 'done' | 'failed' | string | null
  run_status?: string
  n_positions?: number
  end_dt?: string
  diagnosis?: Record<string, any> | null
}

export interface ShadowAccount {
  id: string
  name: string
  strategy_id: string
  version_id: string
  cash: number
  base_cash: number
  status: 'active' | 'paused' | string
  last_run: string
  strategy_name: string
  version_no: number
  latest_ver: number
  equity?: number
  n_pos?: number
  [k: string]: any
}
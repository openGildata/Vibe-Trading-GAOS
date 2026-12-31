import { get, post, put } from './client'
import type { AppConfig, User } from './types'

export const getConfig = () => get<AppConfig>('/api/config')

export interface RegisterPayload {
  phone: string
  org_name: string
  person_name: string
  password: string
}

export const register = (p: RegisterPayload) => post<{ user: User; token: string }>('/api/auth/register', p)

export interface LoginPayload {
  phone: string
  password: string
}

export const login = (p: LoginPayload) => post<{ user: User; token: string }>('/api/auth/login', p)

export const logout = () => post('/api/auth/logout')

export const me = () => get<User>('/api/auth/me')

export interface McpTokenState {
  has_mcp_token: boolean
  masked: string              // 仅尾 4 位掩码；空串 = 未配置
}

/** 配置/清除自备聚源问数 MCP 密钥（空串 = 清除，回落到配置文件中的密钥） */
export const setMcpToken = (token: string) => put<McpTokenState>('/api/auth/mcp-token', { token })

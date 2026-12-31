import { getToken, vqToken } from '@/api/session'

// 报告 iframe 导航带不了请求头：会话/部署 token 走查询参数（后端中间件支持 ?auth_token= / ?token=）。
// 只放行 API 同源地址，其余一律 about:blank，避免后端字段被当成任意跳转面。
export function reportUrlSafe(u: string): string {
  const s = String(u || '')
  if (!s) return 'about:blank'
  try {
    const base = new URL(import.meta.env.VITE_API_BASE || location.origin, location.origin)
    const p = new URL(s, base)
    if (p.protocol !== 'http:' && p.protocol !== 'https:') return 'about:blank'
    if (p.origin !== base.origin) return 'about:blank'
    const vt = vqToken()
    if (vt && !p.searchParams.has('token')) p.searchParams.set('token', vt)
    const t = getToken()
    if (t && !p.searchParams.has('auth_token')) p.searchParams.set('auth_token', t)
    return p.href
  } catch {
    return 'about:blank'
  }
}
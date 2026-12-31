import { describe, it, expect, beforeEach } from 'vitest'
import { reportUrlSafe } from './reportUrl'

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem('vq_auth_token', 'tok123')
})

describe('reportUrlSafe 报告 iframe 地址', () => {
  it('相对报告地址解析为同源并附带会话 token 查询参数（iframe 带不了请求头）', () => {
    const u = new URL(reportUrlSafe('/api/reports/risk_r1.html'))
    expect(u.origin).toBe(location.origin)
    expect(u.pathname).toBe('/api/reports/risk_r1.html')
    expect(u.searchParams.get('auth_token')).toBe('tok123')
  })

  it('已带 auth_token 时不覆盖', () => {
    const u = new URL(reportUrlSafe('/api/reports/risk_r1.html?auth_token=keep'))
    expect(u.searchParams.get('auth_token')).toBe('keep')
  })

  it('空值 / 非 http(s) 协议 / 跨源地址一律 about:blank', () => {
    expect(reportUrlSafe('')).toBe('about:blank')
    expect(reportUrlSafe('javascript:alert(1)')).toBe('about:blank')
    expect(reportUrlSafe('data:text/html,<script>1</script>')).toBe('about:blank')
    expect(reportUrlSafe('https://evil.example.com/api/reports/risk_r1.html')).toBe('about:blank')
  })

  it('未登录（无 token）时不附加空的 auth_token', () => {
    localStorage.clear()
    const u = new URL(reportUrlSafe('/api/reports/risk_r1.html'))
    expect(u.searchParams.has('auth_token')).toBe(false)
  })
})
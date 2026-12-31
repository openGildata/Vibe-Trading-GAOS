import { describe, it, expect, beforeEach, afterEach } from 'vitest'
import { applyMobileReportTheme } from './reportMobileTheme'

let frame: HTMLIFrameElement
beforeEach(() => {
  frame = document.createElement('iframe')
  document.body.appendChild(frame)
})
afterEach(() => frame.remove())

// 模拟真实报告的暗色结构：hero + 两张宽表 + 内联灰字/绿跌
const seed = (doc: Document) => {
  doc.body.innerHTML =
    '<div class="hero"><h1>风险模型诊断</h1></div>' +
    '<table><tr><th>标的</th><th>权重</th></tr>' +
    '<tr><td><span style="color:#8b96ab">600519.SH</span></td><td>31%</td></tr></table>' +
    '<table><tr><th>情景</th></tr><tr><td><b style="color:#4dbd7d">-66.5%</b></td></tr></table>'
}

describe('applyMobileReportTheme 报告浅色覆盖', () => {
  it('注入覆盖样式并给每个表格包横向滚动容器', () => {
    const doc = frame.contentDocument!
    seed(doc)
    applyMobileReportTheme(frame)
    expect(doc.getElementById('vq-mobile-report')).not.toBeNull()
    const wraps = doc.querySelectorAll('.vq-tbl-scroll')
    expect(wraps.length).toBe(2)
    wraps.forEach((w) => expect(w.querySelector('table')).not.toBeNull())
    expect(doc.body.querySelectorAll(':scope > table').length).toBe(0)
  })

  it('幂等：重复调用不重复注入样式、不重复包表格', () => {
    const doc = frame.contentDocument!
    seed(doc)
    applyMobileReportTheme(frame)
    applyMobileReportTheme(frame)
    expect(doc.querySelectorAll('#vq-mobile-report').length).toBe(1)
    expect(doc.querySelectorAll('.vq-tbl-scroll').length).toBe(2)
    expect(doc.querySelectorAll('table').length).toBe(2)
  })

  it('覆盖样式含浅色底与内联色映射关键规则', () => {
    const doc = frame.contentDocument!
    seed(doc)
    applyMobileReportTheme(frame)
    const css = doc.getElementById('vq-mobile-report')!.textContent!
    expect(css).toContain('#f5f8fd')
    expect(css).toContain('[style*="4dbd7d"]')
    expect(css).toContain('.vq-tbl-scroll{overflow-x:auto')
  })

  it('跨源 iframe 读 contentDocument 抛 SecurityError 时不抛异常', () => {
    Object.defineProperty(frame, 'contentDocument', {
      get() {
        throw new DOMException('blocked', 'SecurityError')
      },
    })
    expect(() => applyMobileReportTheme(frame)).not.toThrow()
  })

  it('null / undefined iframe 安全返回', () => {
    expect(() => applyMobileReportTheme(null)).not.toThrow()
    expect(() => applyMobileReportTheme(undefined)).not.toThrow()
  })
})
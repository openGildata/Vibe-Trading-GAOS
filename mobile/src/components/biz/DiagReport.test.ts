import { describe, it, expect, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import DiagReport from './DiagReport.vue'
import type { DiagnosisInfo, Run } from '@/api/types'

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem('vq_auth_token', 'tok123')
})

const run = (over: Partial<Run> = {}): Run =>
  ({
    id: 'r1',
    strategy_id: 's1',
    version_id: 'v2',
    status: 'done',
    start_dt: '20250101',
    end_dt: '20251231',
    init_cash: 1000000,
    version_ver: 2,
    version_source: 'optimize',
    metrics: {},
    curve: [],
    trades: [],
    positions: [{ code: '600519.SH', name: '贵州茅台', shares: 100 }],
    params_snapshot: {},
    ...over,
  }) as Run

const diagDone: DiagnosisInfo = {
  status: 'done',
  diagnosis: {
    risk_score: 62.4,
    market_risk: { median: 55.0 },
    risk_split: { factor_pct: 58, specific_pct: 42 },
    worst_scenario: { total_loss: -0.183, name: '2015 股灾', type: 'historical' },
    style_tags: [
      { factor: 'MOMENTUM_12M', positioning: 'overweight', exposure: 0.85 },
      { factor: 'SIZE', positioning: 'underweight', exposure: -0.42 },
    ],
    notes: ['组合集中于高动量成长风格'],
    diagnosis_date: '2025-12-31',
    n_positions: 6,
    report_url: '/api/reports/risk_r1.html',
  },
}

const m = (props: Record<string, any>) =>
  mount(DiagReport, { props: { run: run(), diag: null, shannonAvailable: true, ...props } })

describe('DiagReport 状态机', () => {
  it('未回测：引导先运行回测', () => {
    const w = m({ run: null })
    expect(w.text()).toContain('暂无风险诊断')
    expect(w.text()).toContain('先运行回测')
  })

  it('诊断信息加载中', () => {
    const w = m({ loading: true })
    expect(w.text()).toContain('诊断信息加载中')
  })

  it('诊断中：进行中卡片与流程文案', () => {
    const w = m({ diag: { status: 'running' } })
    expect(w.text()).toContain('香农风险管理进行中')
    expect(w.text()).toContain('持仓诊断 → 市场风格 → 压力测试')
    expect(w.text()).toContain('诊断对象：版本 v2（⚡ 参数寻优）')
  })

  it('失败：展示后端错误文案', () => {
    const w = m({ diag: { status: 'failed', diagnosis: { error: 'MCPError: 服务超时' } } })
    expect(w.text()).toContain('诊断失败')
    expect(w.text()).toContain('MCPError: 服务超时')
  })

  it('完成：KPI / 风格 chips / 提示 / 报告 iframe 带 token', () => {
    const w = m({ diag: diagDone })
    expect(w.text()).toContain('62.4')
    expect(w.text()).toContain('市场中位 55.0')
    expect(w.text()).toContain('58% / 42%')
    expect(w.text()).toContain('-18.3%')
    expect(w.text()).toContain('2015 股灾 · 历史回放')
    expect(w.text()).toContain('动量12M 超配 +0.85σ')
    expect(w.text()).toContain('规模 低配 -0.42σ')
    expect(w.text()).toContain('⚠ 组合集中于高动量成长风格')
    const src = w.find('iframe.diag-frame').attributes('src') || ''
    expect(src).toContain('/api/reports/risk_r1.html')
    expect(src).toContain('auth_token=tok123')
    // 放大功能已移除：只保留内嵌报告
    expect(w.text()).not.toContain('放大')
    expect(w.find('.zoom-mask').exists()).toBe(false)
  })

  it('情景名已含类型括号时不重复追加类型文案', () => {
    const w = m({
      diag: {
        status: 'done',
        diagnosis: {
          ...(diagDone.diagnosis as Record<string, any>),
          worst_scenario: { total_loss: -0.665, name: '2008金融危机（历史回放）', type: 'historical' },
        },
      },
    })
    expect(w.text()).toContain('2008金融危机（历史回放）')
    expect(w.text()).not.toContain('（历史回放） · 历史回放')
  })

  it('内嵌报告 iframe load 时注入移动端浅色覆盖', async () => {
    const w = m({ diag: diagDone })
    const f = w.find('iframe.diag-frame')
    // 注入前 iframe 隐藏（防暗色首绘闪动），容器显示浅色骨架
    expect(w.find('.frame-wrap').classes()).not.toContain('ready')
    // jsdom 不加载带 src 的 iframe（contentDocument 为 null）：挂一个同源文档模拟 load 后的报告
    const doc = document.implementation.createHTMLDocument('report')
    doc.body.innerHTML = '<table><tr><th>标的</th></tr></table>'
    Object.defineProperty(f.element, 'contentDocument', { get: () => doc, configurable: true })
    await f.trigger('load')
    expect(doc.getElementById('vq-mobile-report')).not.toBeNull()
    expect(doc.querySelectorAll('.vq-tbl-scroll').length).toBe(1)
    expect(w.find('.frame-wrap').classes()).toContain('ready')
  })

  it('期末空仓：友好说明而非报错', () => {
    const w = m({ run: run({ positions: [] }), diag: { status: null } })
    expect(w.text()).toContain('期末空仓，暂无法诊断')
    expect(w.text()).toContain('回测期末持仓快照')
    expect(w.text()).not.toContain('一键组合风险体检')
  })

  it('服务未开通：说明文案，不出 hero', () => {
    const w = m({ shannonAvailable: false, diag: { status: null } })
    expect(w.text()).toContain('诊断功能未开通')
    expect(w.text()).not.toContain('一键组合风险体检')
  })

  it('未诊断（有持仓且服务开通）：hero 三维介绍', () => {
    const w = m({ diag: { status: null } })
    expect(w.text()).toContain('一键组合风险体检')
    expect(w.text()).toContain('风格画像')
    expect(w.text()).toContain('风险归因')
    expect(w.text()).toContain('压力测试')
    expect(w.text()).toContain('不构成投资建议')
  })
})
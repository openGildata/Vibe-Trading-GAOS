import { describe, it, expect, afterEach } from 'vitest'
import { growTextarea } from './dom'

function makeTa(scrollHeight: number) {
  const el = document.createElement('textarea')
  el.style.border = '1px solid #fff'
  document.body.appendChild(el)
  Object.defineProperty(el, 'scrollHeight', { value: scrollHeight, configurable: true })
  return el
}

afterEach(() => {
  document.body.innerHTML = ''
})

describe('growTextarea', () => {
  it('border-box 高度补边框，避免 2px 溢出产生滚动条', () => {
    const el = makeTa(45)
    growTextarea(el)
    expect(el.style.height).toBe('47px')
  })

  it('超过上限时截断到 max', () => {
    const el = makeTa(500)
    growTextarea(el, 132)
    expect(el.style.height).toBe('132px')
  })

  it('边框为 0 时不额外加高', () => {
    const el = makeTa(45)
    // jsdom 不实现 border:none → 计算宽度 0 的规则，显式置 0 表达同一路径
    el.style.borderWidth = '0'
    growTextarea(el)
    expect(el.style.height).toBe('45px')
  })
})
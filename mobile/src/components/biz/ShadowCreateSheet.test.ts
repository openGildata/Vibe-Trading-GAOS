import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import ShadowCreateSheet from './ShadowCreateSheet.vue'

const strategies = [{ id: 's1', name: '双均线' }] as any

describe('ShadowCreateSheet 创建反馈', () => {
  it('busy 时按钮禁用并显示创建中，避免提交后看似没反应', () => {
    const w = mount(ShadowCreateSheet, { props: { strategies, busy: true } })
    const btn = w.find('button.btn')
    expect(btn.attributes('disabled')).toBeDefined()
    expect(btn.text()).toContain('创建中')
  })

  it('非 busy 时提交发出 payload', async () => {
    const w = mount(ShadowCreateSheet, { props: { strategies } })
    await w.find('button.btn').trigger('click')
    expect(w.emitted('submit')?.[0]).toEqual([{ strategy_id: 's1', cash: 1000000, name: '' }])
  })
})
export interface TabItem {
  key: string
  label: string
  path: string
  icon: string
}

/** 底部 Tab 配置驱动：后续新增模块在此追加即可。 */
export const TABS: TabItem[] = [
  { key: 'chat', label: '生成', path: '/', icon: 'chat' },
  { key: 'library', label: '策略库', path: '/library', icon: 'library' },
  { key: 'shadow', label: '影子盘', path: '/shadow', icon: 'shadow' },
  { key: 'mine', label: '我的', path: '/mine', icon: 'mine' },
]
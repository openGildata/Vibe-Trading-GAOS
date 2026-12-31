import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const routes = [
  { path: '/login', name: 'login', component: () => import('@/views/LoginView.vue'), meta: { public: true, title: '登录' } },
  { path: '/', name: 'chat', component: () => import('@/views/ChatView.vue'), meta: { tab: 'chat', title: '生成' } },
  { path: '/library', name: 'library', component: () => import('@/views/LibraryView.vue'), meta: { tab: 'library', title: '策略库' } },
  { path: '/strategy/:sid', name: 'strategy', component: () => import('@/views/StrategyView.vue'), meta: { title: '策略详情' } },
  { path: '/report/:rid', name: 'report', component: () => import('@/views/ReportView.vue'), meta: { title: '回测报告' } },
  { path: '/shadow', name: 'shadow', component: () => import('@/views/ShadowListView.vue'), meta: { tab: 'shadow', title: '影子盘' } },
  { path: '/shadow/:aid', name: 'shadow-detail', component: () => import('@/views/ShadowDetailView.vue'), meta: { title: '影子盘详情' } },
  { path: '/shadow/:aid/intraday', name: 'intraday', component: () => import('@/views/IntradayView.vue'), meta: { title: '盘中分时' } },
  { path: '/mine', name: 'mine', component: () => import('@/views/MineView.vue'), meta: { tab: 'mine', title: '我的' } },
  { path: '/:pathMatch(.*)*', redirect: '/' },
]

const router = createRouter({
  history: createWebHistory(import.meta.env.VITE_BASE || '/'),
  routes,
})

router.beforeEach((to) => {
  const auth = useAuthStore()
  if (!to.meta.public && !auth.isLoggedIn) return { path: '/login' }
  if (to.path === '/login' && auth.isLoggedIn) return { path: '/' }
  return true
})

export default router
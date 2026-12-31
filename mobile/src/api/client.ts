import axios, { type AxiosRequestConfig } from 'axios'
import { getToken, clearToken, vqToken } from './session'

export const api = axios.create({
  baseURL: import.meta.env.VITE_API_BASE || '',
  timeout: 60000,
})

api.interceptors.request.use((cfg) => {
  const t = getToken()
  if (t) cfg.headers['X-Auth-Token'] = t
  const vt = vqToken()
  if (vt) cfg.headers['X-VQ-Token'] = vt
  return cfg
})

api.interceptors.response.use(
  (r) => r,
  (err) => {
    const status = err?.response?.status
    if (status === 401) {
      clearToken()
      // 动态引入 router 避免 client↔router↔store 静态循环依赖
      import('@/router').then((m) => {
        if (m.default.currentRoute.value.path !== '/login') m.default.push('/login')
      })
    }
    const detail = err?.response?.data?.detail ?? err?.message ?? '请求失败'
    return Promise.reject(new Error(typeof detail === 'string' ? detail : JSON.stringify(detail)))
  },
)

export async function get<T = any>(url: string, params?: any, cfg?: AxiosRequestConfig): Promise<T> {
  const r = await api.get<T>(url, { params, ...cfg })
  return r.data
}

export async function post<T = any>(url: string, data?: any, cfg?: AxiosRequestConfig): Promise<T> {
  const r = await api.post<T>(url, data, cfg)
  return r.data
}

export async function put<T = any>(url: string, data?: any): Promise<T> {
  const r = await api.put<T>(url, data)
  return r.data
}

export async function patch<T = any>(url: string, data?: any): Promise<T> {
  const r = await api.patch<T>(url, data)
  return r.data
}

export async function del<T = any>(url: string): Promise<T> {
  const r = await api.delete<T>(url)
  return r.data
}
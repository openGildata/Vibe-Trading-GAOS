const KEY = 'vq_auth_token'

export const getToken = (): string => localStorage.getItem(KEY) || ''
export const setToken = (t: string): void => localStorage.setItem(KEY, t)
export const clearToken = (): void => localStorage.removeItem(KEY)
export const vqToken = (): string => import.meta.env.VITE_VQ_TOKEN || ''
import axios, { AxiosError } from 'axios'

export const api = axios.create({ baseURL: import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000' })

api.interceptors.request.use((config) => {
  const token = localStorage.getItem('admin_access_token')
  if (token && !config.url?.endsWith('/api/admin/login')) config.headers.Authorization = `Bearer ${token}`
  return config
})

export function errorMessage(error: unknown): string {
  if (error instanceof AxiosError) {
    const data = error.response?.data as { message?: string; detail?: { message?: string } } | undefined
    if (!error.response) return '无法连接后端服务，请确认 Backend 已启动。'
    if (error.response.status >= 500) return data?.message || data?.detail?.message || '服务器认证配置错误。'
    return data?.message || data?.detail?.message || '请求失败，请稍后重试。'
  }
  return '发生未知错误，请稍后重试。'
}

export function errorCode(error: unknown): string | undefined {
  if (error instanceof AxiosError) {
    const data = error.response?.data as { code?: string; detail?: { code?: string } } | undefined
    return data?.code || data?.detail?.code
  }
  return undefined
}

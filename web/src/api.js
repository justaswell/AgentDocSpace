import axios from 'axios'
import { ElMessage } from 'element-plus'
import router from './router'

const api = axios.create({ baseURL: '/api/admin' })

api.interceptors.request.use((config) => {
  const token = localStorage.getItem('docspace_token')
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})

api.interceptors.response.use(
  (resp) => resp,
  (err) => {
    if (err.response?.status === 401) {
      localStorage.removeItem('docspace_token')
      localStorage.removeItem('docspace_user')
      router.push('/login')
    }
    const detail = err.response?.data?.detail
    const msg = detail?.message || detail || err.message || '请求失败'
    ElMessage.error(typeof msg === 'string' ? msg : JSON.stringify(msg))
    return Promise.reject(err)
  },
)


/**
 * Convert absolute asset URL to relative path so it goes through Vite proxy.
 * Backend returns e.g. http://localhost:54930/assets/1/14/0001.jpg?token=...
 * We strip the origin to get /assets/1/14/0001.jpg?token=...
 */
export function assetUrl(url) {
  if (!url) return ""
  try {
    const u = new URL(url, window.location.origin)
    return u.pathname + u.search
  } catch {
    return url
  }
}
export default api

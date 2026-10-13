export async function request(path, body) {
  const response = await fetch(`/api/account${path}`, {
    method: body === undefined ? 'GET' : 'POST',
    credentials: 'same-origin',
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store',
  })
  const data = await response.json()
  if (!response.ok) {
    const error = new Error(data.detail?.message || data.detail || '请求失败，请稍后重试')
    error.status = response.status
    error.application = data.detail?.application
    throw error
  }
  return data
}

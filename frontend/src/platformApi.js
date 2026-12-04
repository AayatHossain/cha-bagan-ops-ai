// Calls behind the platform dashboard (statement 14B, R13). Kept apart from api.js so the page stands on its own.

export async function fetchPlatformDashboard() {
  let response
  try {
    response = await fetch('/api/platform/dashboard')
  } catch {
    throw new Error('Cannot reach the backend: the platform API itself is down. Its dead-man\'s switch alert fires in Prometheus.')
  }
  const body = await response.json().catch(() => null)
  if (!response.ok) {
    throw new Error(body?.message ? `${body.message} ${body.detail ?? ''}` : `The backend answered ${response.status}.`)
  }
  return body
}

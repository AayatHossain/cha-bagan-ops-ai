// Calls to the backend. Every failure becomes an Error with a readable message.

async function getJson(path, options) {
  let response
  try {
    response = await fetch(path, options)
  } catch {
    throw new Error('Cannot reach the backend. Start it with: uvicorn chabagan.adapters.api:app --port 8000')
  }

  const body = await response.json().catch(() => null)
  if (!response.ok) {
    // The backend explains its errors as { error, message, detail }.
    const explained = body?.message
      ? `${body.message.replace(/\.?$/, '.')} ${body.detail ?? ''}`
      : `The backend answered ${response.status}.`
    throw new Error(explained)
  }
  return body
}

export const fetchDatasets = () => getJson('/api/datasets')

export const fetchObservation = (datasetId) => getJson(`/api/observe?dataset=${encodeURIComponent(datasetId)}`)

export const fetchAttribution = (datasetId) => getJson(`/api/attribute?dataset=${encodeURIComponent(datasetId)}`)

const sendJson = (method, path, body) =>
  getJson(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })

export const fetchAccounts = () => getJson('/api/accounts')

export const fetchSlo = () => getJson('/api/slo')

export const replayDataset = (datasetId, actor) => sendJson('POST', '/api/replays', { dataset: datasetId, actor })

export const fetchIncidents = (filters) => {
  const query = new URLSearchParams(Object.entries(filters).filter(([, value]) => value))
  return getJson(`/api/incidents?${query}`)
}

export const fetchIncident = (incidentId) => getJson(`/api/incidents/${encodeURIComponent(incidentId)}`)

export const postIncident = (incidentId, action, body) =>
  sendJson('POST', `/api/incidents/${encodeURIComponent(incidentId)}/${action}`, body)

export const patchIncident = (incidentId, body) =>
  sendJson('PATCH', `/api/incidents/${encodeURIComponent(incidentId)}`, body)

export const fetchAgentRuns = (incidentId) => getJson(`/api/incidents/${encodeURIComponent(incidentId)}/agent`)

export const startAgent = (incidentId, actor, policy) => postIncident(incidentId, 'agent', { actor, policy: policy || null })

export const takeOverRun = (runId, actor, reason) => sendJson('POST', `/api/agent/runs/${encodeURIComponent(runId)}/takeover`, { actor, reason })

export const setKillSwitch = (actor, on, reason) => sendJson('POST', '/api/agent/kill-switch', { actor, on, reason })

export const editPlan = (incidentId, planId, body) =>
  sendJson('POST', `/api/incidents/${encodeURIComponent(incidentId)}/plans/${encodeURIComponent(planId)}/edit`, body)

export const fetchObservations = (datasetId) => getJson(`/api/observations?dataset=${encodeURIComponent(datasetId)}`)

export const fetchChanges = (datasetId) => getJson(`/api/changes?dataset=${encodeURIComponent(datasetId)}`)

export const fetchCounterSlo = (datasetId) => getJson(`/api/counter-slo?dataset=${encodeURIComponent(datasetId)}`)

export const fetchCounterAttribution = (datasetId) => getJson(`/api/counter-attribution?dataset=${encodeURIComponent(datasetId)}`)

export function fetchTelemetryStatus() {
  return getJson('/api/telemetry/status')
}

export function fetchTelemetryChecks(datasetId) {
  return getJson(`/api/telemetry/checks?dataset=${encodeURIComponent(datasetId)}`)
}

// A problem typed into a form: the backend builds its telemetry from a stored scenario and saves it as a new dataset.
export const fetchProblemOptions = (baseDatasetId) => getJson(`/api/custom-problems/options?base=${encodeURIComponent(baseDatasetId)}`)

export const createProblem = (form) => sendJson('POST', '/api/custom-problems', form)

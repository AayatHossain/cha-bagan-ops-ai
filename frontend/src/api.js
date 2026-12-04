// Calls to the backend. Every failure becomes an Error with a readable message.

async function getJson(path) {
  let response
  try {
    response = await fetch(path)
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

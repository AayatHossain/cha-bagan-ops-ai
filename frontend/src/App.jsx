import { useEffect, useState } from 'react'
import { fetchDatasets, fetchObservation } from './api.js'
import OtherServices from './components/OtherServices.jsx'
import ServiceView from './components/ServiceView.jsx'
import TopBar from './components/TopBar.jsx'
import { localTime } from './format.js'
import { PLATFORM_READING, READING_LABELS } from './readings.js'

const REFRESH_MS = 5000

export default function App() {
  const [datasets, setDatasets] = useState([])
  const [datasetId, setDatasetId] = useState('')
  const [report, setReport] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    fetchDatasets()
      .then((list) => {
        setDatasets(list)
        setDatasetId(initialDatasetId(list))
      })
      .catch((problem) => setError(problem.message))
  }, [])

  // Re-fetch on a timer so an edit to config/slo.yaml shows up without a reload.
  useEffect(() => {
    if (!datasetId) return undefined
    let cancelled = false
    const load = () =>
      fetchObservation(datasetId)
        .then((result) => {
          if (cancelled) return
          setReport(result)
          setError('')
        })
        .catch((problem) => !cancelled && setError(problem.message))

    load()
    const timer = setInterval(load, REFRESH_MS)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [datasetId])

  const chooseDataset = (id) => {
    setDatasetId(id)
    window.history.replaceState(null, '', `?dataset=${id}`)
  }

  const current = report?.dataset.id === datasetId ? report : null

  return (
    <>
      <TopBar datasets={datasets} datasetId={datasetId} onChoose={chooseDataset} refreshSeconds={REFRESH_MS / 1000} />
      <main className="page">
        {error && (
          <p className="notice notice-error" role="alert">
            {error}
          </p>
        )}
        {!error && datasets.length === 0 && (
          <p className="notice">No telemetry is stored yet. Replay the fixtures with: python -m chabagan.ingest</p>
        )}
        {current?.services.map((service) => (
          <ServiceView key={service.service} service={service} missingHistory={current.missing_history} />
        ))}
        {current && <OtherServices services={current.other_services} />}
        {current && (
          <p className="footnote">
            Data reading: {READING_LABELS[current.dataset.reading] ?? current.dataset.reading} · evaluated at{' '}
            {localTime(current.evaluated_at, current.display_utc_offset)} · edit <code>config/slo.yaml</code> and this
            page recomputes within {REFRESH_MS / 1000} seconds.
          </p>
        )}
      </main>
    </>
  )
}

// A scenario can be linked to directly, for example /?dataset=corrected/B. The Part I data is reached this way too.
function initialDatasetId(datasets) {
  const requested = new URLSearchParams(window.location.search).get('dataset')
  if (datasets.some((dataset) => dataset.id === requested)) return requested
  const preferred = datasets.find((dataset) => dataset.reading === PLATFORM_READING) ?? datasets[0]
  return preferred?.id ?? ''
}

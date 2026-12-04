import { useEffect, useState } from 'react'
import { fetchAttribution, fetchDatasets, fetchObservation } from './api.js'
import AttributeView from './components/AttributeView.jsx'
import OtherServices from './components/OtherServices.jsx'
import ServiceView from './components/ServiceView.jsx'
import TopBar from './components/TopBar.jsx'
import { localTime } from './format.js'
import { PLATFORM_READING, READING_LABELS } from './readings.js'

const REFRESH_MS = 5000

// The stages that are built, and the backend call each one shows.
const STAGE_LOADERS = { observe: fetchObservation, attribute: fetchAttribution }

export default function App() {
  const [datasets, setDatasets] = useState([])
  const [datasetId, setDatasetId] = useState('')
  const [stage, setStage] = useState(initialStage)
  const [loaded, setLoaded] = useState(null) // { key, report }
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
  const key = `${stage}:${datasetId}`
  useEffect(() => {
    if (!datasetId) return undefined
    let cancelled = false
    const load = () =>
      STAGE_LOADERS[stage](datasetId)
        .then((report) => {
          if (cancelled) return
          setLoaded({ key, report })
          setError('')
        })
        .catch((problem) => !cancelled && setError(problem.message))

    load()
    const timer = setInterval(load, REFRESH_MS)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [datasetId, stage, key])

  const show = (nextDataset, nextStage) => {
    setDatasetId(nextDataset)
    setStage(nextStage)
    window.history.replaceState(null, '', `?dataset=${nextDataset}&stage=${nextStage}`)
  }

  const report = loaded?.key === key ? loaded.report : null

  return (
    <>
      <TopBar
        datasets={datasets}
        datasetId={datasetId}
        onChoose={(id) => show(id, stage)}
        stage={stage}
        builtStages={Object.keys(STAGE_LOADERS)}
        onStage={(next) => show(datasetId, next)}
        refreshSeconds={REFRESH_MS / 1000}
      />
      <main className="page">
        {error && (
          <p className="notice notice-error" role="alert">
            {error}
          </p>
        )}
        {!error && datasets.length === 0 && (
          <p className="notice">No telemetry is stored yet. Replay the fixtures with: python -m chabagan.ingest</p>
        )}
        {report && stage === 'observe' && <ObservePage report={report} />}
        {report && stage === 'attribute' && <AttributeView report={report} />}
        {report && (
          <p className="footnote">
            Data reading: {READING_LABELS[report.dataset.reading] ?? report.dataset.reading} · evaluated at{' '}
            {localTime(report.evaluated_at, report.display_utc_offset)} · edit <code>config/slo.yaml</code> and this
            page recomputes within {REFRESH_MS / 1000} seconds.
          </p>
        )}
      </main>
    </>
  )
}

function ObservePage({ report }) {
  return (
    <>
      {report.services.map((service) => (
        <ServiceView key={service.service} service={service} missingHistory={report.missing_history} />
      ))}
      <OtherServices services={report.other_services} />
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

function initialStage() {
  const requested = new URLSearchParams(window.location.search).get('stage')
  return requested in STAGE_LOADERS ? requested : 'observe'
}

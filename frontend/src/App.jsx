import { useEffect, useState } from 'react'
import { fetchAccounts, fetchAttribution, fetchDatasets, fetchObservation, fetchSlo } from './api.js'
import AttributeView from './components/AttributeView.jsx'
import CounterAttribution from './components/CounterAttribution.jsx'
import IncidentsView from './components/IncidentsView.jsx'
import LiveTelemetry from './components/LiveTelemetry.jsx'
import CounterData from './components/CounterData.jsx'
import CounterSlos from './components/CounterSlos.jsx'
import OtherServices from './components/OtherServices.jsx'
import PlatformDashboard from './components/PlatformDashboard.jsx'
import ServiceView from './components/ServiceView.jsx'
import TopBar from './components/TopBar.jsx'
import { localTime } from './format.js'
import { ALWAYS_LISTED, PLATFORM_READING, READING_LABELS } from './readings.js'

const REFRESH_MS = 5000

// The stages that are built, and the backend call each one shows.
const STAGE_LOADERS = { observe: fetchObservation, attribute: fetchAttribution }
const INCIDENTS = 'incidents'
const PLATFORM = 'platform'
const DEFAULT_ACTOR = 'sre-demo'

export default function App() {
  const [datasets, setDatasets] = useState([])
  const [datasetId, setDatasetId] = useState('')
  const [stage, setStage] = useState(initialStage)
  const [loaded, setLoaded] = useState(null) // { key, report }
  const [error, setError] = useState('')
  const [accounts, setAccounts] = useState([])
  const [actor, setActor] = useState(() => localStorage.getItem('actor') ?? DEFAULT_ACTOR)
  const [incidentId, setIncidentId] = useState(() => new URLSearchParams(window.location.search).get('incident'))
  const [utcOffset, setUtcOffset] = useState('+00:00')

  useEffect(() => {
    fetchAccounts()
      .then((found) => setAccounts(found.accounts))
      .catch((problem) => setError(problem.message))
    fetchSlo()
      .then((slo) => setUtcOffset(slo.display_utc_offset))
      .catch((problem) => setError(problem.message))
  }, [])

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
    if (!datasetId || stage === INCIDENTS || stage === PLATFORM) return undefined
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

  const show = (nextDataset, nextStage, nextIncident = null) => {
    setDatasetId(nextDataset)
    setStage(nextStage)
    setIncidentId(nextIncident)
    const incidentPart = nextIncident ? `&incident=${nextIncident}` : ''
    window.history.replaceState(null, '', `?dataset=${nextDataset}&stage=${nextStage}${incidentPart}`)
  }

  const chooseActor = (next) => {
    setActor(next)
    localStorage.setItem('actor', next)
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
        accounts={accounts}
        actor={actor}
        onActor={chooseActor}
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
        {report && stage === 'attribute' &&
          (ALWAYS_LISTED.includes(report.dataset.reading) ? (
            <CounterAttribution dataset={report.dataset} utcOffset={report.display_utc_offset} />
          ) : (
            <AttributeView report={report} />
          ))}
        {stage === PLATFORM && <PlatformDashboard />}
        {stage === INCIDENTS && (
          <IncidentsView
            datasetId={datasetId}
            actor={actor}
            incidentId={incidentId}
            onOpen={(id) => show(datasetId, INCIDENTS, id)}
            utcOffset={utcOffset}
          />
        )}
        {report && stage !== INCIDENTS && stage !== PLATFORM && (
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
  // Part II data has counters and no request rows: show what it holds instead of an empty request view.
  if (ALWAYS_LISTED.includes(report.dataset.reading)) {
    return (
      <>
        <CounterSlos dataset={report.dataset} utcOffset={report.display_utc_offset} />
        <LiveTelemetry dataset={report.dataset} />
        <CounterData dataset={report.dataset} utcOffset={report.display_utc_offset} />
      </>
    )
  }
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
  return requested in STAGE_LOADERS || requested === INCIDENTS || requested === PLATFORM ? requested : 'observe'
}

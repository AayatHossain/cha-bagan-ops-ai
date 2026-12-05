import { useEffect, useState } from 'react'
import { fetchAccounts, fetchAttribution, fetchDatasets, fetchObservation, fetchSlo } from './api.js'
import AttributeView from './components/AttributeView.jsx'
import CounterAttribution from './components/CounterAttribution.jsx'
import IncidentsView from './components/IncidentsView.jsx'
import ObservePage from './components/ObservePage.jsx'
import PlatformDashboard from './components/PlatformDashboard.jsx'
import TopBar from './components/TopBar.jsx'
import Walkthrough from './components/Walkthrough.jsx'
import { localTime } from './format.js'
import { ALWAYS_LISTED, PLATFORM_READING, READING_LABELS } from './readings.js'

const REFRESH_MS = 5000

// The stages that are built, and the backend call each one shows.
const STAGE_LOADERS = { observe: fetchObservation, attribute: fetchAttribution }
const INCIDENTS = 'incidents'
const PLATFORM = 'platform'
const WALKTHROUGH = 'walkthrough'
const OWN_PAGES = [INCIDENTS, PLATFORM, WALKTHROUGH] // pages that load their own data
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

  // A problem made from the Walkthrough's form is a new dataset: list it, then open it at step 1.
  const openMadeProblem = (madeId) =>
    fetchDatasets()
      .then((list) => {
        setDatasets(list)
        show(madeId, WALKTHROUGH)
      })
      .catch((problem) => setError(problem.message))

  // Re-fetch on a timer so an edit to config/slo.yaml shows up without a reload.
  const key = `${stage}:${datasetId}`
  useEffect(() => {
    if (!datasetId || OWN_PAGES.includes(stage)) return undefined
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
        {stage === WALKTHROUGH && datasets.some((item) => item.id === datasetId) && (
          <Walkthrough
            key={datasetId}
            dataset={datasets.find((item) => item.id === datasetId)}
            actor={actor}
            utcOffset={utcOffset}
            problemBase={problemBase(datasets, datasetId)}
            onProblemMade={openMadeProblem}
          />
        )}
        {stage === INCIDENTS && (
          <IncidentsView
            datasetId={datasetId}
            actor={actor}
            incidentId={incidentId}
            onOpen={(id) => show(datasetId, INCIDENTS, id)}
            utcOffset={utcOffset}
          />
        )}
        {report && !OWN_PAGES.includes(stage) && (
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

// A scenario can be linked to directly, for example /?dataset=corrected/B. The Part I data is reached this way too.
function initialDatasetId(datasets) {
  const requested = new URLSearchParams(window.location.search).get('dataset')
  if (datasets.some((dataset) => dataset.id === requested)) return requested
  const preferred = datasets.find((dataset) => dataset.reading === PLATFORM_READING) ?? datasets[0]
  return preferred?.id ?? ''
}

// A made-up problem reuses a scenario's traffic: the one open, unless it is Part II data (counters only, no request rows).
function problemBase(datasets, datasetId) {
  const open = datasets.find((dataset) => dataset.id === datasetId)
  if (open && !ALWAYS_LISTED.includes(open.reading)) return open.id
  return datasets.find((dataset) => dataset.reading === PLATFORM_READING)?.id ?? ''
}

function initialStage() {
  const requested = new URLSearchParams(window.location.search).get('stage')
  return requested in STAGE_LOADERS || OWN_PAGES.includes(requested) ? requested : WALKTHROUGH
}

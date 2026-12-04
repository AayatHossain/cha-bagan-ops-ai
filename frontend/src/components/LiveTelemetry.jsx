import { useEffect, useState } from 'react'
import { fetchTelemetryChecks, fetchTelemetryStatus } from '../api.js'
import Status from './Status.jsx'

const OUTCOME_KINDS = { ok: 'good', gap: 'review', fault: 'critical' }
const SIGNALS = { counters: 'Counters (Prometheus)', logs: 'Logs (Loki)', traces: 'Traces (Tempo)' }

// R7 and R9: where each signal came from, what the pipeline did to it, and how well the signals join.
export default function LiveTelemetry({ dataset }) {
  const [status, setStatus] = useState(null)
  const [checks, setChecks] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    Promise.all([fetchTelemetryStatus(), fetchTelemetryChecks(dataset.id)])
      .then(([foundStatus, foundChecks]) => {
        setStatus(foundStatus)
        setChecks(foundChecks)
        setError('')
      })
      .catch((problem) => setError(problem.message))
  }, [dataset.id])

  if (error) return <p className="notice notice-error">{error}</p>
  if (!status || !checks) return null
  const down = Object.entries(status.backends).filter(([, up]) => !up).map(([name]) => name)
  const degraded = down.length > 0 || Object.values(checks.sources).some((source) => source.source === 'stored' && status.source === 'live')

  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Telemetry pipeline</h2>
        <p className="muted">
          {status.source === 'live'
            ? 'Read by query from the running backends, through a real OpenTelemetry Collector.'
            : 'Read from the stored fixture files. Set source: live in config/telemetry.yaml to read the running backends.'}
        </p>
        {status.source === 'live' && (
          <Status kind={degraded ? 'critical' : 'good'} badge>
            {degraded ? `Degraded${down.length ? `: ${down.join(', ')} down` : ''}` : 'All backends up'}
          </Status>
        )}
      </div>
      <div className="section">
        <p className="section-label">Where each signal came from</p>
        <ul className="plain-list">
          {Object.entries(checks.sources).map(([signal, source]) => (
            <li key={signal}>
              {SIGNALS[signal]}: <strong>{source.source}</strong>
              {source.records !== undefined && ` · ${source.records} records`}
              {source.reason && <span className="muted"> · {source.reason}</span>}
            </li>
          ))}
        </ul>
        {status.query_budget && (
          <p className="muted">
            The platform's own query load: {status.query_budget.used} of {status.query_budget.per_minute} queries in the last minute.
          </p>
        )}
      </div>
      <CheckList title="What the pipeline did (R7)" items={checks.pipeline} />
      <CheckList title="How the signals join (R9)" items={checks.joins} />
      {checks.queries.length > 0 && (
        <div className="section">
          <p className="section-label">Latest queries sent</p>
          <ul className="plain-list">
            {checks.queries.slice(-8).map((query) => (
              <li key={`${query.at}-${query.query}`}>
                {query.backend}: <code>{query.query}</code> · {query.ok ? `${Math.round(query.seconds * 1000)} ms` : 'failed'}{' '}
                <a href={query.url} target="_blank" rel="noreferrer">
                  open
                </a>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

function CheckList({ title, items }) {
  return (
    <div className="section">
      <p className="section-label">{title}</p>
      <ul className="plain-list">
        {items.map((item) => (
          <li key={item.name}>
            <Status kind={OUTCOME_KINDS[item.outcome]}>{item.name}</Status> {item.detail}
            {item.record_count > 0 && item.outcome !== 'ok' && (
              <span className="muted"> ({item.records.join(', ')}{item.record_count > item.records.length ? ', …' : ''})</span>
            )}
          </li>
        ))}
      </ul>
    </div>
  )
}

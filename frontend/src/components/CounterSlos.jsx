import { useEffect, useState } from 'react'
import { fetchCounterSlo } from '../api.js'
import { localTime, percent } from '../format.js'
import Status from './Status.jsx'

const STATUS_KINDS = { page: 'critical', ticket: 'review', warning: 'review', 'no-data': 'neutral', ok: 'good' }

// R8: every counter SLO judged minute by minute over 72 hours, with when each alert fired and cleared.
export default function CounterSlos({ dataset, utcOffset }) {
  const [report, setReport] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    fetchCounterSlo(dataset.id).then(setReport).catch((problem) => setError(problem.message))
  }, [dataset.id])

  if (error) return <p className="notice notice-error">{error}</p>
  if (!report) return null
  const when = (value) => (value ? localTime(value, utcOffset) : 'still firing at the end')
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">SLOs over 72 hours</h2>
        <p className="muted">
          Read from the one-minute counters and judged minute by minute with the burn-rate ladder. Resets are handled, a scrape gap
          raises a no-data alert, and a window with too few requests never pages. Export:{' '}
          <a href="/api/slo/export?format=openslo">OpenSLO</a> · <a href="/api/slo/export?format=prometheus">Prometheus rules</a>
        </p>
      </div>
      {report.results.map((result) => (
        <div key={result.sli_id + (result.label ?? '')} className="section">
          <p className="badges">
            <strong>
              {result.sli_id}
              {result.label ? ` · ${result.label}` : ''}
            </strong>
            <Status kind={STATUS_KINDS[result.status] ?? 'neutral'} badge>
              {result.status}
            </Status>
            <span className="muted">
              {result.kind}, objective {percent(result.objective, 1)}, {result.budgeting}
            </span>
          </p>
          <p>
            {percent(result.error_rate, 3)} bad over 72 hours · {(result.budget_consumed * 100).toFixed(0)}% of the budget those hours allow ·
            burn now {Object.entries(result.burn_now).map(([name, value]) => `${name} ${value}×`).join(', ')}
          </p>
          {result.onset && <p className="muted">The latest fast burn began at {localTime(result.onset, utcOffset)}.</p>}
          {result.guarded_minutes > 0 && (
            <p className="muted">Low-traffic guard: {result.guarded_minutes} minutes where a tier would have fired on too few requests.</p>
          )}
          {result.alerts.length > 0 && (
            <ul className="plain-list">
              {result.alerts.slice(-6).map((alert) => (
                <li key={alert.name + alert.start}>
                  <strong>{alert.name}</strong> ({alert.action}): {localTime(alert.start, utcOffset)} → {when(alert.end)}
                </li>
              ))}
            </ul>
          )}
        </div>
      ))}
    </div>
  )
}

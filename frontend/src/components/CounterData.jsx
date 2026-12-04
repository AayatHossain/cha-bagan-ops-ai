import { useEffect, useState } from 'react'
import { fetchChanges, fetchObservations } from '../api.js'
import { localTime } from '../format.js'

const SOURCE_LABELS = { git: 'Git', gitops: 'GitOps', k8s_audit: 'Kubernetes audit', feature_flag: 'Feature flag' }

// Part II datasets: 72 hours of one-minute counters, OTLP traces and logs, and changes from four sources. No request rows.
export default function CounterData({ dataset, utcOffset }) {
  const [observations, setObservations] = useState(null)
  const [changes, setChanges] = useState([])
  const [error, setError] = useState('')

  useEffect(() => {
    Promise.all([fetchObservations(dataset.id), fetchChanges(dataset.id)])
      .then(([found, events]) => {
        setObservations(found)
        setChanges(events)
      })
      .catch((problem) => setError(problem.message))
  }, [dataset.id])

  if (error) return <p className="notice notice-error">{error}</p>
  if (!observations) return null
  const counters = observations.counters
  const gaps = Math.max(0, ...counters.map((series) => series.gaps))
  const context = observations.context
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">What this dataset holds</h2>
        <p className="muted">
          {counters.length} series at one point a minute ({counters[0]?.points ?? 0} points each, up to {gaps} missing in a scrape gap),{' '}
          {observations.trace_spans.length} spans, {observations.log_lines.length} log lines, {changes.length} changes. No request rows:
          the indicator is read from the counters.
        </p>
      </div>
      <div className="section">
        <p className="section-label">Environment</p>
        <p>
          Mesh mode {context.mesh_mode ?? 'unknown'} · protocol {context.protocol ?? 'unknown'} · controllers{' '}
          {(context.controllers ?? []).map((item) => `${item.name} on ${item.path}${item.self_heal ? ' (self-heal)' : ''}${item.interval ? ` every ${item.interval}` : ''}`).join(', ') || 'none'}
        </p>
        {(context.sync_windows ?? []).map((window) => (
          <p key={window.schedule} className="muted">
            Sync window: {window.kind} {window.schedule} for {window.duration} ({window.timezone}){window.active_at_end ? ', active at the end of the data' : ''}
          </p>
        ))}
        {(context.waypoints ?? []).map((waypoint) => (
          <p key={waypoint.name} className="muted">
            Waypoint {waypoint.name} for {waypoint.for}, shared by {waypoint.callers.join(', ')}
          </p>
        ))}
        <p className="muted">Proxy stats collected: {(context.proxy_stats_matcher?.inclusionRegexps ?? []).join(', ') || 'not stated'}</p>
      </div>
      <div className="section">
        <p className="section-label">Changes from every source, oldest first</p>
        <div className="table-wrap">
          <table className="changes-table">
            <thead>
              <tr>
                <th>When</th>
                <th>Source</th>
                <th>Who</th>
                <th>What</th>
                <th>Change</th>
              </tr>
            </thead>
            <tbody>
              {changes.map((change) => (
                <tr key={change.id}>
                  <td>{localTime(change.at, utcOffset)}</td>
                  <td>{SOURCE_LABELS[change.source] ?? change.source}</td>
                  <td>{change.actor ?? 'unknown'}</td>
                  <td>
                    <code>{change.target}</code>
                    {change.field ? <> · <code>{change.field}</code></> : null}
                  </td>
                  <td>
                    {change.previous || change.current ? `${change.previous ?? '?'} → ${change.current ?? '?'}` : ''} {change.message}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      <div className="section">
        <p className="section-label">Counters</p>
        <ul className="plain-list">
          {counters.map((series) => (
            <li key={series.id}>
              <code>{series.name}</code> {Object.entries(series.labels).map(([key, value]) => `${key}=${value}`).join(' ')} · {series.kind}, last{' '}
              {series.last ?? 'none'}
              {series.gaps ? `, ${series.gaps} missing` : ''}
            </li>
          ))}
        </ul>
      </div>
    </div>
  )
}

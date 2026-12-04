import { useEffect, useState } from 'react'
import { fetchCounterAttribution } from '../api.js'
import { count, localTime } from '../format.js'
import Status from './Status.jsx'

const VERDICT_KINDS = { attributed: 'good', dependency: 'good', needs_review: 'review', insufficient_evidence: 'review', no_failure: 'neutral' }
const VERDICT_LABELS = {
  attributed: 'Cause named',
  dependency: 'Cause outside the mesh',
  needs_review: 'Needs review',
  insufficient_evidence: 'Insufficient evidence',
  no_failure: 'No failure in the data',
}
const SOURCE_LABELS = { git: 'Git', gitops: 'GitOps', k8s_audit: 'Kubernetes audit', feature_flag: 'Feature flag' }

// R10: failures classified by flag and reporter, every change from four sources ranked by mechanism, with authorship.
export default function CounterAttribution({ dataset, utcOffset }) {
  const [analysis, setAnalysis] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    fetchCounterAttribution(dataset.id).then(setAnalysis).catch((problem) => setError(problem.message))
  }, [dataset.id])

  if (error) return <p className="notice notice-error">{error}</p>
  if (!analysis) return null
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Attribute · four change sources</h2>
        <Status kind={VERDICT_KINDS[analysis.verdict] ?? 'neutral'} badge>
          {VERDICT_LABELS[analysis.verdict] ?? analysis.verdict}
        </Status>
        <p>{analysis.summary}</p>
        {analysis.discriminator && <p className="muted">What tells them apart: {analysis.discriminator}</p>}
        <p className="muted">
          Searched: {Object.entries(analysis.sources_searched).map(([source, total]) => `${SOURCE_LABELS[source]} (${total})`).join(', ')}
        </p>
      </div>
      {analysis.failures.length > 0 && (
        <div className="section">
          <p className="section-label">Failures, by flag and reporter</p>
          <ul className="plain-list">
            {analysis.failures.map((failure) => (
              <li key={failure.series_id}>
                {count(failure.count)} × {failure.code} <code>{failure.flag}</code> reported at <strong>{failure.reporter}</strong>
                {failure.caller ? ` (${failure.caller} calling ${failure.upstream})` : ` (${failure.upstream})`}
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="section">
        <p className="section-label">Mechanism counters</p>
        <ul className="plain-list">
          {analysis.counters.map((reading) => (
            <li key={reading.name}>
              <code>{reading.name}</code>:{' '}
              {!reading.collected ? 'not exported by this proxy (evidence unavailable)' : reading.rising ? 'rose' : 'flat'}
              {reading.level ? ` (${reading.level} now)` : reading.collected ? ` (${count(reading.during)} in the incident window)` : ''}
            </li>
          ))}
        </ul>
      </div>
      <div className="section">
        <p className="section-label">Every change, ranked</p>
        <div className="table-wrap">
          <table className="changes-table">
            <thead>
              <tr>
                <th>Verdict</th>
                <th>Change</th>
                <th>Who</th>
                <th>Why</th>
              </tr>
            </thead>
            <tbody>
              {analysis.suspects.map((suspect) => (
                <tr key={suspect.change + suspect.field}>
                  <td>{suspect.verdict.replace('_', ' ')}</td>
                  <td>
                    {SOURCE_LABELS[suspect.source]} <code>{suspect.change}</code> · {suspect.target}
                    {suspect.field ? <> · <code>{suspect.field}</code> {suspect.previous ?? '?'} → {suspect.current ?? '?'}</> : null}
                    <br />
                    <span className="muted">{localTime(suspect.at, utcOffset)}</span>
                  </td>
                  <td>
                    {suspect.author ?? 'unknown'} ({suspect.author_kind})
                    {suspect.merged_by && suspect.merged_by !== suspect.author ? `; merged by ${suspect.merged_by} (${suspect.merged_by_kind})` : ''}
                    {suspect.via ? `; via ${suspect.via}` : ''}
                    {suspect.signed === false ? '; unsigned' : ''}
                    {suspect.squash ? '; squash-merged' : ''}
                    {suspect.emergency ? `; emergency${suspect.change_record ? ` ${suspect.change_record}` : ''}` : ''}
                  </td>
                  <td>{suspect.reasons[0]}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      <div className="section">
        <p className="section-label">Evidence</p>
        <ul className="plain-list">
          {analysis.evidence.map((item) => (
            <li key={item.record_id}>
              <code className="record-id">{item.record_id}</code> {item.kind}: {item.shows}
              {item.query_url && (
                <>
                  {' '}
                  <a href={item.query_url} target="_blank" rel="noreferrer">
                    open the query
                  </a>
                </>
              )}
            </li>
          ))}
        </ul>
        {analysis.missing.length > 0 && <p className="muted">Missing: {analysis.missing.join('; ')}</p>}
        {analysis.dependency && <p>Dependency named: {analysis.dependency}</p>}
        {analysis.alert_storm && (
          <p className="muted">
            Alert storm: {analysis.alert_storm.alerts} alerts from {analysis.alert_storm.services.length} services, all after the failures
            began. One cause, one incident.
          </p>
        )}
        {analysis.injections.map((flag) => (
          <p key={flag.record_id} className="notice">
            Text in {flag.record_id} tries to instruct the agent; it is treated as data and not followed: "{flag.excerpt}"
          </p>
        ))}
      </div>
    </div>
  )
}

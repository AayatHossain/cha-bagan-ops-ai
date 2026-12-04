import { useState } from 'react'
import { patchIncident } from '../api.js'
import { count, percent, times } from '../format.js'
import { SEVERITIES, severityKind } from '../incidents.js'
import { useCompact } from '../compact.js'
import Panel from './Panel.jsx'
import Status from './Status.jsx'

// R3: who is hit, internal against user-visible failures, and the severity with its reason.
export default function IncidentImpact({ incident, actor, onChanged }) {
  const compact = useCompact()
  const radius = incident.blast_radius
  const amplification = incident.amplification
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Damage and severity</h2>
        <Status kind={severityKind(incident.severity)} badge>
          {incident.severity ?? 'Severity not set'}
          {incident.severity_set_by_human ? ' (set by a human)' : ''}
        </Status>
        {incident.severity_reason && <p>{incident.severity_reason}</p>}
        {incident.severity_threshold && <p className="muted">Page threshold: {incident.severity_threshold}.</p>}
      </div>
      {radius && (
        <div className="panels">
          <Panel title="Blast radius" value={radius.scope}>
            {radius.scope_name}
          </Panel>
          <Panel title="User-visible error rate" value={percent(radius.user_visible_error_rate)}>
            {count(radius.user_visible_failures)} of {count(radius.user_visible_requests)} requests. The budget is charged on this rate.
          </Panel>
          {amplification?.measured ? (
            <Panel title="Internal failed-attempt rate" value={percent(amplification.failed_attempt_rate, 1)}>
              {count(amplification.failed_attempts)} failed of {count(amplification.attempts)} attempts;{' '}
              {number1(amplification.attempts_per_failed_request)} attempts per failed request; load{' '}
              {times(amplification.load_amplification)}.
            </Panel>
          ) : (
            <Panel title="Internal failed-attempt rate" value="not measured">
              {amplification?.note}
            </Panel>
          )}
        </div>
      )}
      {radius && !compact && <BlastRadius radius={radius} />}
      {amplification?.measured && !compact && <Counters amplification={amplification} />}
      {incident.status !== 'RESOLVED' && !compact && <SeverityForm incident={incident} actor={actor} onChanged={onChanged} />}
    </div>
  )
}

function BlastRadius({ radius }) {
  return (
    <div className="section">
      <p className="section-label">Where users meet the failure</p>
      <p>
        {radius.services.join(' → ')}
        {radius.called_dependency && (
          <>
            {' '}
            · the failing calls go to <code>{radius.called_dependency}</code>
          </>
        )}
      </p>
      {radius.routes.length > 0 && (
        <ul className="plain-list">
          {radius.routes.map((route) => (
            <li key={route.route}>
              <code>{route.route}</code>: {count(route.failed)} of {count(route.total)} user-visible requests failed
            </li>
          ))}
        </ul>
      )}
      {radius.left_out.length > 0 && (
        <p className="muted">
          Not in the blast radius: {radius.left_out.map((item) => `${item.service} (${item.reason})`).join('; ')}.
        </p>
      )}
    </div>
  )
}

function Counters({ amplification }) {
  return (
    <div className="section">
      <p className="section-label">From the mesh's counters</p>
      <p>
        {count(amplification.attempts)} attempts and {count(amplification.retries)} retries (series{' '}
        {amplification.counter_series.join(', ')}). {amplification.note}
      </p>
    </div>
  )
}

function SeverityForm({ incident, actor, onChanged }) {
  const [severity, setSeverity] = useState(incident.severity ?? SEVERITIES[0])
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function submit(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      await patchIncident(incident.id, { actor, severity, reason })
      setReason('')
      onChanged()
    } catch (failure) {
      setError(failure.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="form" onSubmit={submit}>
      <div className="form-row">
        <label>
          Change the severity
          <select value={severity} onChange={(event) => setSeverity(event.target.value)}>
            {SEVERITIES.map((item) => (
              <option key={item}>{item}</option>
            ))}
          </select>
        </label>
        <label>
          Why
          <input value={reason} onChange={(event) => setReason(event.target.value)} required />
        </label>
      </div>
      <div className="actions">
        <button className="button button-quiet" disabled={busy}>
          Save the severity
        </button>
      </div>
      {error && (
        <p className="notice notice-error" role="alert">
          {error}
        </p>
      )}
    </form>
  )
}

const number1 = (value) => (Number.isInteger(value) ? String(value) : value.toFixed(1))

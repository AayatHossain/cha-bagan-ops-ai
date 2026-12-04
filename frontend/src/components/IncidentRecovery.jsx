import { useState } from 'react'
import { postIncident } from '../api.js'
import { count, percent } from '../format.js'
import Status from './Status.jsx'

// R5 and R6: the measurement after each action, then a person's closure with the error budget used.
export default function IncidentRecovery({ incident, actor, onChanged }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [reason, setReason] = useState('')

  async function send(action, body) {
    setBusy(true)
    setError('')
    try {
      await postIncident(incident.id, action, { actor, ...body })
      setReason('')
      onChanged()
    } catch (failure) {
      setError(failure.message)
    } finally {
      setBusy(false)
    }
  }

  const resolved = incident.status === 'RESOLVED'
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Recovery and closure</h2>
        <p className="muted">
          A successful action is not a recovery. After each action the next window is measured with the same calculation, and
          only a measured recovery lets a person close the incident.
        </p>
      </div>
      {incident.verifications.length === 0 && <p className="section muted">Nothing measured yet: no action has run.</p>}
      {incident.verifications.map((check) => (
        <Measurement key={check.number} check={check} />
      ))}
      {incident.closures.map((closure) => (
        <Closure key={closure.at} closure={closure} />
      ))}
      <div className="section">
        <div className="actions">
          {incident.status === 'VERIFYING' && !incident.recovery_verified && (
            <button className="button button-quiet" disabled={busy} onClick={() => send('verification', {})}>
              Measure again
            </button>
          )}
          {!resolved && (
            <>
              <input className="reason-input" placeholder="Closing note (optional)" value={reason} onChange={(event) => setReason(event.target.value)} />
              <button className={incident.recovery_verified ? 'button' : 'button button-quiet'} disabled={busy} onClick={() => send('closure', { reason })}>
                Close the incident
              </button>
            </>
          )}
          {resolved && (
            <>
              <input className="reason-input" placeholder="What came back?" value={reason} onChange={(event) => setReason(event.target.value)} />
              <button className="button button-quiet" disabled={busy || !reason} onClick={() => send('reopen', { reason })}>
                Reopen
              </button>
            </>
          )}
        </div>
        {error && (
          <p className="notice notice-error" role="alert">
            {error}
          </p>
        )}
      </div>
    </div>
  )
}

function Measurement({ check }) {
  return (
    <div className="section">
      <p className="badges">
        <strong>Measurement {check.number}</strong>
        <Status kind={check.recovered ? 'good' : 'critical'} badge>
          {check.recovered ? 'recovered' : 'not recovered'}
        </Status>
        {check.simulated && <span className="muted">simulated window</span>}
      </p>
      <p>
        {count(check.user_visible_errors)} of {count(check.user_visible_total)} user-visible requests failed (
        {percent(check.error_rate)}), burn rate {check.burn_rate.toFixed(2)}×; recovered means at or below{' '}
        {check.threshold}×.
      </p>
      <p className="muted">
        {check.cause_removed ? 'The cause was removed.' : 'The cause is still in place.'}{' '}
        {check.healed ? `The failing ${check.healed.replace('_', '-')} requests are gone.` : 'No failing requests were removed.'}{' '}
        Window <code>{check.dataset_id}</code>.
      </p>
    </div>
  )
}

function Closure({ closure }) {
  const budget = closure.budget_used
  return (
    <div className="section">
      <p className="badges">
        <strong>Closed by {closure.by}</strong>
        <Status kind="good" badge>
          resolved
        </Status>
      </p>
      <p>
        Error budget used by this incident: <strong>{percent(budget.consumed_fraction)}</strong> ({count(budget.failed_requests)}{' '}
        failed requests of a 30-day budget of {count(budget.budget_requests)}).
      </p>
      {closure.reason && <p className="muted">Note: {closure.reason}</p>}
    </div>
  )
}

import { useState } from 'react'
import { postIncident } from '../api.js'
import { count, localTime } from '../format.js'
import Status from './Status.jsx'

const VERDICTS = {
  recovered: { kind: 'good', label: 'Recovered' },
  wait_for_hold: { kind: 'review', label: 'Waiting for the hold period' },
  metastable: { kind: 'critical', label: 'Cause removed, symptom persists' },
  cause_present: { kind: 'review', label: 'Cause not removed' },
}
const SYMPTOM_STATES = { resolved: 'resolved', holding: 'holding', persists: 'persists', too_early: 'too early to tell', no_data: 'no data' }

// R12: "cause removed" and "symptom resolved" are two facts, shown and recorded apart.
export default function TwoPartCheck({ incident, actor, utcOffset, onChanged }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const removal = incident.cause_removal
  const symptom = incident.symptom
  const verdict = incident.two_part && VERDICTS[incident.two_part.verdict]

  async function checkAgain() {
    setBusy(true)
    setError('')
    try {
      await postIncident(incident.id, 'two-part-check', { actor })
      onChanged()
    } catch (failure) {
      setError(failure.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Cause removed? Symptom resolved?</h2>
        <p className="muted">
          Two separate facts. Undoing the change does not prove the users recovered: the indicator has to stay low for a hold
          period, measured with the same counter SLO evaluator.
        </p>
        {verdict && (
          <Status kind={verdict.kind} badge>
            {verdict.label}
          </Status>
        )}
      </div>
      {!removal && <p className="section muted">Not checked yet.</p>}
      {removal && (
        <div className="section">
          <h3 className="section-title">1. Cause removed</h3>
          <p>
            <strong>{removal.removed ? 'Yes.' : 'No.'}</strong> {removal.note}
          </p>
          {removal.by && (
            <p className="muted">
              {removal.by} by {removal.by_actor}
              {removal.merged_by && removal.merged_by !== removal.by_actor && `, merged by ${removal.merged_by}`} at{' '}
              {localTime(removal.removed_at, utcOffset)}
              {removal.synced_at && `; live since ${localTime(removal.synced_at, utcOffset)} (${removal.synced_by})`}
              {removal.undone_by && `; undone by ${removal.undone_by}`}
            </p>
          )}
          <ul>
            {removal.fields.map((field) => (
              <li key={field.field}>
                <code>{field.field}</code>: the cause set {field.cause_set}, now {field.now}
              </li>
            ))}
          </ul>
        </div>
      )}
      {symptom && (
        <div className="section">
          <h3 className="section-title">2. Symptom resolved</h3>
          <p>
            <strong>{SYMPTOM_STATES[symptom.state]}.</strong> Since {localTime(symptom.since, utcOffset)}: {count(symptom.failed_since)} of{' '}
            {count(symptom.total_since)} requests failed over {symptom.minutes_measured} minutes. {symptom.window_minutes}-minute burn now{' '}
            {symptom.burn_now.toFixed(1)}x (resolved at or below {symptom.threshold}x, held for {symptom.hold_minutes} minutes; held{' '}
            {symptom.minutes_held}).
          </p>
          {incident.two_part.mechanism_after_fix.length > 0 && (
            <p className="muted">
              After the fix:{' '}
              {incident.two_part.mechanism_after_fix.map((item) => `${item.counter} +${count(item.after_fix)}`).join(', ')}
            </p>
          )}
          <p>{incident.two_part.summary}</p>
        </div>
      )}
      <div className="section">
        <div className="actions">
          <button type="button" className="button button-quiet" disabled={busy} onClick={checkAgain}>
            Check both again
          </button>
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

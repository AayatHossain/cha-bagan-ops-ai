import { count } from '../format.js'
import { CAUSE_STATES } from '../incidents.js'
import { useCompact } from '../compact.js'
import CauseReview from './CauseReview.jsx'
import Status from './Status.jsx'

// The cause as recorded on the incident: the platform's proposal, or what a human confirmed or named.
export default function IncidentCause({ incident, actor, onChanged }) {
  const compact = useCompact()
  const lead = incident.lead !== null ? incident.findings[incident.lead] : null
  const others = incident.findings.filter((_, index) => index !== incident.lead)
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Cause</h2>
        <Status kind={incident.cause ? (incident.cause_state === 'proposed' ? 'review' : 'good') : 'review'} badge>
          {CAUSE_STATES[incident.cause_state]}
        </Status>
        {incident.reasoning && <p className="muted">{readBy(incident.reasoning)}</p>}
      </div>
      {incident.cause ? <CauseFacts cause={incident.cause} /> : <p className="card-foot">{lead?.review_reason ?? 'No finding explains the failures.'}</p>}
      <CauseReview incident={incident} actor={actor} onChanged={onChanged} />
      {lead && <LeadFinding finding={lead} compact={compact} />}
      {others.length > 0 && !compact && (
        <div className="section">
          <p className="section-label">Other failures in the same telemetry</p>
          <ul className="plain-list">
            {others.map((finding) => (
              <li key={finding.summary}>{finding.summary}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

export function CauseFacts({ cause }) {
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Object</th>
            <th>Field</th>
            <th>Previous → current</th>
            <th>Change</th>
            <th>Author</th>
          </tr>
        </thead>
        <tbody>
          {cause.fields.map((field) => (
            <tr key={field.field}>
              <td>
                <code>{cause.object}</code>
              </td>
              <td>
                <code>{field.field}</code>
              </td>
              <td>
                <code>
                  {field.previous_value} → {field.current_value}
                </code>
              </td>
              <td>
                <code>{cause.change_event}</code>
              </td>
              <td>{cause.author ?? 'the platform'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function LeadFinding({ finding, compact }) {
  const limit = compact ? 2 : undefined
  return (
    <>
      <div className="section">
        <p className="section-label">
          What failed: {count(finding.failed)} of {count(finding.total)} {finding.population.replace('_', '-')} requests
        </p>
        <p>{finding.summary}</p>
        {finding.narrative && !compact && <p className="muted">The model's account: {finding.narrative}</p>}
      </div>
      {finding.evidence.length > 0 && (
        <div className="section">
          <p className="section-label">Evidence</p>
          <ul className="plain-list">
            {finding.evidence.map((item) => (
              <li key={item.record_id}>
                <code className="record-id">{item.record_id}</code> {item.kind}: {item.shows}
              </li>
            ))}
          </ul>
        </div>
      )}
      {finding.ruled_out.length > 0 && (
        <div className="section">
          <p className="section-label">Ruled out</p>
          <ul className="plain-list">
            {finding.ruled_out.slice(0, limit).map((item) => (
              <li key={item.alternative}>
                <strong>{item.alternative}:</strong> {item.reason}
              </li>
            ))}
          </ul>
        </div>
      )}
      {(finding.unknowns.length > 0 || finding.missing.length > 0) && (
        <div className="section">
          <p className="section-label">Still unknown</p>
          <ul className="plain-list">
            {[...finding.unknowns, ...finding.missing.map((item) => `Missing: ${item}`)].slice(0, limit).map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
      )}
    </>
  )
}

function readBy(reasoning) {
  if (reasoning.failure) return `The reasoning step was unavailable (${reasoning.failure}); the rules read the evidence.`
  if (reasoning.model) return `Proposed by ${reasoning.model}, checked by the rules.`
  return 'Read by the rules.'
}

import Status from './Status.jsx'

// How the model read the intent behind a change, in words.
const INTENTS = {
  deliberate_mitigation: 'a deliberate mitigation',
  routine_change: 'a routine change',
  automated_rollout: 'an automated rollout',
  likely_mistake: 'likely a mistake',
  unclear: 'unclear',
}

// The model's own account of a finding. It is advice: the checks below it decide the verdict.
export function ModelReading({ proposal, cause }) {
  const open = [...proposal.unknowns, ...proposal.missing]
  return (
    <div className="section">
      <h3 className="section-title">The model&rsquo;s reading</h3>
      {proposal.narrative && <p>{proposal.narrative}</p>}
      {proposal.cause && !sameChange(proposal.cause, cause) && <ProposedCause cause={proposal.cause} />}
      {proposal.intent && (
        <p>
          <strong>Intent of the change: {INTENTS[proposal.intent.reading]}.</strong> {proposal.intent.reason}{' '}
          <span className="muted">This is advice for the operator. No rule relies on it.</span>
        </p>
      )}
      {proposal.ruled_out.length > 0 && (
        <>
          <p className="section-label">What the model ruled out</p>
          <ul className="plain-list">
            {proposal.ruled_out.map((item) => (
              <li key={item.alternative}>
                <strong>{item.alternative}:</strong> {item.reason}{' '}
                {item.evidence_ids.map((id) => (
                  <code key={id} className="record-id">
                    {id}
                  </code>
                ))}
              </li>
            ))}
          </ul>
        </>
      )}
      {open.length > 0 && (
        <>
          <p className="section-label">What the model says is still open</p>
          <ul className="plain-list">
            {open.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </>
      )}
    </div>
  )
}

// The rule checks on a proposal. One failed check keeps the finding in review.
export function ProposalChecks({ checks }) {
  return (
    <div className="section">
      <h3 className="section-title">Rule checks on the proposal</h3>
      <p className="muted">The rules decide. A cause is attributed only when every check passes.</p>
      <ul className="checks">
        {checks.map((check) => (
          <li key={check.name}>
            <Status kind={check.passed ? 'good' : 'critical'}>
              <strong>{check.passed ? 'Passed' : 'Failed'}</strong>
            </Status>
            <span>
              {check.name}
              <span className="muted"> · {check.detail}</span>
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}

// Shown only when the model named a change other than the one the rules confirmed.
function ProposedCause({ cause }) {
  return (
    <p>
      <strong>The model proposed:</strong> <code>{cause.object}</code>, change <code>{cause.change_event}</code>
      {cause.fields.map((field) => (
        <span key={field.field}>
          {' '}
          · <code>{field.field}</code> {field.previous_value} → {field.current_value}
        </span>
      ))}
    </p>
  )
}

const sameChange = (proposed, cause) => Boolean(cause) && cause.change.id === proposed.change_event

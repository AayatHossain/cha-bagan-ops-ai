import { count, localTime, percent } from '../format.js'

// The attributed cause: the object, the field, the old and new value, and the change event.
export default function CauseTable({ cause, utcOffset, bare = false }) {
  const { change, onset } = cause
  return (
    <div className={bare ? 'table-wrap' : 'section table-wrap'}>
      {!bare && <h3 className="section-title">Cause</h3>}
      <table className="facts-table">
        <tbody>
          <Row label="Object">
            <code>{change.object_ref}</code>
            {change.path && (
              <div className="muted">
                {[change.repository, change.path].filter(Boolean).join(' · ')}
              </div>
            )}
          </Row>
          {cause.fields.map((field) => (
            <Row key={field.field} label="Field">
              <code>{field.field}</code>
              <div>
                <strong>
                  {field.previous_value} → {field.current_value}
                </strong>{' '}
                {field.revision_id && <span className="muted">(revision {field.revision_id})</span>}
              </div>
            </Row>
          ))}
          <Row label="Change event">
            <ChangeEvent change={change} />
          </Row>
          <Row label="Took effect">
            <Times change={change} utcOffset={utcOffset} />
          </Row>
          <Row label="Timing">
            <Timing onset={onset} />
          </Row>
        </tbody>
      </table>
    </div>
  )
}

function Row({ label, children }) {
  return (
    <tr>
      <th scope="row">{label}</th>
      <td>{children}</td>
    </tr>
  )
}

function ChangeEvent({ change }) {
  if (change.kind === 'remediation') {
    return (
      <>
        <strong>{change.id}</strong> applied by a remediation, outside the Git history
        {change.message && <div className="muted">Note: {change.message}</div>}
      </>
    )
  }
  return (
    <>
      Commit <code>{change.id}</code> by {change.author}
      <div>&ldquo;{change.message}&rdquo;</div>
      <div className="muted">
        {change.is_emergency ? 'Recorded as a declared emergency.' : 'Not recorded as an emergency.'}
      </div>
    </>
  )
}

// Commit, merge and sync are separate moments; the running cluster changes at the last one.
function Times({ change, utcOffset }) {
  const moments = [
    [change.kind === 'remediation' ? 'Applied' : 'Committed', change.committed_at],
    ['Merged', change.merged_at],
    ['Synced to the cluster', change.synced_at],
  ].filter(([, at]) => at)
  return moments.map(([label, at]) => (
    <div key={label}>
      {label}: {localTime(at, utcOffset)}
    </div>
  ))
}

function Timing({ onset }) {
  if (!onset.in_data) return 'The change took effect before the stored data starts, so the onset is not in the data.'
  const rate = (failed, requests) => (requests ? percent(failed / requests, 1) : 'n/a')
  return (
    <>
      Before the change: {count(onset.failed_before)} of {count(onset.requests_before)} requests failed (
      {rate(onset.failed_before, onset.requests_before)}). After: {count(onset.failed_after)} of{' '}
      {count(onset.requests_after)} ({rate(onset.failed_after, onset.requests_after)}).
    </>
  )
}

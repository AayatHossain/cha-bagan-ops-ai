import { count } from '../format.js'
import FindingCard from './FindingCard.jsx'
import ReasoningPanel from './ReasoningPanel.jsx'
import Status from './Status.jsx'

// The Attribute stage: who read the evidence, then for each failure the cause or the reason none is named.
export default function AttributeView({ report }) {
  if (report.services.length === 0) {
    return <p className="notice">No service in this dataset has request data, so there is nothing to attribute.</p>
  }
  return report.services.map((service) => (
    <section key={service.service} className="service">
      <AttributeHero service={service} />
      <ReasoningPanel reasoning={service.reasoning} />
      {service.findings.map((finding, index) => (
        <FindingCard
          key={index}
          finding={finding}
          utcOffset={report.display_utc_offset}
          byModel={service.reasoning.reasoner === 'model'}
        />
      ))}
    </section>
  ))
}

function AttributeHero({ service }) {
  const { findings } = service
  const attributed = findings.filter((finding) => finding.verdict === 'attributed')
  const headline = heroHeadline(findings.length, attributed.length)
  return (
    <div className="hero">
      <div className="hero-text">
        <p className="eyebrow">Attribute · {service.service}</p>
        <Status kind={headline.kind} badge>
          {headline.badge}
        </Status>
        <h1 className="display hero-title">{headline.title}</h1>
        <p className="lead">{lead(service, attributed.length)}</p>
      </div>
      <TopCause finding={attributed[0] ?? findings[0]} />
    </div>
  )
}

function heroHeadline(total, attributed) {
  if (total === 0) return { kind: 'neutral', badge: 'Nothing to attribute', title: 'No failure found.' }
  if (attributed === total) return { kind: 'good', badge: 'Cause attributed', title: 'Cause found.' }
  if (attributed === 0) return { kind: 'review', badge: 'Needs review', title: 'Needs review.' }
  return { kind: 'review', badge: 'Partly attributed', title: 'Partly explained.' }
}

function lead(service, attributed) {
  const total = service.findings.length
  const burning = service.burning
    ? 'The SLO is burning.'
    : 'The SLO is not burning, so these failures sit outside the user-visible indicator or are too few to burn it.'
  if (total === 0) {
    return `No metric, log line or trace span in this dataset shows a failure. ${service.burning ? burning : 'The SLO is not burning.'}`
  }
  const review = total - attributed
  const parts = [
    attributed && `${attributed} attributed to a named object, field and change`,
    review && `${review} sent for review because the evidence does not support a cause`,
  ].filter(Boolean)
  return `${total} ${total === 1 ? 'failure' : 'failures'} seen in the evidence: ${parts.join(', ')}. ${burning}`
}

// The cause of the largest attributed failure, or why none is named.
function TopCause({ finding }) {
  if (!finding) return null
  const { cause } = finding
  return (
    <aside className="burn-panel" aria-label="Top cause">
      <div className="burn-panel-band">{cause ? 'Cause' : 'No cause named'}</div>
      <div className="burn-panel-body">
        {cause ? (
          <>
            <p className="display cause-object">
              {/* Let a long name wrap after the slash, not in the middle of a word. */}
              {cause.change.object_kind}/<wbr />
              {cause.change.object_name}
            </p>
            {cause.fields.map((field) => (
              <p key={field.field} className="cause-change">
                <code>{leaf(field.field)}</code>{' '}
                <span className="cause-values">
                  {field.previous_value} → {field.current_value}
                </span>
              </p>
            ))}
            <p className="muted">
              Changed by {cause.label}. Accounts for {count(finding.affected.failed)} failed requests.
            </p>
          </>
        ) : (
          <>
            <p className="display cause-object">Unknown</p>
            <p className="cause-change">Seen at {seenAt(finding.call_path)}</p>
            <p className="muted">{finding.review_reason}</p>
          </>
        )}
      </div>
    </aside>
  )
}

const leaf = (fieldPath) => fieldPath.split('.').pop()

// Where the failure shows, even when its cause is unknown: a pod, a call between two services, or one service.
function seenAt({ caller, upstream, pod }) {
  if (pod) return `pod ${pod}`
  return upstream ? `${caller} calling ${upstream}` : caller
}

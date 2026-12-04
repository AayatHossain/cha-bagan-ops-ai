import { localTime, number } from '../format.js'

const GROUPS = [
  ['metric', 'Metric series'],
  ['log', 'Log lines'],
  ['span', 'Trace spans'],
]

// The evidence behind a finding, grouped by kind. A kind with no entry is named as missing.
export default function EvidenceList({ evidence, utcOffset, byModel }) {
  return (
    <div className="evidence-groups">
      {GROUPS.map(([kind, title]) => {
        const items = evidence.filter((item) => item.kind === kind)
        return (
          <div key={kind}>
            <p className="section-label">{title}</p>
            {items.length === 0 && <p className="muted">None in the stored data.</p>}
            {items.map((item) => (
              <EvidenceItem key={item.record_id} evidence={item} utcOffset={utcOffset} byModel={byModel} />
            ))}
          </div>
        )
      })}
    </div>
  )
}

// One evidence link. Opening it shows the stored record itself.
export function EvidenceItem({ evidence, utcOffset, byModel = false }) {
  const cited = byModel && evidence.cited_as
  return (
    <details className="evidence">
      <summary>
        <code>{evidence.record_id}</code> <span>{evidence.shows}</span>
        {evidence.distinguishing && <span className="tag">Distinguishing metric</span>}
        {evidence.matches_failed_count && <span className="tag">Equals the failed requests</span>}
        {cited && <span className="tag">Cited by the model</span>}
      </summary>
      <div className="evidence-record">
        {cited && (
          <p>
            <strong>The model&rsquo;s reading:</strong> {evidence.cited_as}
          </p>
        )}
        <Record kind={evidence.kind} record={evidence.record} utcOffset={utcOffset} />
      </div>
    </details>
  )
}

function Record({ kind, record, utcOffset }) {
  if (kind === 'metric') return <MetricRecord series={record} utcOffset={utcOffset} />
  if (kind === 'log') return <LogRecord line={record} utcOffset={utcOffset} />
  return <SpanRecord span={record} />
}

function MetricRecord({ series, utcOffset }) {
  const labels = Object.entries(series.labels)
    .map(([name, value]) => `${name}="${value}"`)
    .join(', ')
  return (
    <>
      <p>
        <code>
          {series.name}
          {labels && `{${labels}}`}
        </code>{' '}
        = <strong>{number(series.value)}</strong>
      </p>
      <p className="muted">
        Window: {localTime(series.window_start, utcOffset)} to {localTime(series.window_end, utcOffset)}
      </p>
    </>
  )
}

function LogRecord({ line, utcOffset }) {
  const facts = [
    ['Time', localTime(line.timestamp, utcOffset)],
    ['Service', line.service],
    ['Level', line.level],
    ['Response flags', line.response_flags],
    ['Reported by', line.reporter],
    ['Trace', line.trace_id],
    ['Request', line.request_id],
  ].filter(([, value]) => value)
  return (
    <>
      <p className="muted">{facts.map(([label, value]) => `${label}: ${value}`).join(' · ')}</p>
      <pre className="raw">{prettyJson(line.message)}</pre>
    </>
  )
}

// A span is shown inside its trace, so the calls around it, and the missing ones, are visible.
function SpanRecord({ span }) {
  return (
    <>
      <p className="muted">Trace {span.trace_id}: every stored span, the cited one marked.</p>
      <ul className="trace">
        {inCallOrder(span.trace).map(({ entry, depth }) => (
          <li key={entry.id} className={entry.id === span.id ? 'trace-cited' : ''} style={{ marginLeft: depth * 20 }}>
            <code>{entry.id}</code> {entry.service} {entry.span_kind} · {entry.status_code}
            <div className="muted">{attributeText(entry.attributes)}</div>
          </li>
        ))}
      </ul>
    </>
  )
}

// Parents before children, each with its depth in the call tree.
function inCallOrder(spans) {
  const ids = new Set(spans.map((entry) => entry.span_id))
  const ordered = []
  const visit = (parentId, depth) =>
    spans
      .filter((entry) => (ids.has(entry.parent_span_id) ? entry.parent_span_id : null) === parentId)
      .forEach((entry) => {
        ordered.push({ entry, depth })
        visit(entry.span_id, depth + 1)
      })
  visit(null, 0)
  return ordered
}

const attributeText = (attributes) =>
  Object.entries(attributes)
    .map(([name, value]) => `${name}=${value}`)
    .join(' · ')

// The proxy logs JSON; show it indented when it parses, as written when it does not.
function prettyJson(text) {
  try {
    return JSON.stringify(JSON.parse(text), null, 2)
  } catch {
    return text
  }
}

import { count, percent } from '../format.js'
import CauseTable from './CauseTable.jsx'
import EvidenceList, { EvidenceItem } from './EvidenceList.jsx'
import { ModelReading, ProposalChecks } from './ProposalSections.jsx'
import Status from './Status.jsx'

// Which requests a finding is about, in words.
const POPULATIONS = {
  user_visible: 'user-visible requests',
  canary: 'canary requests, which the indicator leaves out',
  mesh_shed: 'requests shed by the mesh, which the indicator leaves out',
  retries: 'retried attempts, which the indicator leaves out',
}
const UNSIZED = 'unsized' // a proposal the rules could not tie to any requests

// One failure seen in the evidence: what it is, its cause or why none is named, and the proof.
export default function FindingCard({ finding, utcOffset, byModel }) {
  const attributed = finding.verdict === 'attributed'
  // With rules only, the checks are shown just when one of them failed.
  const showChecks = finding.checks.length > 0 && (byModel || finding.checks.some((check) => !check.passed))
  return (
    <div className="card">
      <div className="card-head">
        <Status kind={attributed ? 'good' : 'review'} badge>
          {attributed ? 'Attributed' : 'Needs review'}
        </Status>
        <h2 className="display card-title">{title(finding)}</h2>
        <p className="muted">{whereAndHowMany(finding)}</p>
        {finding.mode && <p>{finding.mode.explanation}</p>}
      </div>

      {finding.cause && attributed && <CauseTable cause={finding.cause} utcOffset={utcOffset} />}
      {!attributed && <Declined finding={finding} utcOffset={utcOffset} />}
      {byModel && finding.proposal && <ModelReading proposal={finding.proposal} cause={finding.cause} />}
      {showChecks && <ProposalChecks checks={finding.checks} />}

      <Section title="Evidence" note="Open an entry to see the stored record the claim rests on.">
        <EvidenceList evidence={finding.evidence} utcOffset={utcOffset} byModel={byModel} />
      </Section>

      {finding.ruled_out.length > 0 && (
        <Section title="Ruled out">
          <ul className="plain-list">
            {finding.ruled_out.map((item) => (
              <li key={item.alternative}>
                <strong>Not {item.alternative}.</strong> {sentence(item.reason)}
                {item.evidence.map((evidence) => (
                  <EvidenceItem key={evidence.record_id} evidence={evidence} utcOffset={utcOffset} />
                ))}
              </li>
            ))}
          </ul>
        </Section>
      )}

      {finding.unknowns.length > 0 && (
        <Section title="Still unknown">
          <ul className="plain-list">
            {finding.unknowns.map((unknown) => (
              <li key={unknown}>{unknown}</li>
            ))}
          </ul>
        </Section>
      )}
    </div>
  )
}

function Declined({ finding, utcOffset }) {
  return (
    <Section title="Why no cause is named">
      <p>{finding.review_reason}</p>
      {finding.missing.length > 0 && (
        <>
          <p className="section-label">Evidence that would be needed</p>
          <ul className="plain-list">
            {finding.missing.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </>
      )}
      {finding.cause && (
        <>
          <p className="section-label">The change it is correlated with</p>
          <CauseTable cause={finding.cause} utcOffset={utcOffset} bare />
        </>
      )}
      {finding.candidates.map((candidate) => (
        <div key={candidate.change.id}>
          <p className="section-label">Candidate: {candidate.label}</p>
          <CauseTable cause={candidate} utcOffset={utcOffset} bare />
        </div>
      ))}
    </Section>
  )
}

function Section({ title, note, children }) {
  return (
    <div className="section">
      <h3 className="section-title">{title}</h3>
      {note && <p className="muted">{note}</p>}
      {children}
    </div>
  )
}

function title(finding) {
  if (finding.mode) return finding.mode.title
  return finding.affected.population === UNSIZED ? 'A proposal the checks did not accept' : 'Unexplained failures'
}

function whereAndHowMany(finding) {
  const { affected } = finding
  if (affected.population === UNSIZED) return `${where(finding.call_path)} · not tied to any stored requests`
  const share = affected.total ? ` (${percent(affected.failed / affected.total)} of ${count(affected.total)})` : ''
  return `${where(finding.call_path)} · ${count(affected.failed)} failed ${POPULATIONS[affected.population]}${share}`
}

function where({ caller, upstream, subset, pod, canary_route: route }) {
  if (pod) return `Pod ${pod} of ${caller}`
  const path = upstream ? `${caller} calling ${upstream}` : `At ${caller}`
  if (!subset) return path
  const routed = route ? `, routed by ${route.route} at ${route.weight_percent}%` : ''
  return `${path}, ${subset} subset${routed}`
}

const sentence = (text) => `${text.charAt(0).toUpperCase()}${text.slice(1)}.`

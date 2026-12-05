import { useCallback, useEffect, useState } from 'react'
import { fetchObservation, replayDataset } from '../api.js'
import { CompactContext } from '../compact.js'
import IncidentPage from './IncidentPage.jsx'
import MakeYourOwn from './MakeYourOwn.jsx'
import ObservePage from './ObservePage.jsx'
import StepHeading from './StepHeading.jsx'
import Thinking from './Thinking.jsx'

const STAGES = ['Observe', 'Detect', 'Agent', 'Attribute', 'Decide', 'Remediate', 'Verify', 'Close']

// One page, one flow: the telemetry of the chosen scenario, the platform's own decision, then the incident
// worked by the agent and by people, step by step, down to its closure.
export default function Walkthrough({ dataset, actor, utcOffset, problemBase, onProblemMade }) {
  const [observation, setObservation] = useState(null)
  const [decisions, setDecisions] = useState(null)
  const [incidentId, setIncidentId] = useState(null)
  const [incident, setIncident] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  // The page is remounted for each scenario (key in App.jsx), so it always starts from step 1.
  useEffect(() => {
    fetchObservation(dataset.id)
      .then(setObservation)
      .catch((problem) => setError(problem.message))
  }, [dataset.id])

  const onLoaded = useCallback((found) => setIncident(found), [])

  const replay = () => {
    setBusy(true)
    replayDataset(dataset.id, actor)
      .then((result) => {
        setDecisions(result)
        setError('')
        const opened = result.find((decision) => decision.opened)
        setIncident(null)
        setIncidentId(opened ? opened.incident_id : null)
      })
      .catch((problem) => setError(problem.message))
      .finally(() => setBusy(false))
  }

  const progress = whereWeAre(decisions, incident)

  return (
    <CompactContext.Provider value={true}>
      <section className="service walkthrough">
        <div className="hero">
          <div className="hero-text">
            <p className="eyebrow">Walkthrough</p>
            <h1 className="display incident-title">From telemetry to a closed incident</h1>
            <p className="lead">
              {dataset.title}: start to finish. You act as {actor}.
            </p>
          </div>
        </div>
        <MakeYourOwn baseDatasetId={problemBase} onCreated={onProblemMade} />
        <StageTracker progress={progress} />
        {error && (
          <p className="notice notice-error" role="alert">
            {error}
          </p>
        )}

        <StepHeading number={1} title="Observe: is it really failing for users?" />
        {observation ? <ObservePage report={observation} brief /> : <p className="muted">Reading the telemetry…</p>}

        <StepHeading number={2} title="Detect: the platform decides by itself" />
        <div className="card">
          <div className="section">
            <div className="actions">
              <button type="button" className="button" onClick={replay} disabled={busy}>
                {busy ? 'Replaying…' : `Replay ${dataset.id}`}
              </button>
              <span className="muted">recorded as {actor}</span>
            </div>
            {busy && <Thinking>The platform is reading the telemetry and the evidence, and deciding</Thinking>}
            {decisions && (
              <ul className="plain-list">
                {decisions.map((decision) => (
                  <li key={decision.service}>
                    <strong>{decision.service}:</strong>{' '}
                    {decision.opened
                      ? `${decision.already_open ? 'already covered by' : `opened (${decision.notify})`} ${decision.incident_id}. ${decision.reason}`
                      : `no incident. ${decision.reason}`}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>

        {incidentId && <IncidentPage incidentId={incidentId} actor={actor} utcOffset={utcOffset} layout="walkthrough" onLoaded={onLoaded} />}
      </section>
    </CompactContext.Provider>
  )
}

function StageTracker({ progress }) {
  return (
    <div className="card stage-tracker">
      <ol className="stage-list">
        {STAGES.map((stage, index) => (
          <li key={stage} className={index < progress.done ? 'stage stage-done' : index === progress.done ? 'stage stage-now' : 'stage'}>
            <span aria-hidden="true">{index < progress.done ? '✓' : index + 1}</span> {stage}
          </li>
        ))}
      </ol>
      <p className="stage-next">
        <strong>Next:</strong> {progress.next}
      </p>
    </div>
  )
}

// How far the flow has come, read from the incident's own status, and the one thing to do next.
function whereWeAre(decisions, incident) {
  if (!decisions) return { done: 1, next: 'Read the telemetry above, then press Replay: the platform decides whether this is an incident.' }
  if (!decisions.some((decision) => decision.opened)) {
    return { done: 2, next: 'No incident was opened, and the reason is shown above. That is a correct answer too; pick another scenario.' }
  }
  if (!incident) return { done: 2, next: 'Opening the incident…' }
  const states = (incident.plan?.actions ?? []).map((action) => incident.action_states[action.id]?.state)
  const held = states.includes('held')
  const approved = states.includes('approved')
  const asked = (incident.agent_notes ?? []).some((note) => note.type === 'operator_question')
  switch (incident.status) {
    case 'DETECTED':
    case 'ATTRIBUTING':
      return { done: 2, next: 'The platform is reading the evidence.' }
    case 'ATTRIBUTED':
      if (incident.cause_state !== 'proposed') return { done: 4, next: 'The cause is confirmed; the platform is building the fix plan (step 5).' }
      return asked
        ? { done: 3, next: 'The agent stopped and asked you one question (step 3): answer it by confirming or correcting the cause (step 4).' }
        : { done: 2, next: 'The agent is working the incident (step 3). Confirm or correct the cause when you are ready (step 4).' }
    case 'NEEDS_REVIEW':
      return { done: 3, next: 'The evidence was not enough to name a cause: name it, or ask the platform to try again (step 4).' }
    case 'PLANNING':
      return { done: 4, next: 'The platform is building the fix plan (step 5).' }
    case 'AWAITING_APPROVAL':
      if (approved) return { done: 4, next: 'Run the approved step (step 5).' }
      return {
        done: 4,
        next: held ? 'Read why the step is held, then press Approve and run (step 5).' : 'Run the allowed step (step 5).',
      }
    case 'EXECUTING':
      return { done: 5, next: 'The worker is applying the step once, then measuring the recovery.' }
    case 'VERIFYING':
      return incident.recovery_verified
        ? { done: 7, next: 'The recovery was measured: close the incident (step 6).' }
        : { done: 6, next: 'Not recovered yet: measure again, or plan another step.' }
    case 'RESOLVED':
      return { done: 8, next: 'Closed. The history (step 7) shows every step and who took it.' }
    case 'ESCALATED':
      return { done: 4, next: 'Escalated to a person: read the reason, then take ownership and resume planning (step 5).' }
    default:
      return { done: 2, next: '' }
  }
}

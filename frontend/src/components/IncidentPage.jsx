import { useCallback, useEffect, useState } from 'react'
import { fetchIncident } from '../api.js'
import { burnRate, count, localTime, percent } from '../format.js'
import { CAUSE_STATES, severityKind, statusKind, statusLabel } from '../incidents.js'
import GitFixPanel from './GitFixPanel.jsx'
import HistoryTimeline from './HistoryTimeline.jsx'
import AgentPanel from './AgentPanel.jsx'
import IncidentCause from './IncidentCause.jsx'
import IncidentImpact from './IncidentImpact.jsx'
import IncidentPlan from './IncidentPlan.jsx'
import IncidentRecovery from './IncidentRecovery.jsx'
import LearningPanel from './LearningPanel.jsx'
import Panel from './Panel.jsx'
import Status from './Status.jsx'
import StepHeading from './StepHeading.jsx'
import TwoPartCheck from './TwoPartCheck.jsx'

const REFRESH_MS = 5000

// One incident, read from its stored history only: nothing here asks the model again.
// layout "walkthrough" shows the same panels as numbered steps, the agent first, for one flow from detection to closure.
export default function IncidentPage({ incidentId, actor, onBack, utcOffset, layout = 'full', onLoaded }) {
  const [incident, setIncident] = useState(null)
  const [error, setError] = useState('')

  const load = useCallback(
    () =>
      fetchIncident(incidentId)
        .then((found) => {
          setIncident(found)
          setError('')
          onLoaded?.(found)
        })
        .catch((problem) => setError(problem.message)),
    [incidentId, onLoaded],
  )

  useEffect(() => {
    load()
    const timer = setInterval(load, REFRESH_MS)
    return () => clearInterval(timer)
  }, [load])

  if (layout === 'walkthrough') {
    return (
      <>
        {error && (
          <p className="notice notice-error" role="alert">
            {error}
          </p>
        )}
        {incident && <WalkthroughSteps incident={incident} actor={actor} utcOffset={utcOffset} onChanged={load} />}
      </>
    )
  }

  return (
    <section className="service">
      <p>
        <button type="button" className="link" onClick={onBack}>
          ← All incidents
        </button>
      </p>
      {error && (
        <p className="notice notice-error" role="alert">
          {error}
        </p>
      )}
      {incident && (
        <>
          <IncidentHero incident={incident} utcOffset={utcOffset} />
          <Detection incident={incident} />
          <IncidentCause incident={incident} actor={actor} onChanged={load} />
          <IncidentImpact incident={incident} actor={actor} onChanged={load} />
          <IncidentPlan incident={incident} actor={actor} onChanged={load} />
          {incident.cause && !incident.cause_removal?.removed && (
            <GitFixPanel datasetId={incident.dataset_id} commit={incident.cause.change_event} actor={actor} />
          )}
          {(incident.cause_removal || incident.cause?.source) && (
            <TwoPartCheck incident={incident} actor={actor} utcOffset={utcOffset} onChanged={load} />
          )}
          <IncidentRecovery incident={incident} actor={actor} onChanged={load} />
          <AgentPanel incident={incident} actor={actor} onChanged={load} />
          <LearningPanel incident={incident} />
          <HistoryTimeline events={incident.history} utcOffset={utcOffset} />
        </>
      )}
    </section>
  )
}

function WalkthroughSteps({ incident, actor, utcOffset, onChanged }) {
  return (
    <>
      <IncidentHero incident={incident} utcOffset={utcOffset} />
      <Detection incident={incident} />
      <StepHeading number={3} title="The agent works the incident">
        Start it. It reads the evidence through its tools, proposes the cause and the plan, and stops where a person must
        decide. Every step is recorded and can be replayed; the kill switch stops it at once.
      </StepHeading>
      <AgentPanel incident={incident} actor={actor} onChanged={onChanged} />
      <StepHeading number={4} title="Attribute: what caused it?">
        The proposed cause with its evidence and what was ruled out. It is a proposal until a person confirms or corrects it.
      </StepHeading>
      <IncidentCause incident={incident} actor={actor} onChanged={onChanged} />
      <StepHeading number={5} title="Decide: how bad, and is it safe to fix?">
        Severity and blast radius, then the plan from the gentlest step up. The safety gate says for each step whether it may
        run, and which rule held or refused it.
      </StepHeading>
      <IncidentImpact incident={incident} actor={actor} onChanged={onChanged} />
      <IncidentPlan incident={incident} actor={actor} onChanged={onChanged} />
      <StepHeading number={6} title="Remediate and verify">
        An approved step runs once through the worker. Then the next window is measured; only a measured recovery lets a
        person close the incident.
      </StepHeading>
      {(incident.cause_removal || incident.cause?.source) && (
        <TwoPartCheck incident={incident} actor={actor} utcOffset={utcOffset} onChanged={onChanged} />
      )}
      <IncidentRecovery incident={incident} actor={actor} onChanged={onChanged} />
      <StepHeading number={7} title="History: who did what">
        Every step as an event: what the machine proposed, what a person confirmed, what the system refused on its own.
      </StepHeading>
      <HistoryTimeline events={incident.history} utcOffset={utcOffset} />
    </>
  )
}

function IncidentHero({ incident, utcOffset }) {
  return (
    <div className="hero">
      <div className="hero-text">
        <p className="eyebrow">
          {incident.id} · {incident.service} · replayed from <code>{incident.dataset_id}</code>
        </p>
        <h1 className="display incident-title">{incident.title}</h1>
        <p className="badges">
          <Status kind={statusKind(incident.status)} badge>
            {statusLabel(incident.status)}
          </Status>
          <Status kind={severityKind(incident.severity)} badge>
            {incident.severity ?? 'Severity not set'}
          </Status>
          <Status kind={incident.notify === 'page' ? 'critical' : 'neutral'} badge>
            {incident.notify === 'page' ? 'Paged a human' : 'Ticket raised'}
          </Status>
        </p>
        <p className="muted">
          {CAUSE_STATES[incident.cause_state]} · opened {localTime(incident.opened_at, utcOffset)} · telemetry ends{' '}
          {localTime(incident.telemetry_time, utcOffset)}
          {incident.recurrence_of && <> · recurrence of {incident.recurrence_of}</>}
        </p>
      </div>
    </div>
  )
}

function Detection({ incident }) {
  const indicator = incident.indicator
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Why it was raised</h2>
        <p>{incident.detection_reason}</p>
      </div>
      {indicator && (
        <div className="panels">
          <Panel title="User-visible error rate" value={percent(indicator.error_rate)}>
            {count(indicator.user_visible_errors)} of {count(indicator.user_visible_total)} requests at {indicator.measured_at};
            the dashboard number is {percent(indicator.raw_error_rate)}.
          </Panel>
          <Panel title="Burn rate" value={burnRate(indicator.burn_rate)}>
            {indicator.fired_tiers.length
              ? indicator.fired_tiers
                  .map((tier) => `tier ${tier.tier} (${tier.long} and ${tier.short} ≥ ${tier.factor}×, ${tier.action})`)
                  .join('; ')
              : 'no ladder tier fired'}
          </Panel>
          <Panel title="Error budget left" value={percent(indicator.budget.remaining_fraction, 1)}>
            {count(indicator.budget.consumed_requests)} failures counted against a budget of{' '}
            {count(indicator.budget.budget_requests)}. Excluded:{' '}
            {indicator.exclusions.map((rule) => `${rule.rule} ${count(rule.removed)}`).join(', ')}.
          </Panel>
        </div>
      )}
    </div>
  )
}

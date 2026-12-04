import { useCallback, useEffect, useRef, useState } from 'react'
import { fetchAgentRuns, setKillSwitch, startAgent, takeOverRun } from '../api.js'
import { useCompact } from '../compact.js'
import AutonomyLevels from './AutonomyLevels.jsx'
import Status from './Status.jsx'
import Thinking from './Thinking.jsx'
import TrajectoryPlayer from './TrajectoryPlayer.jsx'

const ACTIVE = ['queued', 'running']
// What each tool means, for the line shown while the agent works.
const DOING = {
  list_changes: 'read the change history',
  query_logs: 'read the logs',
  query_metrics: 'read the counters',
  get_trace: 'followed a failing request through its trace',
  get_revision: 'read a configuration revision',
  propose_attribution: 'proposed a cause',
  propose_plan: 'proposed a plan',
  ask_operator: 'prepared a question for you',
  open_revert_pr: 'prepared a revert pull request',
  apply_simulated_action: 'prepared an action',
}
const RUN_KINDS = { finished: 'good', running: 'review', queued: 'review', stopped: 'neutral', escalated: 'critical' }

// R15: the bounded agent. It works only through tools, every step is kept, and a person can stop it at any step.
export default function AgentPanel({ incident, actor, onChanged }) {
  const compact = useCompact()
  const [runs, setRuns] = useState([])
  const [policy, setPolicy] = useState('')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [selected, setSelected] = useState(null)

  const load = useCallback(
    () => fetchAgentRuns(incident.id).then((found) => setRuns(found.runs)).catch((problem) => setError(problem.message)),
    [incident.id],
  )
  const running = runs.some((run) => ACTIVE.includes(run.status))

  useEffect(() => {
    load()
    const timer = setInterval(load, running ? 1500 : 5000)
    return () => clearInterval(timer)
  }, [load, running])

  // When a run stops, read the incident again at once, so the agent's question shows without waiting.
  const wasRunning = useRef(false)
  useEffect(() => {
    if (wasRunning.current && !running) onChanged()
    wasRunning.current = running
  }, [running, onChanged])
  const active = runs.find((run) => ACTIVE.includes(run.status))

  async function act(call) {
    setBusy(true)
    setError('')
    try {
      await call()
      setReason('')
      await load()
      onChanged()
    } catch (failure) {
      setError(failure.message)
    } finally {
      setBusy(false)
    }
  }

  const killSwitch = incident.kill_switch
  const shown = runs.find((run) => run.id === selected) ?? runs[runs.length - 1]
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Agent</h2>
        {!compact && (
          <p className="muted">
            A bounded agent: it reads the evidence, proposes and acts only through its tools, and every choice passes the
            guardrails and the safety gate. It never confirms a cause, approves an action or closes an incident.
          </p>
        )}
        <p className="badges">
          <Status kind={killSwitch.on ? 'critical' : 'good'} badge>
            Kill switch {killSwitch.on ? 'ON: every incident at L0' : 'off'}
          </Status>
          {killSwitch.by && (
            <span className="muted">
              last set by {killSwitch.by}: {killSwitch.reason}
            </span>
          )}
        </p>
      </div>
      <div className="section">
        <div className="actions">
          {!compact && (
            <select className="select-narrow" value={policy} onChange={(event) => setPolicy(event.target.value)}>
              <option value="">Policy from config/agent.yaml</option>
              <option value="rules">rules (no model cost)</option>
              <option value="llm">llm (one paid call per step)</option>
              <option value="fault">fault (scenario R)</option>
            </select>
          )}
          <button className="button" disabled={busy || running || killSwitch.on} onClick={() => act(() => startAgent(incident.id, actor, policy))}>
            Start the agent
          </button>
          <input className="reason-input" placeholder="Reason (to take over or switch)" value={reason} onChange={(event) => setReason(event.target.value)} />
          {running && (
            <button className="button button-quiet" disabled={busy || !reason} onClick={() => act(() => takeOverRun(runs.find((run) => ACTIVE.includes(run.status)).id, actor, reason))}>
              Take over
            </button>
          )}
          <button className="button button-quiet" disabled={busy || !reason} onClick={() => act(() => setKillSwitch(actor, !killSwitch.on, reason))}>
            {killSwitch.on ? 'Turn the kill switch off' : 'Press the kill switch'}
          </button>
        </div>
        {error && (
          <p className="notice notice-error" role="alert">
            {error}
          </p>
        )}
      </div>
      {(busy || active) && (
        <div className="section">
          <Thinking>{working(active)}</Thinking>
        </div>
      )}
      {incident.agent_notes.length > 0 && (
        <div className="section">
          <p className="section-label">The agent's questions and flags</p>
          <ul className="plain-list">
            {incident.agent_notes.map((note) => (
              <li key={note.at + note.note}>{note.note}</li>
            ))}
          </ul>
        </div>
      )}
      {runs.length > 0 && !compact && (
        <div className="section">
          <p className="section-label">Runs</p>
          <ul className="plain-list">
            {runs.map((run) => (
              <li key={run.id}>
                <button type="button" className="link" onClick={() => setSelected(run.id)}>
                  {run.id}
                </button>{' '}
                <Status kind={RUN_KINDS[run.status] ?? 'neutral'} badge>
                  {run.status}
                </Status>{' '}
                {run.policy} policy, started by {run.started_by}, {run.steps.length} steps
                {run.stop_reason ? `: ${run.stop_reason}` : ''}
              </li>
            ))}
          </ul>
        </div>
      )}
      {shown && <TrajectoryPlayer key={shown.id} run={shown} />}
      {!compact && <AutonomyLevels incident={incident} actor={actor} onChanged={onChanged} />}
    </div>
  )
}

// The line shown while the agent runs: which step it is on, and what it just did.
function working(run) {
  if (!run || run.steps.length === 0) return 'The agent is starting and reading the incident'
  const last = run.steps[run.steps.length - 1]
  const did = DOING[last.tool] ?? `used ${last.tool}`
  return `The agent is working on step ${run.steps.length + 1}. It just ${did}`
}

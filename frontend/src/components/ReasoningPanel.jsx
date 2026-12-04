import { count } from '../format.js'
import Status from './Status.jsx'

// Who read the evidence for this service: the model, the rules, or the rules after the model failed.
export default function ReasoningPanel({ reasoning }) {
  const state = describe(reasoning)
  return (
    <div className={`notice reasoning${reasoning.available ? '' : ' notice-error'}`}>
      <Status kind={state.kind} badge>
        {state.badge}
      </Status>
      <p>{state.text}</p>
      {reasoning.reasoner === 'model' && <ModelExchange reasoning={reasoning} />}
    </div>
  )
}

function describe({ reasoner, model, available, failure }) {
  if (!available) {
    return {
      kind: 'critical',
      badge: 'AI reasoning unavailable',
      text: `The reasoning step could not answer: ${failure}. The stored observations are unchanged. The findings below come from the fixed rules alone, and each one waits for a reviewer.`,
    }
  }
  if (reasoner === 'model') {
    return {
      kind: 'good',
      badge: `AI reasoning · ${model}`,
      text: 'The model read the stored metrics, logs, traces and change history and proposed the findings below. Fixed rules then checked every proposal. Only a proposal that passes every check is attributed.',
    }
  }
  if (reasoner === 'not_needed') {
    return {
      kind: 'neutral',
      badge: 'AI reasoning not needed',
      text: 'Nothing failed in this dataset, so the model was not asked.',
    }
  }
  return {
    kind: 'neutral',
    badge: 'Rules only',
    text: 'No model is switched on (reasoning.adapter in config/agent.yaml), so fixed rules read the evidence.',
  }
}

// The exact input and output of the model call, so the AI step can be inspected.
function ModelExchange({ reasoning }) {
  const source = reasoning.cached ? 'answer reused from the cache' : 'asked just now'
  return (
    <>
      <p className="muted">
        {reasoning.seconds} s · {count(reasoning.input_tokens)} tokens in, {count(reasoning.output_tokens)} out ·{' '}
        {source}
      </p>
      <details className="evidence">
        <summary>What the model was given</summary>
        <div className="evidence-record">
          <pre className="raw">{reasoning.request}</pre>
        </div>
      </details>
      <details className="evidence">
        <summary>What the model answered</summary>
        <div className="evidence-record">
          <pre className="raw">{pretty(reasoning.response)}</pre>
        </div>
      </details>
    </>
  )
}

function pretty(text) {
  try {
    return JSON.stringify(JSON.parse(text), null, 2)
  } catch {
    return text
  }
}

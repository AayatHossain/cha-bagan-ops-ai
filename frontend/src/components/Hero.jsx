import { burnRate, percent } from '../format.js'
import { MISSING_HISTORY_NOTES } from '../readings.js'
import Status from './Status.jsx'

// The answer to "is the SLO actually burning?", with the burn rate beside it.
export default function Hero({ service, missingHistory }) {
  const { burn } = service
  return (
    <div className="hero">
      <div className="hero-text">
        <p className="eyebrow">
          Observe · {service.service} measured at {service.measured_at}
        </p>
        <Status kind={burn.burning ? 'critical' : 'good'} badge>
          {burn.burning ? 'SLO burning' : 'SLO healthy'}
        </Status>
        <h1 className="display hero-title">{burn.burning ? 'Burning.' : 'Not burning.'}</h1>
        <p className="lead">{verdict(burn)}</p>
      </div>
      <BurnPanel service={service} missingHistory={missingHistory} />
    </div>
  )
}

function verdict(burn) {
  if (!burn.burning) {
    return 'No tier of the burn-rate ladder has both its long and its short window at or above its threshold.'
  }
  const tiers = burn.fired_tiers.join(', ')
  return `Tier ${tiers} fired: both windows are at or above the threshold. Most urgent action: ${burn.action} (tier ${burn.fired_tiers[0]}).`
}

// The headline burn rate, and the two windows of the most urgent tier.
function BurnPanel({ service, missingHistory }) {
  const { burn, indicator, error_budget: budget } = service
  const firstTier = burn.tiers[0]
  return (
    <aside className="burn-panel" aria-label="Burn rate">
      <div className="burn-panel-band">Burn rate</div>
      <div className="burn-panel-body">
        <p className="display burn-value">{burnRate(burn.burn_rate)}</p>
        <p className="muted">
          {percent(indicator.user_visible_error_rate)} user-visible errors ÷ the {percent(budget.allowed_error_rate)} the
          objective allows
        </p>
        {firstTier && (
          <dl className="windows">
            <WindowFigure label={`Long window · ${firstTier.long.window}`} value={firstTier.long.burn_rate} />
            <WindowFigure label={`Short window · ${firstTier.short.window}`} value={firstTier.short.burn_rate} />
            <WindowFigure label={`Tier ${firstTier.tier} threshold`} value={firstTier.factor} />
          </dl>
        )}
        {firstTier && firstTier.long.coverage < 1 && (
          <p className="muted">
            Only {percent(firstTier.long.coverage, 1)} of the long window has data. Assumption used:{' '}
            {MISSING_HISTORY_NOTES[missingHistory]}.
          </p>
        )}
      </div>
    </aside>
  )
}

function WindowFigure({ label, value }) {
  return (
    <div className="window-figure">
      <dt>{label}</dt>
      <dd>{burnRate(value)}</dd>
    </div>
  )
}

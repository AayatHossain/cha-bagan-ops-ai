import { burnRate, count, percent } from '../format.js'
import Panel from './Panel.jsx'

// The Observe stage in brief: per service, the figures that say whether users are really affected, and how fast.
export default function ObserveSummary({ report }) {
  return report.services
    .filter((service) => service.has_data)
    .map((service) => <ServiceSummary key={service.service} service={service} />)
}

function ServiceSummary({ service }) {
  const { indicator, burn, error_budget: budget } = service
  const firstTier = burn.tiers[0]
  return (
    <div className="card">
      <div className="card-head">
        <h3 className="display card-title">{service.service}</h3>
        <p className="muted">
          Objective {percent(service.objective, 1)} over {service.window_days} days, measured at {service.measured_at}.{' '}
          {burn.fired_tiers.length ? `Tier ${burn.fired_tiers.join(', ')} fired: ${burn.action}.` : 'No tier fired: no page, no ticket.'}
        </p>
      </div>
      <div className="panels">
        <Panel title="User-visible error rate" value={percent(indicator.user_visible_error_rate)}>
          {count(indicator.user_visible_errors)} of {count(indicator.user_visible_total)} requests, after the exclusions
        </Panel>
        <Panel title="Burn rate" value={burnRate(burn.burn_rate)}>
          {firstTier.long.window} window {burnRate(firstTier.long.burn_rate)} · {firstTier.short.window} window{' '}
          {burnRate(firstTier.short.burn_rate)} · page at {firstTier.factor}×
        </Panel>
        <Panel title="Error budget left" value={percent(budget.remaining_fraction, 1)}>
          {count(budget.consumed_requests)} failed requests used of {count(Math.round(budget.budget_requests))}
        </Panel>
      </div>
      <ul className="plain-list section">
        {indicator.exclusions.map((rule) => (
          <li key={rule.id}>
            Exclusion <strong>{rule.id}</strong> ({rule.match}) removed {count(rule.matched)} requests
            {rule.enabled ? '' : ' (switched off)'}
          </li>
        ))}
      </ul>
    </div>
  )
}

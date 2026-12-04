import { count, exactPercent, percent } from '../format.js'

// The headline numbers of the Observe stage, next to the burn-rate panel.
export default function StatTiles({ service }) {
  const { indicator, error_budget: budget } = service
  const excluded = indicator.total_requests - indicator.user_visible_total
  const tiles = [
    {
      label: 'Indicator (success rate)',
      value: percent(indicator.success_ratio),
      detail: `objective ${exactPercent(service.objective)} over ${service.window_days} days`,
    },
    {
      label: 'User-visible error rate',
      value: percent(indicator.user_visible_error_rate),
      detail: `${count(indicator.user_visible_errors)} of ${count(indicator.user_visible_total)} requests failed`,
    },
    {
      label: 'Dashboard error rate',
      value: percent(indicator.raw_error_rate),
      detail: `${count(indicator.raw_errors)} of ${count(indicator.total_requests)} failed, before exclusions`,
    },
    {
      label: 'Requests excluded',
      value: count(excluded),
      detail: `${percent(excluded / (indicator.total_requests || 1), 1)} of all requests left out`,
    },
    {
      label: 'User-visible request rate',
      value: `${budget.requests_per_second.toFixed(1)}/s`,
      detail: `the rate the ${service.window_days}-day error budget is sized on`,
    },
    {
      label: 'Error budget remaining',
      value: percent(budget.remaining_fraction),
      detail: `${count(budget.consumed_requests)} of ${count(budget.budget_requests)} allowed failures used`,
    },
  ]

  return (
    <div className="tiles">
      {tiles.map((tile) => (
        <div key={tile.label} className="tile">
          <div className="tile-label">{tile.label}</div>
          <div className="display tile-value">{tile.value}</div>
          <div className="muted">{tile.detail}</div>
        </div>
      ))}
    </div>
  )
}

import { burnRate, percent } from '../format.js'
import { MISSING_HISTORY_NOTES } from '../readings.js'
import Status from './Status.jsx'

// The multi-window ladder: a tier fires only when its long and short window both reach the threshold.
export default function BurnLadder({ burn, missingHistory }) {
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Burn-rate ladder</h2>
        <p className="muted">
          A tier fires only when its long window and its short window both burn at or above the threshold. The
          &ldquo;short window alone&rdquo; column shows what a single-window alert would do.
        </p>
      </div>
      <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Tier</th>
            <th className="number">Threshold</th>
            <th className="number">Long window</th>
            <th className="number">Short window</th>
            <th>Both windows</th>
            <th>Short window alone</th>
            <th>Action</th>
          </tr>
        </thead>
        <tbody>
          {burn.tiers.map((tier) => (
            <tr key={tier.tier}>
              <td>{tier.tier}</td>
              <td className="number">{burnRate(tier.factor)}</td>
              <WindowCell burn={tier.long} />
              <WindowCell burn={tier.short} />
              <td>
                <Fires fires={tier.fires} />
              </td>
              <td>
                <Fires fires={tier.short_window_alone_fires} />
              </td>
              <td>{tier.action}</td>
            </tr>
          ))}
        </tbody>
      </table>
      </div>
      <p className="card-foot">
        <strong>Assumption used:</strong> where a window is longer than the stored data,{' '}
        {MISSING_HISTORY_NOTES[missingHistory]} (<code>missing_history: {missingHistory}</code> in{' '}
        <code>config/slo.yaml</code>).
      </p>
    </div>
  )
}

function WindowCell({ burn }) {
  return (
    <td className="number">
      {burn.window}: {burnRate(burn.burn_rate)}
      <div className="muted">{percent(burn.coverage, 1)} of window has data</div>
    </td>
  )
}

function Fires({ fires }) {
  return fires ? (
    <Status kind="critical" badge>
      Fires
    </Status>
  ) : (
    <Status kind="neutral" badge>
      Does not fire
    </Status>
  )
}

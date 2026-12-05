// Brand, the pipeline stages, and the scenario picker.
import { ALWAYS_LISTED, CUSTOM_READING, PLATFORM_READING, READING_LABELS } from '../readings.js'

// Every stage is shown so the pipeline is visible; only the built ones can be opened.
const STAGES = ['Observe', 'Attribute', 'Decide', 'Remediate', 'Verify']

export default function TopBar({
  datasets,
  datasetId,
  onChoose,
  stage,
  builtStages,
  onStage,
  refreshSeconds,
  accounts,
  actor,
  onActor,
}) {
  return (
    <header className="topbar">
      <div className="topbar-inner">
      <a className="brand" href="/">
        <BrandMark />
        <span className="brand-name">Cha-Bagan Ops AI</span>
      </a>

      <nav className="stages" aria-label="Pipeline stages">
        <button
          type="button"
          className={stage === 'walkthrough' ? 'pill pill-active' : 'pill pill-link'}
          aria-current={stage === 'walkthrough' ? 'page' : undefined}
          onClick={() => onStage('walkthrough')}
        >
          Walkthrough
        </button>
        <button
          type="button"
          className={stage === 'incidents' ? 'pill pill-active' : 'pill pill-link'}
          aria-current={stage === 'incidents' ? 'page' : undefined}
          onClick={() => onStage('incidents')}
        >
          Incidents
        </button>
        <button
          type="button"
          className={stage === 'platform' ? 'pill pill-active' : 'pill pill-link'}
          aria-current={stage === 'platform' ? 'page' : undefined}
          onClick={() => onStage('platform')}
        >
          Platform
        </button>
        <span className="stages-divider" aria-hidden="true" />
        {STAGES.map((name) => {
          const id = name.toLowerCase()
          if (!builtStages.includes(id)) {
            return (
              <span key={id} className="pill pill-disabled" aria-disabled="true" title="Built in a later phase">
                {name}
              </span>
            )
          }
          const active = id === stage
          return (
            <button
              key={id}
              type="button"
              className={active ? 'pill pill-active' : 'pill pill-link'}
              aria-current={active ? 'page' : undefined}
              onClick={() => onStage(id)}
            >
              {name}
            </button>
          )
        })}
      </nav>

      <div className="topbar-tools">
        <span className="live" title={`Refreshes every ${refreshSeconds} seconds`}>
          <span className="live-dot" aria-hidden="true" />
          Live
        </span>
        <label className="picker">
          <span className="visually-hidden">Acting as</span>
          <select className="select-narrow" value={actor} onChange={(event) => onActor(event.target.value)} title="Acting as: every action is recorded under this account">
            {accounts.map((account) => (
              <option key={account.id} value={account.id}>
                {account.name}
              </option>
            ))}
          </select>
        </label>
        <label className="picker">
          <span className="visually-hidden">Scenario</span>
          <select value={datasetId} onChange={(event) => onChoose(event.target.value)}>
            {pickerReadings(datasets, datasetId).map((reading) => (
              <optgroup key={reading} label={READING_LABELS[reading]}>
                {datasets
                  .filter((dataset) => dataset.reading === reading)
                  .map((dataset) => (
                    <option key={dataset.id} value={dataset.id}>
                      {dataset.scenario} · {dataset.title}
                    </option>
                  ))}
              </optgroup>
            ))}
          </select>
        </label>
      </div>
      </div>
    </header>
  )
}

// The picker lists the reading the platform uses and the Part II data. Part I as written
// is listed only while one of its datasets is open through a direct link, or if ours is not stored.
function pickerReadings(datasets, datasetId) {
  const openReading = datasets.find((dataset) => dataset.id === datasetId)?.reading
  const platformReadingStored = datasets.some((dataset) => dataset.reading === PLATFORM_READING)
  return Object.keys(READING_LABELS).filter(
    (reading) =>
      reading === PLATFORM_READING ||
      ALWAYS_LISTED.includes(reading) ||
      reading === openReading ||
      !platformReadingStored ||
      (reading === CUSTOM_READING && datasets.some((dataset) => dataset.reading === CUSTOM_READING)),
  )
}

// A tea leaf in a rounded square.
function BrandMark() {
  return (
    <svg className="brand-mark" viewBox="0 0 32 32" aria-hidden="true">
      <rect x="1" y="1" width="30" height="30" rx="9" />
      <path d="M9 23c0-8 5-13 14-14-1 9-6 14-14 14z" />
      <path d="M9 23l8-8" />
    </svg>
  )
}

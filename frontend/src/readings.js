// The two versions of the scenario data, and what the missing-history setting assumes.

// The Section 17 corrected fixtures are the ones Part II builds on, so the platform uses them.
export const PLATFORM_READING = 'corrected'

export const READING_LABELS = { corrected: 'Corrected (Section 17)', part1: 'Part I (as written)' }

export const MISSING_HISTORY_NOTES = {
  rate_held: 'the observed error rate is assumed to have held for the whole window',
  clean_prior: 'the part with no data is assumed to have had the same traffic and no errors',
}

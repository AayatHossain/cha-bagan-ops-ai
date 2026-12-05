// The two versions of the scenario data, and what the missing-history setting assumes.

// The Section 17 corrected fixtures are the ones Part II builds on, so the platform uses them.
export const PLATFORM_READING = 'corrected'

export const READING_LABELS = {
  corrected: 'Corrected (Section 17)',
  custom: 'Your own problems',
  advanced: 'Part II scenarios (I to Q)',
  variant: 'Part II variants',
  part1: 'Part I (as written)',
}

// Readings always listed in the picker, beside the one the platform uses for Part I.
export const ALWAYS_LISTED = ['advanced', 'variant']

// Problems typed into the Walkthrough's form; listed once one exists.
export const CUSTOM_READING = 'custom'

export const MISSING_HISTORY_NOTES = {
  rate_held: 'the observed error rate is assumed to have held for the whole window',
  clean_prior: 'the part with no data is assumed to have had the same traffic and no errors',
}

// Number and time formatting shared by the components.

const wholeNumber = new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 })
const anyNumber = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 })

export const count = (value) => wholeNumber.format(value)

export const number = (value) => anyNumber.format(value)

export const percent = (ratio, digits = 2) => `${(ratio * 100).toFixed(digits)}%`

// An objective such as 0.999 as "99.9%", with no padding zeros.
export const exactPercent = (ratio) => `${Number((ratio * 100).toFixed(4))}%`

export const burnRate = (value) => `${value.toFixed(1)}×`

export const times = (value) => `${value.toFixed(2)}×`

// The backend sends UTC; the display offset (for example "+06:00") comes from the configuration.
export function localTime(utcTimestamp, utcOffset) {
  const sign = utcOffset.startsWith('-') ? -1 : 1
  const [hours, minutes] = utcOffset.slice(1).split(':').map(Number)
  const shifted = new Date(new Date(utcTimestamp).getTime() + sign * (hours * 60 + minutes) * 60_000)
  return `${shifted.toISOString().slice(0, 19).replace('T', ' ')} (UTC${utcOffset})`
}

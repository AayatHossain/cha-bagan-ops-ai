import { createContext, useContext } from 'react'

// The Walkthrough shows each panel in brief; every other page shows it in full.
export const CompactContext = createContext(false)
export const useCompact = () => useContext(CompactContext)

import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
// Bundled with the app, so the font also works without internet at the venue.
import '@fontsource-variable/archivo/standard.css'
import App from './App.jsx'
import './styles.css'

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <App />
  </StrictMode>,
)

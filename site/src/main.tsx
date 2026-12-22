import { StrictMode } from 'react'
import { createRoot, hydrateRoot } from 'react-dom/client'
import App from './App'
import '@fontsource/funnel-display/latin-300.css'
import '@fontsource/funnel-display/latin-400.css'
import '@fontsource/funnel-display/latin-500.css'
import '@fontsource/funnel-sans/latin-400.css'
import '@fontsource/funnel-sans/latin-500.css'
import './styles/site.css'

const root = document.getElementById('root')!
const app = (
  <StrictMode>
    <App />
  </StrictMode>
)

// The built page ships prerendered HTML; the dev server does not.
if (root.firstElementChild) hydrateRoot(root, app)
else createRoot(root).render(app)

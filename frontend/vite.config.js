import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [react()],
  server: {
    // The backend runs separately; /api calls are forwarded to it.
    proxy: { '/api': 'http://127.0.0.1:8000' },
  },
})

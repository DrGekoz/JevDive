import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// Served from https://drgekoz.github.io/JevDive/
export default defineConfig({
  base: '/JevDive/',
  plugins: [react()],
})

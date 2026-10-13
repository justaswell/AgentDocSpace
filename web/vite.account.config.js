import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath } from 'node:url'

export default defineConfig({
  root: fileURLToPath(new URL('./account', import.meta.url)),
  plugins: [vue()],
  build: { outDir: '../dist-account', emptyOutDir: true },
  server: { host: '127.0.0.1', port: 54933, strictPort: true,
    proxy: { '/api/account': { target: process.env.VITE_ACCOUNT_API_TARGET || 'http://127.0.0.1:54934' } } },
})

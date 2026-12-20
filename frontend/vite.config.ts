import { resolve } from 'node:path'
import { defineConfig, loadEnv } from 'vite'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  return {
    cacheDir: mode === 'e2e' ? 'node_modules/.vite-e2e' : 'node_modules/.vite',
    server: {
      port: 5173, strictPort: true,
      proxy: { '/api': { target: env.DASHBOARD_API_TARGET || 'http://127.0.0.1:5000', changeOrigin: false } },
    },
    preview: { port: 4173, strictPort: true },
    // Dashboard and the hosted widget iframe are separate pages with separate bundles.
    build: { rollupOptions: { input: { main: resolve(__dirname, 'index.html'), embed: resolve(__dirname, 'embed.html') } } },
  }
})

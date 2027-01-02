import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig(({ mode }) => ({
  plugins: [react()],
  define: mode !== 'demo' ? { 'import.meta.env.VITE_HIVE_SOURCE': JSON.stringify('hive') } : {},
  server: {
    port: Number(process.env.PORT) || 5173,
    strictPort: !!process.env.PORT,
    // Development: talk to the autonomous-hive backend same-origin (cookies + WebSocket).
    proxy: { '/api': { target: process.env.HIVE_BACKEND || 'http://127.0.0.1:8000', ws: true } },
  },
  build: {
    target: 'es2022',
    sourcemap: false,
    rollupOptions: { input: { console: 'index.html', chinese: 'zh/index.html' } },
  },
}));

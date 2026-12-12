import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';

export default defineConfig({
  root: fileURLToPath(new URL('.', import.meta.url)),
  cacheDir: '.vite-cache',
  server: {
    proxy: {
      '/api': { target: 'http://127.0.0.1:8000' },
    },
  },
});

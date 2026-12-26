import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { createHash } from 'node:crypto';

// Stamp a content hash on the app.js / app.css links in index.html, so a browser never
// pairs a new page with an old cached bundle after an update (file names stay the same).
function stampBundle() {
  return {
    name: 'eair-stamp-bundle',
    apply: 'build',
    transformIndexHtml: {
      order: 'post',
      handler(html, ctx) {
        const h = createHash('sha256');
        for (const name of Object.keys(ctx.bundle || {}).sort()) {
          const f = ctx.bundle[name];
          if (name.endsWith('.html')) continue;
          h.update(name); h.update(f.type === 'chunk' ? f.code : f.source);
        }
        const v = h.digest('hex').slice(0, 10);
        return html.replace(/(\/static\/app\.(?:js|css))"/g, `$1?v=${v}"`);
      },
    },
  };
}

export default defineConfig({
  base: '/static/',
  plugins: [react(), stampBundle()],
  build: {
    outDir:      '../backend/static',
    emptyOutDir: false,
    rollupOptions: {
      output: {
        entryFileNames: 'app.js',
        chunkFileNames: 'app-[name].js',
        assetFileNames: 'app[extname]',
      },
    },
  },
  server: {
    proxy: {
      '/api':    'http://localhost:8000',
      '/ws':     { target: 'ws://localhost:8000', ws: true },
      '/auth':   'http://localhost:8000',
      '/static': 'http://localhost:8000',
    },
  },
});

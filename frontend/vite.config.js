import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'path'

// https://vitejs.dev/config/
export default defineConfig({
  plugins: [
    react(),
  ],
  server: {
    host: '0.0.0.0',
    port: 5173,
    proxy: {
      '/api': 'http://127.0.0.1:5000',
      '/socket.io': {
        target: 'http://127.0.0.1:5000',
        ws: true,
      },
    },
  },
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
      "events": "events/",
      "util": "util/",
    },
    extensions: ['.js', '.jsx', '.json'],
  },
  define: {
    // Polyfill for simple-peer (expects Node.js global)
    global: 'globalThis',
    'process.env': '{}',
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    rollupOptions: {
      output: {
        manualChunks: undefined,
      },
    },
  },
  ssr: {
    noExternal: [],
  },
  test: {
    environment: 'jsdom',
    setupFiles: './src/test/setup.js',
    coverage: {
      provider: 'v8',
      reporter: ['text', 'json-summary'],
      // The session and API layers, and everything a candidate uses while
      // taking an assessment. `npm run check` fails if a group drops below
      // its floor.
      include: [
        'src/services/session.js',
        'src/services/api.js',
        'src/pages/AssessmentPage.jsx',
        'src/components/assessment/**',
        'src/lib/assessment.js',
        'src/lib/codeDrafts.js',
        'src/lib/integrity.js',
      ],
      thresholds: {
        lines: 80,
        functions: 80,
        branches: 80,
        statements: 80,
        'src/pages/AssessmentPage.jsx': {
          lines: 87,
          functions: 80,
          branches: 80,
          statements: 85,
        },
        'src/components/assessment/**': {
          lines: 88,
          functions: 80,
          branches: 85,
          statements: 85,
        },
        'src/lib/{assessment,codeDrafts,integrity}.js': {
          lines: 95,
          functions: 95,
          branches: 90,
          statements: 95,
        },
      },
    },
  },
})

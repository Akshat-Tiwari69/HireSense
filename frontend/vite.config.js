import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import fs from 'fs'
import path from 'path'

// Face detection (#54) runs MediaPipe's wasm runtime, which must be served from
// our own origin under the production CSP. Rather than committing ~15 MB of
// binaries, serve them from node_modules in dev and copy them into the build.
const MEDIAPIPE_WASM_DIR = path.resolve(__dirname, 'node_modules/@mediapipe/tasks-vision/wasm')
const MEDIAPIPE_FILES = ['vision_wasm_internal.js', 'vision_wasm_internal.wasm']
const MEDIAPIPE_PUBLIC_PATH = 'mediapipe'

const mediapipeWasm = () => ({
  name: 'hiresense-mediapipe-wasm',
  configureServer(server) {
    server.middlewares.use(`/${MEDIAPIPE_PUBLIC_PATH}`, (req, res, next) => {
      const name = path.basename(new URL(req.url, 'http://localhost').pathname)
      if (!MEDIAPIPE_FILES.includes(name)) return next()
      res.setHeader('Content-Type', name.endsWith('.wasm') ? 'application/wasm' : 'text/javascript')
      fs.createReadStream(path.join(MEDIAPIPE_WASM_DIR, name)).pipe(res)
    })
  },
  generateBundle() {
    for (const name of MEDIAPIPE_FILES) {
      this.emitFile({
        type: 'asset',
        fileName: `${MEDIAPIPE_PUBLIC_PATH}/${name}`,
        source: fs.readFileSync(path.join(MEDIAPIPE_WASM_DIR, name)),
      })
    }
  },
})

// Where the development server and `vite preview` send API calls and sockets.
const BACKEND_URL = process.env.HIRESENSE_BACKEND_URL || 'http://127.0.0.1:5000'

// Link previews and robots.txt need the site's full address.
const SITE_URL = (process.env.VITE_SITE_URL || 'https://hiresense.tiwaribabu.in').replace(/\/+$/, '')

const siteAddress = () => ({
  name: 'hiresense-site-address',
  transformIndexHtml: (html) => html.replaceAll('%SITE_URL%', SITE_URL),
  generateBundle() {
    this.emitFile({
      type: 'asset',
      fileName: 'robots.txt',
      source: [
        '# Staff and candidate-only pages have nothing for a search engine.',
        'User-agent: *',
        ...['/assessment', '/dashboard', '/interviewer-dashboard', '/admin', '/proctor',
          '/forgot-password', '/reset-password'].map((path) => `Disallow: ${path}`),
        '',
        `Sitemap: ${SITE_URL}/api/sitemap.xml`,
        '',
      ].join('\n'),
    })
  },
})

// https://vitejs.dev/config/
export default defineConfig({
  plugins: [
    react(),
    mediapipeWasm(),
    siteAddress(),
  ],
  server: {
    host: '0.0.0.0',
    port: 5173,
    proxy: {
      '/api': BACKEND_URL,
      '/socket.io': {
        target: BACKEND_URL,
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
        'src/lib/proctoring.js',
        'src/hooks/useFaceDetection.js',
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
        'src/lib/{assessment,codeDrafts,integrity,proctoring}.js': {
          lines: 95,
          functions: 95,
          branches: 90,
          statements: 95,
        },
      },
    },
  },
})

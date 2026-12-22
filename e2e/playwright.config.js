import { mkdirSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig, devices } from '@playwright/test';

// The browser uses `vite preview` of the production build, which proxies /api
// and /socket.io to the backend on 127.0.0.1:5000 (see frontend/vite.config.js),
// the same split as Caddy in production. See README.md for running it locally.
const FRONTEND = 'http://127.0.0.1:4173';
const ci = Boolean(process.env.CI);

const databaseUrl = process.env.E2E_DATABASE_URL;
if (!databaseUrl) throw new Error('Set E2E_DATABASE_URL to the end-to-end database (see e2e/README.md).');

// The backend's log, kept for a failed run (CI uploads it with the traces).
const logDirectory = fileURLToPath(new URL('./logs/', import.meta.url));
mkdirSync(logDirectory, { recursive: true });

export default defineConfig({
  testDir: './tests',
  globalSetup: './global-setup.js',
  // One worker: the tests share one backend and its rate limits.
  workers: 1,
  forbidOnly: ci,
  retries: 0,
  timeout: 60_000,
  expect: { timeout: 20_000 },
  reporter: ci ? [['list'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL: FRONTEND,
    timezoneId: 'Asia/Kolkata',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    launchOptions: {
      // A synthetic camera, accepted without a prompt, for the proctored assessment.
      args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream'],
      // Only for a machine whose preinstalled Chromium belongs to another Playwright version.
      executablePath: process.env.E2E_CHROMIUM || undefined,
    },
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: [
    {
      // Production's command (deploy/hiresense.service), with test settings:
      // DEMO_MODE records every email in email_logs instead of sending it, and
      // with no OPENAI_API_KEY resumes and questions use the built-in fallbacks.
      command: [
        JSON.stringify(process.env.E2E_PYTHON || 'python'), '-m', 'gunicorn',
        '--worker-class', 'eventlet', '--workers', '1', '--worker-connections', '512',
        '--bind', '127.0.0.1:5000', '--timeout', '90', '--graceful-timeout', '30',
        '--error-logfile', JSON.stringify(path.join(logDirectory, 'backend.log')), '--capture-output',
        'app:app_with_socketio',
      ].join(' '),
      cwd: '../backend',
      url: 'http://127.0.0.1:5000/api/health/ready',
      // Never another server on the port, which could use another database.
      reuseExistingServer: false,
      timeout: 120_000,
      env: {
        APP_ENV: 'test',
        DATABASE_URL: databaseUrl,
        JWT_SECRET_KEY: 'e2e-only-signing-key-0123456789-abcdefghij',
        FRONTEND_URL: FRONTEND,
        CORS_ORIGINS: FRONTEND,
        DEMO_MODE: 'true',
        CODE_RUNNER_ENABLED: 'false',
        // As in production behind Caddy: a test can come from its own address (staff-session.spec.js).
        TRUST_PROXY_HOPS: '1',
        OPENAI_API_KEY: '',
        UPLOAD_FOLDER: process.env.E2E_UPLOAD_FOLDER || path.join(os.tmpdir(), 'hiresense-e2e-uploads'),
        PYTHONDONTWRITEBYTECODE: '1',
      },
    },
    {
      command: 'npm run preview -- --host 127.0.0.1 --port 4173 --strictPort',
      cwd: '../frontend',
      url: FRONTEND,
      reuseExistingServer: false,
      timeout: 60_000,
    },
  ],
});

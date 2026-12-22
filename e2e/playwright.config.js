import { randomInt } from 'node:crypto';
import { mkdirSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig, devices } from '@playwright/test';
import { SECOND_FRONTEND } from './support/staff.js';

// The browser uses `vite preview` of the production build, which proxies /api
// and /socket.io to the backend on 127.0.0.1:5000 (see frontend/vite.config.js),
// the same split as Caddy in production. See README.md for running it locally.
const FRONTEND = 'http://127.0.0.1:4173';
const runAddress = `198.18.${randomInt(256)}.${randomInt(256)}`;
const ci = Boolean(process.env.CI);

const databaseUrl = process.env.E2E_DATABASE_URL;
if (!databaseUrl) throw new Error('Set E2E_DATABASE_URL to the end-to-end database (see e2e/README.md).');

// The backend's log, kept for a failed run (CI uploads it with the traces).
const logDirectory = fileURLToPath(new URL('./logs/', import.meta.url));
mkdirSync(logDirectory, { recursive: true });

// Production's command (deploy/hiresense.service), with test settings: DEMO_MODE
// records every email in email_logs instead of sending it, and with no
// OPENAI_API_KEY resumes and questions use the built-in fallbacks.
function backend({ port, log, env = {} }) {
  return {
    command: [
      JSON.stringify(process.env.E2E_PYTHON || 'python'), '-m', 'gunicorn',
      '--bind', `127.0.0.1:${port}`, '--timeout', '90', '--graceful-timeout', '30',
      '--error-logfile', JSON.stringify(path.join(logDirectory, log)), '--capture-output',
      'app:app_with_socketio',
    ].join(' '),
    cwd: '../backend',
    url: `http://127.0.0.1:${port}/api/health/ready`,
    // Never another server on the port, which could use another database.
    reuseExistingServer: false,
    timeout: 120_000,
    env: {
      APP_ENV: 'test',
      DATABASE_URL: databaseUrl,
      REDIS_URL: process.env.E2E_REDIS_URL || 'redis://127.0.0.1:6379/0',
      JWT_SECRET_KEY: 'e2e-only-signing-key-0123456789-abcdefghij',
      FRONTEND_URL: FRONTEND,
      CORS_ORIGINS: `${FRONTEND},${SECOND_FRONTEND}`,
      DEMO_MODE: 'true',
      CODE_RUNNER_ENABLED: 'false',
      // As in production behind Caddy: a test can come from its own address (staff-session.spec.js).
      TRUST_PROXY_HOPS: '1',
      OPENAI_API_KEY: '',
      UPLOAD_FOLDER: process.env.E2E_UPLOAD_FOLDER || path.join(os.tmpdir(), 'hiresense-e2e-uploads'),
      PYTHONDONTWRITEBYTECODE: '1',
      ...env,
    },
  };
}

function preview({ address, port }) {
  return {
    // Two previews of one build run at once, which Vite otherwise refuses.
    command: `npm run preview -- --host 127.0.0.1 --port ${new URL(address).port} --strictPort --bypass-lock`,
    cwd: '../frontend',
    url: address,
    reuseExistingServer: false,
    timeout: 60_000,
    env: { HIRESENSE_BACKEND_URL: `http://127.0.0.1:${port}` },
  };
}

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
    // An address of its own for each run: Redis keeps the rate limits of earlier runs.
    extraHTTPHeaders: { 'X-Forwarded-For': runAddress },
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
    backend({ port: 5000, log: 'backend.log' }),
    preview({ address: FRONTEND, port: 5000 }),
    // A second server that shares the database and Redis with the first, for
    // live-proctoring.spec.js. It leaves background work to the first.
    backend({ port: 5001, log: 'backend-2.log', env: { BACKGROUND_TASKS_ENABLED: 'false' } }),
    preview({ address: SECOND_FRONTEND, port: 5001 }),
  ],
});

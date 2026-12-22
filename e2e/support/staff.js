import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { expect } from '@playwright/test';

// The accounts prepare_database.py creates.
export const STAFF = JSON.parse(readFileSync(new URL('../staff.json', import.meta.url), 'utf8'));
export const STAFF_PASSWORD = process.env.E2E_STAFF_PASSWORD || 'hiresense-e2e-only';
// The same app served by a second backend (playwright.config.js).
export const SECOND_FRONTEND = 'http://127.0.0.1:4174';
// Where the frontend keeps a staff session (frontend/src/services/session.js).
const STAFF_SESSION_KEY = 'hiresense.staff-session.v1';

/** Sign in through the login form and wait for the role's workspace. */
export async function signIn(page, role) {
  const account = STAFF[role];
  await page.goto('/login');
  await page.getByLabel('Work email').fill(account.email);
  await page.getByLabel('Password', { exact: true }).fill(STAFF_PASSWORD);
  await page.getByRole('button', { name: 'Continue to workspace' }).click();
  // A refused sign-in (such as the 10-a-minute limit) fails here, not at the test's timeout.
  await expect(page, `${role} sign-in should open ${account.home}`).toHaveURL(new RegExp(`${account.home}$`));
}

// The login endpoint allows 10 attempts a minute from one address, so
// global-setup.js signs each role in through the API once per run and the
// tests reuse those sessions; only the hiring flow uses the login form.
export const SESSIONS_FILE = fileURLToPath(new URL('../.auth/sessions.json', import.meta.url));
let sessions;

export const staffSession = (role) => {
  sessions ??= JSON.parse(readFileSync(SESSIONS_FILE, 'utf8'));
  return sessions[role];
};

/** Open the role's workspace already signed in. The hiring flow tests the login form itself. */
export async function openWorkspace(page, role, origin = '') {
  const session = staffSession(role);
  await page.addInitScript(([key, value]) => window.sessionStorage.setItem(key, value),
    [STAFF_SESSION_KEY, JSON.stringify(session)]);
  await page.goto(`${origin}${STAFF[role].home}`);
}

/** Post an open role as the admin; returns its id and title. */
export async function postJob(request, title) {
  const { token } = staffSession('admin');
  const response = await request.post('/api/jobs/postings', {
    headers: { Authorization: `Bearer ${token}` },
    data: {
      title,
      department: 'Analytics',
      description: 'Turn hiring and product data into decisions the business can act on.',
      required_skills: ['SQL', 'Python', 'Tableau'],
      preferred_skills: ['dbt'],
      min_experience: 2,
      max_experience: 6,
      experience_level: 'mid',
      work_mode: 'Hybrid',
    },
  });
  expect(response.status(), await response.text()).toBe(201);
  return { id: (await response.json()).data.id, title };
}

/** Six random letters, so names and titles stay unique in a reused database. */
export function uniqueWord() {
  const letters = Array.from({ length: 6 }, () => String.fromCharCode(97 + Math.floor(Math.random() * 26)));
  return letters[0].toUpperCase() + letters.slice(1).join('');
}

/**
 * Collect browser errors and failed API answers the page meets. Call it before
 * the page loads anything; call the returned function to assert there were none.
 * By default only server errors count; `refusals: true` counts 4xx answers too.
 */
export function watchForErrors(page, label, { refusals = false } = {}) {
  const problems = [];
  page.on('pageerror', (error) => problems.push(`${label}: ${error.message}`));
  page.on('response', (response) => {
    const { pathname } = new URL(response.url());
    const failed = response.status() >= 500 || (refusals && response.status() >= 400);
    if (failed && pathname.startsWith('/api/')) problems.push(`${label}: ${response.status()} from ${pathname}`);
  });
  return () => expect(problems, 'browser errors and failed API calls').toEqual([]);
}

/** Resolves once every API request the page started has finished. */
export function trackApiRequests(page) {
  let pending = 0;
  const isApi = (request) => new URL(request.url()).pathname.startsWith('/api/');
  page.on('request', (request) => { if (isApi(request)) pending += 1; });
  const done = (request) => { if (isApi(request)) pending -= 1; };
  page.on('requestfinished', done);
  page.on('requestfailed', done);
  return () => expect.poll(() => pending, { message: 'API requests still running' }).toBe(0);
}

import { mkdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { expect, request as playwrightRequest } from '@playwright/test';
import { SESSIONS_FILE, STAFF, STAFF_PASSWORD } from './support/staff.js';

// Sign every staff role in once through the API (see support/staff.js).
export default async function globalSetup(config) {
  const { baseURL, extraHTTPHeaders } = config.projects[0].use;
  const api = await playwrightRequest.newContext({ baseURL, extraHTTPHeaders });
  try {
    const sessions = {};
    for (const [role, account] of Object.entries(STAFF)) {
      const response = await api.post('/api/auth/login', {
        data: { email: account.email, password: STAFF_PASSWORD },
      });
      expect(response.status(), `${role} sign-in: ${await response.text()}`).toBe(200);
      const { access_token: token, user } = (await response.json()).data;
      sessions[role] = { token, user };
    }
    mkdirSync(path.dirname(SESSIONS_FILE), { recursive: true });
    writeFileSync(SESSIONS_FILE, JSON.stringify(sessions), { mode: 0o600 });
  } finally {
    await api.dispose();
  }
}

import { readFileSync } from 'node:fs';
import { expect, test } from '@playwright/test';
import { SESSIONS_FILE, STAFF, STAFF_PASSWORD, signIn } from '../support/staff.js';

const NEW_PASSWORD = 'e2e-changed-password-2';

// Only this test uses the super admin account, so changing its password signs
// no other test out. global-setup.js signed it in through the API: that
// session stands for another device, and must end with the change.
test('a staff member changes their password, and their other sessions end', async ({ page, request }) => {
  const account = STAFF.super_admin;
  const earlier = JSON.parse(readFileSync(SESSIONS_FILE, 'utf8')).super_admin.token;
  const bearer = (token) => ({ Authorization: `Bearer ${token}` });
  expect((await request.get('/api/auth/verify', { headers: bearer(earlier) })).status()).toBe(200);

  await signIn(page, 'super_admin');
  let changed = false;
  try {
    await test.step('change the password from the workspace', async () => {
      await page.getByRole('button', { name: 'Change password' }).click();
      const dialog = page.getByRole('dialog', { name: 'Change your password' });
      await dialog.getByLabel('Current password').fill(STAFF_PASSWORD);
      await dialog.getByLabel('New password', { exact: true }).fill(NEW_PASSWORD);
      await dialog.getByLabel('Type the new password again').fill(NEW_PASSWORD);
      await dialog.getByRole('button', { name: 'Change password' }).click();
      await expect(page.getByText('Password changed', { exact: true })).toBeVisible();
      await expect(dialog).toBeHidden();
      changed = true;
    });

    await test.step('this tab stays signed in, the other session ends', async () => {
      await page.reload();
      await expect(page.getByRole('heading', { level: 1, name: 'Hiring operations' })).toBeVisible();
      expect((await request.get('/api/auth/verify', { headers: bearer(earlier) })).status()).toBe(401);
    });

    await test.step('only the new password signs in', async () => {
      await page.getByRole('button', { name: 'Sign out' }).click();
      await expect(page).toHaveURL(/\/login$/);
      const refused = await request.post('/api/auth/login', {
        data: { email: account.email, password: STAFF_PASSWORD },
      });
      expect(refused.status()).toBe(401);
      await page.getByLabel('Work email').fill(account.email);
      await page.getByLabel('Password', { exact: true }).fill(NEW_PASSWORD);
      await page.getByRole('button', { name: 'Continue to workspace' }).click();
      await expect(page).toHaveURL(/\/admin$/);
    });
  } finally {
    // Put the old password back, so the next run can sign in without a new database.
    if (changed) {
      let token = await page.evaluate(
        () => JSON.parse(sessionStorage.getItem('hiresense.staff-session.v1') || 'null')?.token,
      ).catch(() => null);
      if (!token) {
        const login = await request.post('/api/auth/login', { data: { email: account.email, password: NEW_PASSWORD } });
        token = (await login.json()).data?.access_token;
      }
      const restored = await request.post('/api/auth/change-password', {
        headers: bearer(token),
        data: { current_password: NEW_PASSWORD, new_password: STAFF_PASSWORD },
      });
      expect(restored.status(), await restored.text()).toBe(200);
    }
  }
});

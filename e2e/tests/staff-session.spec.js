import { expect, test } from '@playwright/test';
import { expectAccessible } from '../support/accessibility.js';
import { signIn } from '../support/staff.js';

// These sign-ins are above the 10 a minute that one address may make in a run,
// so they come from another one.
test.use({ extraHTTPHeaders: { 'X-Forwarded-For': '192.0.2.10' } });

const MINUTE = 60_000;
const storedToken = (page) => page.evaluate(
  () => JSON.parse(sessionStorage.getItem('hiresense.staff-session.v1') || 'null')?.token,
);

// The browser's clock is moved, so an hour passes in a moment. The server's
// stays where it is and renews the token as it would for a real user.
test('an idle session warns, is renewed on request, and ends with a message', async ({ page, request }) => {
  await page.clock.install();
  await signIn(page, 'proctor');
  const first = await storedToken(page);

  await test.step('two minutes before the end, the user is asked', async () => {
    await page.clock.runFor(58 * MINUTE + 5000);
    const dialog = page.getByRole('dialog', { name: 'Are you still there?' });
    await expect(dialog).toBeVisible();
    // The page and the dialog fade in; half-transparent text would fail the scan.
    await page.evaluate(() => Promise.all(
      document.getAnimations()
        .filter((animation) => animation.effect.getComputedTiming().iterations !== Infinity)
        .map((animation) => animation.finished),
    ));
    await expectAccessible(page, 'the session expiry dialog');
    await dialog.getByRole('button', { name: 'Stay signed in' }).click();
    await expect(dialog).toBeHidden();
    expect(await storedToken(page)).not.toBe(first);
  });

  await test.step('left alone, the session ends on the sign-in page', async () => {
    await page.clock.runFor(61 * MINUTE);
    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByRole('status')).toHaveText('Your session expired. Please sign in again.');
    expect(await storedToken(page)).toBeUndefined();
  });

  await test.step('signing out ends the session on the server too', async () => {
    await signIn(page, 'proctor');
    const token = await storedToken(page);
    const verify = () => request.get('/api/auth/verify', { headers: { Authorization: `Bearer ${token}` } });
    expect((await verify()).status()).toBe(200);
    await page.getByRole('button', { name: 'Sign out' }).click();
    await expect(page).toHaveURL(/\/login$/);
    await expect.poll(async () => (await verify()).status()).toBe(401);
  });
});

test('a token the server does not accept leads back to the sign-in page', async ({ page }) => {
  await signIn(page, 'interviewer');
  await page.evaluate(() => {
    const key = 'hiresense.staff-session.v1';
    const session = JSON.parse(sessionStorage.getItem(key));
    sessionStorage.setItem(key, JSON.stringify({ ...session, token: 'broken' }));
  });
  await page.reload();

  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByRole('status')).toHaveText('Your session expired. Please sign in again.');
});

import { expect, test } from '@playwright/test';
import { openWorkspace, trackApiRequests, watchForErrors } from '../support/staff.js';

const WORKSPACES = {
  admin: 'Hiring operations',
  interviewer: 'Candidate pipeline',
  proctor: 'Assessment integrity',
};

// Every staff workspace opens, and so does each of its tabs, without a browser
// error or a refused or failed API call.
for (const [role, heading] of Object.entries(WORKSPACES)) {
  test(`the ${role} workspace opens every tab cleanly`, async ({ page }) => {
    const errors = watchForErrors(page, role, { refusals: true });
    const settled = trackApiRequests(page);
    await openWorkspace(page, role);
    await expect(page.getByRole('heading', { level: 1, name: heading })).toBeVisible();
    await settled();
    // An interviewer's workspace is a single page; the others have tabs.
    const tabs = page.getByRole('main').getByRole('tablist').first().getByRole('tab');
    const count = await tabs.count();
    for (let index = 0; index < count; index += 1) {
      const tab = tabs.nth(index);
      await tab.click();
      await expect(tab).toHaveAttribute('aria-selected', 'true');
      await expect(page.getByRole('tabpanel')).toBeVisible();
      await settled();
    }
    errors();
  });
}

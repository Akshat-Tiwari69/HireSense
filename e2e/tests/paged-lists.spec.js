import { expect, test } from '@playwright/test';
import { expectAccessible } from '../support/accessibility.js';
import { openWorkspace, postJob, uniqueWord, watchForErrors } from '../support/staff.js';

test.use({ contextOptions: { reducedMotion: 'reduce' } });

test('long lists page and search on the server, and the address keeps the place', async ({ browser, page, request }) => {
  const word = uniqueWord();
  // One page holds 25 roles.
  for (let number = 1; number <= 26; number += 1) await postJob(request, `Lister ${word} ${number}`);

  const errors = watchForErrors(page, 'admin', { refusals: true });
  await openWorkspace(page, 'admin');
  await page.getByRole('tab', { name: 'Roles' }).click();
  await page.getByLabel('Search roles').fill(`lister ${word}`);
  const pages = page.getByRole('navigation', { name: 'Role pages' });
  await expect(pages).toContainText('1–25 of 26');
  await expectAccessible(page, 'paged roles');
  await pages.getByRole('button', { name: 'Next' }).click();
  const table = page.getByRole('table', { name: 'Job postings' });
  await expect(table).toContainText(`Lister ${word} 1`);
  await expect(pages).toContainText('26–26 of 26');

  await page.reload();
  await expect(page.getByRole('tab', { name: 'Roles' })).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByLabel('Search roles')).toHaveValue(`lister ${word}`);
  await expect(pages).toContainText('26–26 of 26');
  await page.goBack();
  await expect(pages).toContainText('1–25 of 26');
  errors();

  const visitor = await browser.newPage();
  await visitor.goto(`/jobs?q=${word}&page=2`);
  await expect(visitor.getByText('26 open positions')).toBeVisible();
  await expect(visitor.getByRole('heading', { name: `Lister ${word} 1` })).toBeVisible();
  await visitor.close();
});

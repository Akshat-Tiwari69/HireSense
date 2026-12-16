import { expect, test } from '@playwright/test';
import { resumePdf, zipArchive } from '../support/documents.js';
import { openWorkspace, postJob, uniqueWord, watchForErrors } from '../support/staff.js';

test('the admin imports a ZIP of resumes for a role', async ({ page, request }) => {
  test.setTimeout(3 * 60_000);
  const word = uniqueWord();
  const job = await postJob(request, `Support Engineer ${word}`);
  const people = ['Kabir', 'Tara'].map((first) => ({
    name: `${first} ${word}`,
    email: `${first.toLowerCase()}.${word.toLowerCase()}@example.com`,
    file: `${first.toLowerCase()}-${word.toLowerCase()}.pdf`,
  }));
  const archive = zipArchive(people.map((person) => ({
    name: person.file,
    buffer: resumePdf([
      person.name,
      `${person.email} | +91 91234 56789`,
      'Skills: Linux, SQL, Python, customer support',
      'Experience: 3 years of professional experience',
    ]),
  })));

  const errors = watchForErrors(page, 'admin');
  await openWorkspace(page, 'admin');
  await page.getByRole('tab', { name: 'Resume import' }).click();
  await page.getByLabel('Select the target role').click();
  await page.getByRole('option', { name: new RegExp(job.title) }).click();
  await page.locator('#bulk-zip-input').setInputFiles({
    name: `resumes-${word.toLowerCase()}.zip`, mimeType: 'application/zip', buffer: archive,
  });
  await page.getByRole('button', { name: 'Upload and process' }).click();

  const results = page.getByRole('table', { name: 'Resume import results' });
  for (const person of people) {
    const row = results.getByRole('row').filter({ hasText: person.file });
    await expect(row.getByText('Added')).toBeVisible({ timeout: 90_000 });
    await expect(row).toContainText(person.email);
  }
  errors();
});

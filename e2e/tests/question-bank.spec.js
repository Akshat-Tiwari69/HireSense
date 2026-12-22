import { expect, test } from '@playwright/test';
import { expectAccessible } from '../support/accessibility.js';
import { resumePdf } from '../support/documents.js';
import { openWorkspace, postJob, uniqueWord, watchForErrors } from '../support/staff.js';

test.use({ contextOptions: { reducedMotion: 'reduce' } });

test('the admin reviews an uploaded question bank and attaches it to a role', async ({ page, request }) => {
  test.setTimeout(2 * 60_000);
  const word = uniqueWord();
  const job = await postJob(request, `Bank Tester ${word}`);
  const file = `questions-${word.toLowerCase()}.pdf`;
  page.on('dialog', (dialog) => dialog.accept());

  const errors = watchForErrors(page, 'admin');
  await openWorkspace(page, 'admin');
  await page.getByRole('tab', { name: 'Questions' }).click();
  await page.getByLabel('Question document (PDF or DOCX)').setInputFiles({
    name: file,
    mimeType: 'application/pdf',
    buffer: resumePdf([
      '1. Which SQL clause filters grouped rows?',
      'A) WHERE', 'B) HAVING', 'C) ORDER BY', 'D) LIMIT', 'Answer: A',
      '2. Which SQL statement removes chosen rows?',
      'A) DROP', 'B) ALTER', 'C) DELETE', 'D) SELECT', 'Answer: C',
    ]),
  });
  await page.getByRole('button', { name: 'Upload and parse' }).click();

  // The review opens by itself. The document's first answer is wrong.
  const review = page.getByRole('dialog', { name: file });
  await expect(review.getByText('2 questions ready')).toBeVisible({ timeout: 60_000 });
  await expect(review.getByRole('radio', { name: 'Option A is the correct answer to question 1' })).toBeChecked();
  await review.getByRole('radio', { name: 'Option B is the correct answer to question 1' }).check();
  await review.getByLabel(job.title).check();
  await review.getByRole('button', { name: 'Add question' }).click();
  await expect(review.getByText('1 of 3 needs a fix')).toBeVisible();
  await expect(review.getByRole('button', { name: 'Approve and activate' })).toBeDisabled();
  await expectAccessible(page, 'question bank review');
  await review.getByRole('button', { name: 'Delete question 3' }).click();
  await review.getByRole('button', { name: 'Approve and activate' }).click();
  await expect(review).toBeHidden();

  const bank = page.getByRole('article').filter({ hasText: file });
  await expect(bank.getByText(`Used for ${job.title}`)).toBeVisible();
  await expect(bank.getByRole('button', { name: `Deactivate ${file}` })).toBeVisible();
  await expectAccessible(page, 'question library');

  await bank.getByRole('button', { name: `Review ${file}` }).click();
  await expect(review.getByRole('radio', { name: 'Option B is the correct answer to question 1' })).toBeChecked();
  if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT });
  await review.getByRole('button', { name: 'Cancel' }).click();
  await bank.getByRole('button', { name: `Delete ${file}` }).click();
  await expect(bank).toBeHidden();
  errors();
});

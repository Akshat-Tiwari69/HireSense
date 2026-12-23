import { expect, test } from '@playwright/test';
import { resumePdf } from '../support/documents.js';
import { STAFF, postJob, signIn, uniqueWord, watchForErrors } from '../support/staff.js';

// Staff schedule in their own time zone; the form takes a local date and time.
const TIME_ZONE = 'Asia/Kolkata';

const localDateAndTime = (instant) => {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat('en-CA', {
      timeZone: TIME_ZONE,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23',
    }).formatToParts(instant).map(({ type, value }) => [type, value]),
  );
  return { date: `${parts.year}-${parts.month}-${parts.day}`, time: `${parts.hour}:${parts.minute}` };
};

/** Answer every item of a section with its first option, then press the section's last button. */
const answerSection = async (page, { heading, group, next, last }) => {
  const first = page.getByRole('heading', { name: new RegExp(`^${heading} 1 of \\d+$`) });
  await expect(first).toBeVisible();
  const total = Number((await first.textContent()).match(/of (\d+)/)[1]);
  expect(total).toBeGreaterThan(0);
  for (let index = 1; index <= total; index += 1) {
    await expect(page.getByRole('heading', { name: `${heading} ${index} of ${total}` })).toBeVisible();
    const option = page.getByRole('radiogroup', { name: `${group} ${index}` }).getByRole('radio').first();
    await option.check();
    await expect(option).toBeChecked();
    await page.getByRole('button', { name: index < total ? next : last }).click();
  }
  return total;
};

test('a candidate applies, takes a proctored assessment and is hired', async ({ browser, request }) => {
  test.setTimeout(6 * 60_000);
  const word = uniqueWord();
  const candidate = { name: `Meera ${word}`, email: `meera.${word.toLowerCase()}@example.com` };
  const errorChecks = [];
  const open = async (label, options = {}) => {
    const context = await browser.newContext({ timezoneId: TIME_ZONE, ...options });
    const page = await context.newPage();
    errorChecks.push(watchForErrors(page, label));
    return page;
  };

  const job = await test.step('the admin posts an open role', () => postJob(request, `Data Analyst ${word}`));

  await test.step('the candidate finds the role and applies with a resume', async () => {
    const page = await open('applicant');
    await page.goto('/jobs');
    const card = page.locator('article').filter({ has: page.getByRole('heading', { name: job.title }) });
    await card.getByRole('button', { name: 'Apply to this role' }).click();
    await expect(page).toHaveURL(new RegExp(`/apply/${job.id}$`));
    await page.getByRole('checkbox', { name: /candidate privacy notice/ }).check();
    await page.getByLabel('Resume file').setInputFiles({
      name: `${candidate.name.replace(' ', '_')}_Resume.pdf`,
      mimeType: 'application/pdf',
      buffer: resumePdf([
        candidate.name,
        `${candidate.email} | +91 98765 43210`,
        `Applying for ${job.title}`,
        'Skills: SQL, Python, Tableau, dbt',
        'Experience: 4 years of professional experience',
        'B.Tech in Computer Science',
      ]),
    });
    // The form fills itself in from the resume, and keeps the role of the link.
    await expect(page.getByLabel('Full name')).toHaveValue(candidate.name);
    await expect(page.getByLabel('Email address')).toHaveValue(candidate.email);
    await expect(page.getByLabel('Phone')).toHaveValue('+919876543210');
    const role = page.getByRole('radio', { name: new RegExp(job.title) });
    await expect(role).toBeChecked();
    await expect(role).toHaveAccessibleName(/Your resume mentions/);
    await page.getByRole('button', { name: 'Submit application' }).click();
    await expect(page.getByText('Application received')).toBeVisible();
    await expect(page.getByRole('heading', { name: `Thank you, ${candidate.name}.` })).toBeVisible();
  });

  const interviewer = await open('interviewer');
  const assessmentLink = await test.step('the interviewer schedules the assessment', async () => {
    await signIn(interviewer, 'interviewer');
    await interviewer.getByRole('button', { name: `Schedule ${candidate.name}'s assessment` }).click();
    const dialog = interviewer.getByRole('dialog', { name: 'Schedule assessment' });
    // Ten minutes ahead: inside the start window, which opens 30 minutes early.
    const when = localDateAndTime(new Date(Date.now() + 10 * 60_000));
    await dialog.getByLabel('Date', { exact: true }).fill(when.date);
    await dialog.getByLabel('Time', { exact: true }).fill(when.time);
    await expect(dialog.getByText('Assessment time')).toBeVisible();
    const [response] = await Promise.all([
      interviewer.waitForResponse((answer) => answer.request().method() === 'POST'
        && /^\/api\/interviewer\/candidates\/\d+\/schedule$/.test(new URL(answer.url()).pathname)),
      dialog.getByRole('button', { name: 'Schedule assessment' }).click(),
    ]);
    expect(response.status()).toBe(201);
    await expect(interviewer.getByText('Assessment scheduled')).toBeVisible();
    const link = (await response.json()).data.assessment_link;
    expect(link).toMatch(/\/assessment#token=[\w-]+$/);
    return link;
  });

  await test.step('a proctor claims the session', async () => {
    const proctor = await open('proctor');
    await signIn(proctor, 'proctor');
    await proctor.getByRole('tab', { name: /Scheduled/ }).click();
    const row = proctor.getByRole('row').filter({ hasText: candidate.name });
    await row.getByRole('button', { name: 'Claim assessment' }).click();
    await expect(row.getByText('Assigned to you')).toBeVisible();
  });

  await test.step('the candidate passes the lobby and answers every question', async () => {
    const exam = await open('candidate', { permissions: ['camera'] });
    await exam.goto(assessmentLink);
    await exam.getByRole('button', { name: 'Check camera' }).click();
    await expect(exam.getByLabel('Your camera preview')).toBeVisible();
    await exam.getByRole('checkbox', { name: /I have read the rules/ }).check();
    await exam.getByRole('button', { name: 'Start assessment' }).click();

    await answerSection(exam, {
      heading: 'Question', group: 'Answers for question', next: 'Next question', last: 'Continue',
    });
    await answerSection(exam, {
      heading: 'Scenario', group: 'Responses for scenario', next: 'Next scenario', last: 'Submit assessment',
    });
    const confirm = exam.getByRole('dialog', { name: 'Submit assessment?' });
    await expect(confirm.getByText('Every multiple-choice and work-style item has an answer.')).toBeVisible();
    await confirm.getByRole('button', { name: 'Submit assessment' }).click();
    await expect(exam.getByRole('heading', { name: 'Assessment submitted' })).toBeVisible();
  });

  await test.step('the interviewer reviews the result and hires the candidate', async () => {
    await interviewer.reload();
    await interviewer.getByRole('button', { name: `View ${candidate.name}` }).click();
    const details = interviewer.getByRole('dialog');
    await expect(details.getByText('Overall', { exact: true }).first()).toBeVisible();
    await expect(details.getByRole('heading', { name: 'Final hiring decision' })).toBeVisible();
    await details.getByLabel('Reviewer rationale').fill('Clear SQL reasoning and steady judgement in the scenarios.');
    interviewer.once('dialog', (question) => question.accept());
    await details.getByRole('button', { name: 'Hire candidate' }).click();
    await expect(interviewer.getByText('Candidate hired successfully.')).toBeVisible();
    await expect(details).toBeHidden();
    // Opened again, the candidate shows the decision the server stored. The
    // success toast can cover the button, and a pointer resting on a toast
    // keeps it open, so the button is pressed from the keyboard.
    await interviewer.getByRole('button', { name: `View ${candidate.name}` }).press('Enter');
    await expect(details.getByRole('heading', { name: 'Recorded final decision' })).toBeVisible();
    await expect(details.getByRole('heading', { name: 'Final hiring decision' })).toHaveCount(0);
  });

  const admin = await test.step('the admin finds the invitation and the decision email recorded', async () => {
    const page = await open('admin');
    await signIn(page, 'admin');
    await page.getByRole('tab', { name: /Email/ }).click();
    const rows = page.getByRole('table', { name: 'Email delivery activity' })
      .getByRole('row').filter({ hasText: candidate.email });
    // DEMO_MODE records email instead of sending it, and logs it as sent.
    await expect(rows.filter({ hasText: 'Assessment Invitation' }).filter({ hasText: /sent/i })).toHaveCount(1);
    await expect(rows.filter({ hasText: 'Final Decision' }).filter({ hasText: /sent/i })).toHaveCount(1);
    return page;
  });

  await test.step('the admin finds each hiring step in the audit trail', async () => {
    await admin.getByRole('tab', { name: 'Audit trail' }).click();
    const trail = admin.getByRole('table', { name: 'Administrative audit trail' });
    // DEMO_MODE hides who acted and from where, except for the demo's own accounts.
    const hidden = 'Hidden in the demo';
    const latest = (action) => trail.getByRole('row').filter({ hasText: action }).first();
    await expect(trail.getByRole('row').filter({ hasText: 'create job posting' }).filter({ hasText: job.title }))
      .toContainText(hidden);
    // The trail is newest first, so this run's steps lead their kind.
    await expect(latest('schedule assessment')).toContainText(hidden);
    await expect(latest('schedule assessment')).toContainText('candidate status from applied → to under_review');
    await expect(latest('claim assessment')).toContainText(hidden);
    await expect(latest('accept assessment rules')).toContainText('Candidate');
    const decision = latest('final decision');
    await expect(decision).toContainText(hidden);
    await expect(decision).toContainText('final decision from none → to Hire');
    await expect(decision).toContainText('final rationale changed');
    await expect(trail).not.toContainText(STAFF.interviewer.email);
    await expect(trail).not.toContainText('Mozilla/5.0');

    await expect(latest('give consent')).toContainText('Candidate');

    await admin.getByRole('combobox', { name: 'Action' }).click();
    await admin.getByRole('option', { name: 'final decision' }).click();
    await admin.getByRole('button', { name: 'Apply filters' }).click();
    await expect(trail.getByRole('row').filter({ hasText: 'claim assessment' })).toHaveCount(0);
    await expect(latest('final decision')).toContainText(hidden);
  });

  await test.step('the admin gives the candidate a copy of their data, then erases it', async () => {
    await admin.getByRole('tab', { name: 'Candidates' }).click();
    await admin.getByRole('button', { name: `Copy or erase ${candidate.name}'s data` }).click();
    const dialog = admin.getByRole('dialog', { name: 'Candidate data' });
    await expect(dialog).toContainText(candidate.email);
    await expect(dialog).toContainText('1 assessment');
    await expect(dialog).toContainText('Agreed to the privacy notice version');

    const download = admin.waitForEvent('download');
    await dialog.getByRole('button', { name: 'Download a copy' }).click();
    expect((await download).suggestedFilename()).toMatch(/^hiresense-candidate-\d+-export\.zip$/);

    await dialog.getByLabel(`Type ${candidate.email} to confirm`).fill(candidate.email);
    await dialog.getByRole('button', { name: /Erase all of this person/ }).click();
    await expect(dialog).toBeHidden();
    await expect(admin.getByText('Candidate data erased')).toBeVisible();
    await expect(admin.getByRole('button', { name: `Copy or erase ${candidate.name}'s data` })).toHaveCount(0);
  });

  for (const check of errorChecks) check();
});

test('an applicant without a role in mind gets suggestions, on a phone', async ({ browser, request }) => {
  const word = uniqueWord();
  const job = await postJob(request, `Suggested Analyst ${word}`);
  const context = await browser.newContext({ viewport: { width: 360, height: 740 }, isMobile: true, hasTouch: true });
  const page = await context.newPage();
  const checkErrors = watchForErrors(page, 'phone applicant');
  await page.goto('/apply');
  await page.getByRole('checkbox', { name: /candidate privacy notice/ }).check();
  await page.getByLabel('Resume file').setInputFiles({
    name: `Asha_${word}_Resume_with_a_long_file_name_2026.pdf`,
    mimeType: 'application/pdf',
    buffer: resumePdf([`Asha ${word}`, `asha.${word.toLowerCase()}@example.com`, 'Skills: SQL, Python, Tableau']),
  });

  const role = page.getByRole('radio', { name: new RegExp(`${job.title}.*Matches your resume`) });
  await expect(role).toBeVisible();
  await expect(role).not.toBeChecked();
  const width = await page.evaluate(() => document.documentElement.scrollWidth);
  expect(width, 'the page fits the phone').toBeLessThanOrEqual(360);

  await page.getByRole('radio', { name: /Let the team choose/ }).check();
  await page.getByRole('button', { name: 'Submit application' }).click();
  await expect(page.getByRole('heading', { name: `Thank you, Asha ${word}.` })).toBeVisible();
  await expect(page.getByText(/The team will look for a role that fits you/)).toBeVisible();
  checkErrors();
});

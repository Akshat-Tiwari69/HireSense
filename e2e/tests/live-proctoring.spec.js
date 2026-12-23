import { expect, test } from '@playwright/test';
import { PRIVACY_NOTICE_VERSION } from '../../frontend/src/lib/privacy.js';
import { resumePdf } from '../support/documents.js';
import {
  SECOND_FRONTEND, openWorkspace, postJob, staffSession, uniqueWord, watchForErrors,
} from '../support/staff.js';

const bearer = (role) => ({ Authorization: `Bearer ${staffSession(role).token}` });

/** Apply, schedule and claim an assessment through the API; returns its link. */
async function scheduleAssessment(request, name) {
  const word = name.split(' ')[1].toLowerCase();
  const email = `${word}@example.com`;
  const job = await postJob(request, `Live Session Analyst ${word}`);
  const applied = await request.post('/api/resume/upload', {
    multipart: {
      file: {
        name: 'resume.pdf',
        mimeType: 'application/pdf',
        buffer: resumePdf([name, email, 'Skills: SQL, Python']),
      },
      job_id: String(job.id),
      name,
      email,
      privacy_notice_version: PRIVACY_NOTICE_VERSION,
    },
  });
  expect(applied.status(), await applied.text()).toBe(200);
  const candidate = (await applied.json()).data.candidate_id;
  const scheduled = await request.post(`/api/interviewer/candidates/${candidate}/schedule`, {
    headers: bearer('interviewer'),
    data: {
      scheduled_time: new Date(Date.now() + 10 * 60_000).toISOString(),
      time_zone: 'Asia/Kolkata',
      is_technical_role: false,
    },
  });
  expect(scheduled.status(), await scheduled.text()).toBe(201);
  const { assessment_link: link, scheduled_assessment_id: id } = (await scheduled.json()).data;
  const claimed = await request.post('/api/proctor/assign-assessment', {
    headers: bearer('proctor'),
    data: { scheduled_assessment_id: id },
  });
  expect(claimed.status(), await claimed.text()).toBe(200);
  return link;
}

// The candidate's page talks to one server and the proctor's to another, so every
// message between them crosses Redis, as with several workers (#90).
test('two servers serve one live proctoring session', async ({ browser, request }) => {
  const name = `Ravi ${uniqueWord()}`;
  const link = await scheduleAssessment(request, name);

  const candidate = await (await browser.newContext({ permissions: ['camera'] })).newPage();
  const proctor = await (await browser.newContext()).newPage();
  const checks = [watchForErrors(candidate, 'candidate'), watchForErrors(proctor, 'proctor')];

  await candidate.goto(link);
  await candidate.getByRole('button', { name: 'Check camera' }).click();
  await candidate.getByRole('checkbox', { name: /I have read the rules/ }).check();
  await candidate.getByRole('button', { name: 'Start assessment' }).click();
  await expect(candidate.getByRole('heading', { name: /^Question 1 of/ })).toBeVisible();

  await openWorkspace(proctor, 'proctor', SECOND_FRONTEND);
  const watch = proctor.locator('article').filter({ hasText: name }).getByRole('button', { name: /Monitor live/ });
  const monitor = proctor.getByRole('dialog', { name: 'Candidate monitor' });
  const video = monitor.getByLabel('Live candidate camera feed');

  // Twice: leaving and coming back must work too.
  for (let visit = 1; visit <= 2; visit += 1) {
    await watch.click();
    await expect(monitor.getByText(/^Video connected/)).toBeVisible({ timeout: 30_000 });
    await expect(video).toBeVisible();
    const position = await video.evaluate((element) => element.currentTime);
    await expect.poll(() => video.evaluate((element) => element.currentTime)).toBeGreaterThan(position);
    await expect(candidate.getByText('Staff are viewing your camera live.')).toBeVisible();

    await monitor.getByRole('button', { name: 'Close' }).click();
    await expect(monitor).toBeHidden();
    await expect(candidate.getByText('Staff are viewing your camera live.')).toBeHidden();
  }

  // The server still holds the first page's socket when the candidate opens the link
  // again, as it does after a change of network: the newest page gets the place.
  await watch.click();
  await expect(monitor.getByText(/^Video connected/)).toBeVisible({ timeout: 30_000 });
  await expect(monitor.getByText(name)).toBeVisible();
  const reopened = await candidate.context().newPage();
  checks.push(watchForErrors(reopened, 'reopened candidate'));
  await reopened.goto(link);
  await expect(reopened.getByText('Staff are viewing your camera live.')).toBeVisible({ timeout: 30_000 });
  await expect(monitor.getByText(/^Video connected/)).toBeVisible({ timeout: 30_000 });
  await expect(candidate.getByText(/window where you last opened this assessment/)).toBeVisible();

  // When the candidate goes, the proctor is told, and again when they come back.
  await candidate.close();
  await reopened.close();
  await expect(monitor.getByText('Waiting for candidate')).toBeVisible();
  const last = await (await browser.newContext({ permissions: ['camera'] })).newPage();
  checks.push(watchForErrors(last, 'returning candidate'));
  await last.goto(link);
  await expect(monitor.getByText(/^Video connected/)).toBeVisible({ timeout: 30_000 });

  // Submitting ends the monitor instead of leaving it waiting.
  await last.getByRole('banner').getByRole('button', { name: 'Submit' }).click();
  await last.getByRole('button', { name: 'Submit assessment' }).click();
  await expect(monitor.getByText('The candidate has submitted the assessment')).toBeVisible();

  for (const check of checks) check();
});

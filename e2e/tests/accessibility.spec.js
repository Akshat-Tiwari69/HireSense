import { expect, test } from '@playwright/test';
import { PRIVACY_NOTICE_VERSION } from '../../frontend/src/lib/privacy.js';
import { expectAccessible } from '../support/accessibility.js';
import { resumePdf } from '../support/documents.js';
import { openWorkspace, postJob, trackApiRequests, uniqueWord } from '../support/staff.js';

// The app turns its fade-ins off for reduced motion, so axe never measures the
// contrast of text that is still fading in.
test.use({ contextOptions: { reducedMotion: 'reduce' } });

const word = uniqueWord();
const candidate = { name: `Asha ${word}`, email: `asha.${word.toLowerCase()}@example.com` };
let job;

const resume = {
  name: 'resume.pdf',
  mimeType: 'application/pdf',
  buffer: resumePdf([candidate.name, candidate.email, 'Skills: SQL, Python', 'Experience: 4 years']),
};

// Rows to look at: a role and an application to it.
test.beforeAll(async ({ request }) => {
  job = await postJob(request, `Accessibility Analyst ${word}`);
  const response = await request.post('/api/resume/upload', {
    multipart: {
      file: resume,
      name: candidate.name,
      email: candidate.email,
      job_id: String(job.id),
      privacy_notice_version: PRIVACY_NOTICE_VERSION,
    },
  });
  expect(response.status(), await response.text()).toBe(200);
});

const SIZES = { desktop: { width: 1280, height: 800 }, mobile: { width: 390, height: 844 } };

for (const [size, viewport] of Object.entries(SIZES)) {
  test(`the public pages have no axe violations (${size})`, async ({ page }) => {
    test.setTimeout(120_000);
    await page.setViewportSize(viewport);
    const settled = trackApiRequests(page);
    const paths = ['/', '/jobs', '/apply', `/apply/${job.id}`, '/login', '/forgot-password',
      '/reset-password', '/privacy', '/terms', '/assessment', '/no-such-page'];
    for (const path of paths) {
      await page.goto(path);
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
      await settled();
      await expectAccessible(page, path);
    }
    await page.goto('/jobs');
    await page.getByRole('heading', { level: 2, name: job.title }).click();
    await expect(page.getByRole('dialog')).toBeVisible();
    await expectAccessible(page, 'job details dialog');
  });
}

test('the application form and its confirmation have no axe violations', async ({ page }) => {
  await page.goto(`/apply/${job.id}`);
  await page.getByRole('checkbox', { name: /candidate privacy notice/ }).check();
  await page.getByLabel('Resume file').setInputFiles(resume);
  await page.getByLabel('Full name').fill(`Second ${word}`);
  await page.getByLabel('Email address').fill(`second.${candidate.email}`);
  await expectAccessible(page, 'filled application');
  await page.getByRole('button', { name: 'Submit application' }).click();
  await expect(page.getByRole('heading', { name: `Thank you, Second ${word}.` })).toBeVisible();
  await expectAccessible(page, 'application received');
});

for (const role of ['admin', 'interviewer', 'proctor']) {
  test(`the ${role} workspace has no axe violations`, async ({ page }) => {
    test.setTimeout(120_000);
    const settled = trackApiRequests(page);
    await openWorkspace(page, role);
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
    await settled();
    await expectAccessible(page, role);
    const tabs = page.getByRole('main').getByRole('tablist').first().getByRole('tab');
    const count = await tabs.count();
    for (let index = 0; index < count; index += 1) {
      await tabs.nth(index).click();
      await settled();
      await expectAccessible(page, `${role}, ${await tabs.nth(index).textContent()} tab`);
    }
  });
}

/** Open a dialog from the keyboard, scan it, and check that Escape returns focus to its button. */
const checkDialog = async (page, button, label, explore) => {
  await button.focus();
  await page.keyboard.press('Enter');
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog.locator(':focus'), `${label} takes the focus`).toHaveCount(1);
  await expectAccessible(page, label);
  if (explore) await explore(dialog);
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await expect(button, `${label} gives the focus back`).toBeFocused();
};

test('staff dialogs keep keyboard focus and have no axe violations', async ({ browser }) => {
  test.setTimeout(120_000);
  let settled;
  const open = async (role) => {
    const context = await browser.newContext({ reducedMotion: 'reduce' });
    const page = await context.newPage();
    // A list that reloads replaces the button a dialog was opened from.
    settled = trackApiRequests(page);
    await openWorkspace(page, role);
    await settled();
    return page;
  };
  const interviewer = await open('interviewer');
  await checkDialog(interviewer, interviewer.getByRole('button', { name: `View ${candidate.name}` }), 'candidate details');
  await checkDialog(interviewer, interviewer.getByRole('button', { name: `Schedule ${candidate.name}'s assessment` }), 'schedule assessment');

  const admin = await open('admin');
  await checkDialog(admin, admin.getByRole('button', { name: 'Change password' }), 'change password');
  await admin.getByRole('tab', { name: 'Candidates' }).click();
  await settled();
  for (const name of [`Edit ${candidate.name}`, `Copy or erase ${candidate.name}'s data`]) {
    await checkDialog(admin, admin.getByRole('button', { name }), name);
  }
  await admin.getByRole('tab', { name: 'Roles' }).click();
  await settled();
  await checkDialog(admin, admin.getByRole('button', { name: `Edit ${job.title}` }), 'edit role', async (dialog) => {
    await dialog.locator('summary').click();
    await expect(dialog.getByLabel('Time limit (minutes)')).toHaveValue('60');
    await expectAccessible(admin, 'edit role, assessment settings');
  });
  await admin.getByRole('tab', { name: 'Staff' }).click();
  await settled();
  await checkDialog(admin, admin.getByRole('button', { name: 'Add staff member' }), 'add staff');
});

// The assessment API is stubbed, because the end-to-end backend has no code
// runner and so cannot schedule an assessment with a coding section.
const ASSESSMENT = {
  assessment_id: 7,
  candidate_name: candidate.name,
  is_technical_role: true,
  proctoring_enabled: false,
  remaining_seconds: 302,
  mcq_questions: [1, 2].map((id) => ({
    id, category: 'SQL', question: `Which clause filters grouped rows (${id})?`,
    options: ['WHERE', 'HAVING', 'ORDER BY', 'LIMIT'],
  })),
  psychometric_scenarios: [{
    id: 1, scenario: 'A teammate misses a deadline you depend on.', options: ['Ask what is blocking them', 'Wait'],
  }],
  coding_problem: {
    id: 3, title: 'Sum two numbers', difficulty: 'easy', description: 'Return a + b.',
    constraints: ['Inputs are integers'],
    starter_code: { python: 'def solve(a, b):\n    pass\n' },
    test_cases: [{ input: '1, 2', expected: '3', is_hidden: false }],
  },
};

test('a keyboard alone completes an assessment, without axe violations', async ({ page }) => {
  test.setTimeout(120_000);
  const sent = [];
  const ok = (data) => ({ json: { status: 'success', data } });
  await page.route('**/api/interviewee/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (route.request().method() === 'POST') sent.push({ path, body: route.request().postDataJSON() });
    if (path.endsWith('/verify')) {
      return route.fulfill(ok({
        candidate_name: candidate.name, job_title: job.title, already_started: false,
        proctoring_enabled: false, duration_minutes: 60, rules_version: 'test',
        scheduled_time: new Date().toISOString(),
        start_window: { opens_in_seconds: 0, closes_in_seconds: 1800 },
        sections: [{ key: 'knowledge', count: 2 }, { key: 'coding', count: 1 }, { key: 'workstyle', count: 1 }],
      }));
    }
    if (path.endsWith('/start')) return route.fulfill(ok(ASSESSMENT));
    if (path.endsWith('/remaining-time')) return route.fulfill(ok({ remaining_seconds: 250 }));
    return route.fulfill(ok({}));
  });

  // Tab, as a keyboard user would, until the wanted control has the focus.
  const tabTo = async (locator, limit = 40) => {
    for (let presses = 0; presses < limit; presses += 1) {
      if (await locator.evaluate((element) => element === document.activeElement)) return;
      await page.keyboard.press('Tab');
    }
    throw new Error(`Tab never reached ${locator}`);
  };
  const press = async (name) => {
    await tabTo(page.getByRole('button', { name, exact: true }).last());
    await page.keyboard.press('Enter');
  };

  await page.goto('/assessment#token=keyboard-only-test-token');
  const rules = page.getByRole('checkbox', { name: /I have read the rules/ });
  await expect(rules).toBeVisible();
  await expectAccessible(page, 'lobby');
  await tabTo(rules);
  await page.keyboard.press('Space');
  await press('Start assessment');

  // Each step puts the focus on its heading, so the next Tab reaches the answers.
  await expect(page.getByRole('heading', { name: 'Question 1 of 2' })).toBeFocused();
  await expect(page.getByRole('radiogroup')).toHaveAccessibleDescription(/filters grouped rows \(1\)/);
  await expectAccessible(page, 'knowledge section');
  await tabTo(page.getByRole('radio').first());
  await page.keyboard.press('Space');
  await expect(page.getByRole('radio').first()).toBeChecked();
  await press('Next question');
  await expect(page.getByRole('heading', { name: 'Question 2 of 2' })).toBeFocused();
  await tabTo(page.getByRole('radio').first());
  // Held briefly, as a person does: Radix selects on the way, while the key is down.
  await page.keyboard.press('ArrowDown', { delay: 60 });
  await expect(page.getByRole('radio').nth(1)).toBeChecked();
  await press('Continue');

  await expect(page.getByRole('heading', { name: 'Sum two numbers' })).toBeFocused();
  const editor = page.getByRole('textbox', { name: 'Code solution' });
  await expect(editor).toBeVisible();
  await expectAccessible(page, 'coding section');
  await tabTo(editor);
  await page.keyboard.press('ControlOrMeta+a');
  await page.keyboard.type('print(3)');
  // Tab indents inside the editor; Escape first lets it leave.
  await page.keyboard.press('Escape');
  await page.keyboard.press('Tab');
  await expect(editor).not.toBeFocused();
  await press('Save solution');
  await expect(page.getByText('Solution saved').first()).toBeVisible();
  await press('Continue');

  await expect(page.getByRole('heading', { name: 'Scenario 1 of 1' })).toBeFocused();
  // Past the last control and the "Solution saved" toast, Tab starts over at the top.
  await expect(page.getByText('Solution saved').first()).toBeVisible();
  await tabTo(page.getByRole('button', { name: 'Submit assessment' }).last());
  await tabTo(page.getByRole('radio').first(), 12);
  await page.keyboard.press('Space');
  await expectAccessible(page, 'work style section');
  await expect(page.getByRole('status').filter({ hasText: 'Less than 5 minutes remaining.' })).toBeAttached();
  await press('Submit assessment');
  const confirm = page.getByRole('dialog', { name: 'Submit assessment?' });
  await expect(confirm).toBeVisible();
  await expectAccessible(page, 'submit dialog');
  await press('Submit assessment');
  await expect(page.getByRole('heading', { name: 'Assessment submitted' })).toBeFocused();
  await expectAccessible(page, 'submitted');

  const answers = sent.filter(({ path }) => path.endsWith('/submit-answer')).map(({ body }) => [body.type, body.answer ?? body.selectedOption ?? body.code]);
  expect(answers).toEqual([['mcq', 'A'], ['mcq', 'B'], ['coding', 'print(3)'], ['psychometric', 0]]);
  expect(sent.at(-1).path).toMatch(/\/complete$/);
});

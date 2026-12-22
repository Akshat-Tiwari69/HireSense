import { expect, test } from '@playwright/test';

// The assessment API is stubbed, because the end-to-end backend has no code
// runner and so cannot schedule an assessment with a coding section. What the
// server keeps and returns is covered by test_code_drafts_db.py.
test('unsaved code is there when the candidate goes on from another device', async ({ browser }) => {
  let draft = null;
  const openDevice = async () => {
    const context = await browser.newContext();
    const page = await context.newPage();
    await page.clock.install();
    await page.route('**/api/interviewee/**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      const reply = (data) => route.fulfill({ json: { status: 'success', data } });
      if (path.endsWith('/verify')) return reply({ candidate_name: 'Mira', already_started: true });
      if (path.endsWith('/remaining-time')) return reply({ remaining_seconds: 1500 });
      if (path.endsWith('/code-draft')) {
        draft = route.request().postDataJSON();
        return reply({});
      }
      if (!path.endsWith('/start')) return reply({});
      return reply({
        assessment_id: 7, is_resume: true, candidate_name: 'Mira', is_technical_role: true,
        proctoring_enabled: false, remaining_seconds: 1500, mcq_questions: [], psychometric_scenarios: [],
        coding_problem: {
          id: 3, title: 'Sum two numbers', difficulty: 'easy', description: 'Return a + b.', constraints: [],
          starter_code: { python: 'def solve(a, b):\n    pass\n' },
          test_cases: [{ input: '1, 2', expected: '3', is_hidden: false }],
        },
        code_drafts: draft ? [{ ...draft, age_seconds: 5 }] : [],
      });
    });
    await page.goto('/assessment#token=two-devices-test-token');
    const editor = page.getByRole('textbox', { name: 'Code solution' });
    await expect(editor).toBeVisible();
    return { context, page, editor };
  };

  const first = await openDevice();
  await first.editor.fill('print("from the first device")');
  await first.page.clock.fastForward(50_000);
  await expect.poll(() => draft?.code).toBe('print("from the first device")');
  await first.context.close();

  const second = await openDevice();
  await expect(second.editor).toContainText('from the first device');
  await expect(second.page.getByText(/Restored your unsaved code/)).toBeVisible();
  await second.context.close();
});

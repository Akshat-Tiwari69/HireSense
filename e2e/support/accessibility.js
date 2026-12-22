import AxeBuilder from '@axe-core/playwright';
import { expect } from '@playwright/test';

/** Assert that axe finds no WCAG 2.1 A or AA violation on the page as it is now. */
export async function expectAccessible(page, label) {
  const { violations } = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    // Sonner's toasts come and go on their own timing and have their own tests.
    .exclude('[data-sonner-toaster]')
    .analyze();
  const summary = violations.flatMap(({ id, impact, nodes }) => nodes.map((node) => (
    `${id} (${impact}): ${node.target.join(' ')}\n    ${node.failureSummary.split('\n').slice(1).join(' ').trim()}`
  )));
  expect.soft(summary, `${label}: accessibility violations`).toEqual([]);
}

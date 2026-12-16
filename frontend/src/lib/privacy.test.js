import { describe, expect, it } from 'vitest';

import { describeRetention } from './privacy';

describe('describeRetention', () => {
  it('says how long data is kept, in years when the period is whole years', () => {
    expect(describeRetention(90, 'Screenshots', 'the decision')).toBe('Screenshots are deleted 90 days after the decision.');
    expect(describeRetention(365, 'Resume files', 'the application last changes'))
      .toBe('Resume files are deleted 1 year after the application last changes.');
    expect(describeRetention(730, 'Resume files', 'it')).toBe('Resume files are deleted 2 years after it.');
    expect(describeRetention(1, 'Screenshots', 'it')).toBe('Screenshots are deleted 1 day after it.');
  });

  it('says when nothing is deleted automatically, and ignores nonsense', () => {
    expect(describeRetention(0, 'Screenshots', 'it')).toBe('Screenshots are kept until the organization erases them.');
    expect(describeRetention(undefined, 'Screenshots', 'it')).toBeNull();
    expect(describeRetention(-5, 'Screenshots', 'it')).toBeNull();
    expect(describeRetention(1.5, 'Screenshots', 'it')).toBeNull();
  });
});

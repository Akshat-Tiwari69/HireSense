import { describe, expect, it } from 'vitest';

import { formatFileSize } from './utils';

describe('formatFileSize', () => {
  it('never shows a small file as empty', () => {
    expect(formatFileSize(812)).toBe('812 bytes');
    expect(formatFileSize(1500)).toBe('1 KB');
    expect(formatFileSize(212_000)).toBe('207 KB');
    expect(formatFileSize(3.5 * 1024 * 1024)).toBe('3.5 MB');
  });
});

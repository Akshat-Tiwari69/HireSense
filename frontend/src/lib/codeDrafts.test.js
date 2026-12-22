import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  MAX_CODE_LENGTH,
  clearCodeDraft,
  loadCodeDraft,
  mergeCodeDrafts,
  saveCodeDraft,
  solutionFingerprint,
} from './codeDrafts';

const NOW = Date.parse('2026-12-14T10:00:00Z');
const saved = { language: 'python', code: 'def solve():\n    return 1\n' };

afterEach(() => {
  vi.restoreAllMocks();
});

describe('code drafts', () => {
  it('restores the latest draft of the same assessment', () => {
    saveCodeDraft(7, { language: 'javascript', codes: { python: 'a = 1', javascript: 'let a = 1;' }, savedSolution: saved }, NOW);

    expect(loadCodeDraft(7, saved, NOW + 60_000)).toEqual({
      language: 'javascript',
      codes: { python: 'a = 1', javascript: 'let a = 1;' },
      savedAt: NOW,
    });
  });

  it('works before anything was saved', () => {
    saveCodeDraft(7, { language: 'python', codes: { python: 'x = 2' }, savedSolution: null }, NOW);
    expect(loadCodeDraft(7, null, NOW)).toEqual({ language: 'python', codes: { python: 'x = 2' }, savedAt: NOW });
  });

  it('goes on with the newer of this device and the server', () => {
    const device = { language: 'python', codes: { python: 'device' }, savedAt: NOW - 60_000 };
    const server = (seconds) => [
      { language: 'python', code: 'server', age_seconds: seconds },
      { language: 'javascript', code: 'other', age_seconds: seconds + 300 },
    ];

    expect(mergeCodeDrafts(device, server(30), NOW)).toEqual({
      language: 'python', codes: { python: 'server', javascript: 'other' },
    });
    // Older, or only as much newer as sending the same code takes.
    for (const seconds of [90, 58]) {
      expect(mergeCodeDrafts(device, server(seconds), NOW).codes).toEqual({ python: 'device', javascript: 'other' });
    }
    expect(mergeCodeDrafts(null, server(30), NOW).codes.python).toBe('server');
    expect(mergeCodeDrafts(device, [], NOW)).toBe(device);
    expect(mergeCodeDrafts(null, undefined, NOW)).toBeNull();
  });

  it('drops a draft once a different solution was saved, for example on another device', () => {
    saveCodeDraft(7, { language: 'python', codes: { python: 'old draft' }, savedSolution: saved }, NOW);

    const newerSave = { language: 'python', code: 'saved elsewhere' };
    expect(loadCodeDraft(7, newerSave, NOW)).toBeNull();
    expect(window.localStorage.length).toBe(0);
  });

  it('drops drafts older than a day', () => {
    saveCodeDraft(7, { language: 'python', codes: { python: 'x' }, savedSolution: null }, NOW);
    expect(loadCodeDraft(7, null, NOW + 25 * 60 * 60 * 1000)).toBeNull();
  });

  it('keeps one assessment at a time and clears after submission', () => {
    saveCodeDraft(7, { language: 'python', codes: { python: 'first' }, savedSolution: null }, NOW);
    saveCodeDraft(8, { language: 'python', codes: { python: 'second' }, savedSolution: null }, NOW);

    expect(loadCodeDraft(7, null, NOW)).toBeNull();
    expect(loadCodeDraft(8, null, NOW)?.codes.python).toBe('second');
    clearCodeDraft(8);
    expect(loadCodeDraft(8, null, NOW)).toBeNull();
  });

  it('ignores damaged or oversized drafts', () => {
    window.localStorage.setItem('hiresense:code-draft:7', '{not json');
    expect(loadCodeDraft(7, null, NOW)).toBeNull();

    window.localStorage.setItem('hiresense:code-draft:7', JSON.stringify({
      language: 'python', codes: { python: 'x'.repeat(MAX_CODE_LENGTH + 1) }, base: null, savedAt: NOW,
    }));
    expect(loadCodeDraft(7, null, NOW)).toBeNull();
  });

  it('never throws when storage is full or unavailable', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('Quota exceeded', 'QuotaExceededError');
    });
    expect(() => saveCodeDraft(7, { language: 'python', codes: { python: 'x' }, savedSolution: null })).not.toThrow();
    expect(loadCodeDraft(7, null)).toBeNull();
  });

  it('fingerprints the language and the code', () => {
    expect(solutionFingerprint(null)).toBeNull();
    expect(solutionFingerprint(saved)).toBe(solutionFingerprint({ ...saved }));
    expect(solutionFingerprint(saved)).not.toBe(solutionFingerprint({ ...saved, language: 'javascript' }));
    expect(solutionFingerprint(saved)).not.toBe(solutionFingerprint({ ...saved, code: `${saved.code} ` }));
  });
});

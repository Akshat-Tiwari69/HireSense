import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import path from 'node:path';

import { describe, expect, it } from 'vitest';

import {
  classifyFaceCount,
  copiedTextOf,
  countFaces,
  createClipboardTracker,
  createFaceMonitor,
  createKeyedThrottle,
  describeClipboardEvent,
  pastedTextOf,
} from './proctoring';

const thresholds = { no_face: 5000, multiple_faces: 3000 };

const feed = (monitor, samples) => samples
  .map(([count, at]) => monitor.observe(count, at))
  .filter(Boolean);

describe('classifyFaceCount', () => {
  it('classifies face counts', () => {
    expect(classifyFaceCount(0)).toBe('no_face');
    expect(classifyFaceCount(Number.NaN)).toBe('no_face');
    expect(classifyFaceCount(1)).toBe('ok');
    expect(classifyFaceCount(2)).toBe('multiple_faces');
  });
});

describe('createFaceMonitor', () => {
  it('ignores a short absence', () => {
    const monitor = createFaceMonitor({ thresholds, cooldownMs: 30000 });
    expect(feed(monitor, [[1, 0], [0, 1000], [0, 4000], [1, 5000]])).toEqual([]);
  });

  it('reports a sustained absence once per episode', () => {
    const monitor = createFaceMonitor({ thresholds, cooldownMs: 30000 });
    const events = feed(monitor, [[0, 0], [0, 4999], [0, 5000], [0, 6000], [0, 60000]]);
    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({ type: 'no_face', severity: 'high', faceCount: 0 });
  });

  it('reports multiple faces after its shorter threshold', () => {
    const monitor = createFaceMonitor({ thresholds, cooldownMs: 30000 });
    const events = feed(monitor, [[1, 0], [2, 1000], [3, 4000]]);
    expect(events).toEqual([expect.objectContaining({ type: 'multiple_faces', faceCount: 3 })]);
  });

  it('is not fooled by single-frame detector flicker', () => {
    const monitor = createFaceMonitor({ thresholds, cooldownMs: 30000 });
    // A missing face with an occasional false positive is still one absence.
    const absent = feed(monitor, [[0, 0], [0, 1000], [1, 2000], [0, 3000], [1, 4000], [0, 5000]]);
    expect(absent.map((event) => event.type)).toEqual(['no_face']);
    // A present face with an occasional miss never starts an absence.
    const present = createFaceMonitor({ thresholds, cooldownMs: 30000 });
    expect(feed(present, [[1, 0], [0, 1000], [1, 2000], [0, 3000], [1, 4000], [0, 9000], [1, 10000]])).toEqual([]);
  });

  it('suppresses a repeat of the same type inside the cooldown', () => {
    const monitor = createFaceMonitor({ thresholds, cooldownMs: 30000 });
    const events = feed(monitor, [
      [0, 0], [0, 5000], // reported at 5s
      [1, 6000], [1, 7000],
      [0, 8000], [0, 9000], [0, 14000], // second episode inside cooldown
      [1, 15000], [1, 16000],
      [0, 40000], [0, 41000], [0, 46000], // after cooldown
    ]);
    expect(events.map((event) => event.type)).toEqual(['no_face', 'no_face']);
  });

  it('starts a fresh episode after reset', () => {
    const monitor = createFaceMonitor({ thresholds, cooldownMs: 0 });
    monitor.observe(0, 0);
    monitor.observe(0, 1000);
    expect(monitor.getCondition()).toBe('no_face');
    monitor.reset();
    expect(monitor.getCondition()).toBe('ok');
    expect(monitor.observe(0, 6000)).toBeNull();
    expect(monitor.observe(0, 7000)).toBeNull();
    expect(monitor.observe(0, 12000)).toMatchObject({ type: 'no_face' });
  });
});

describe('createKeyedThrottle', () => {
  it('allows each key once per interval', () => {
    const allow = createKeyedThrottle(10000);
    expect(allow('paste', 0)).toBe(true);
    expect(allow('paste', 5000)).toBe(false);
    expect(allow('copy', 5000)).toBe(true);
    expect(allow('paste', 10000)).toBe(true);
  });
});

describe('describeClipboardEvent', () => {
  it('records the action, place and length but never the content', () => {
    expect(describeClipboardEvent('copy', 12, 'code editor')).toEqual({
      type: 'copy_paste',
      severity: 'low',
      description: 'Copied text from the code editor (12 characters).',
    });
    expect(describeClipboardEvent('cut', 1, 'code editor')).toMatchObject({
      severity: 'low',
      description: 'Cut text from the code editor (1 character).',
    });
    expect(describeClipboardEvent('copy', 0, 'assessment page')).toMatchObject({
      description: 'Copied text from the assessment page.',
    });
  });

  it('marks a paste from elsewhere higher than one copied on the page', () => {
    expect(describeClipboardEvent('paste', 42, 'code editor')).toEqual({
      type: 'copy_paste',
      severity: 'medium',
      description: 'Pasted text into the code editor (42 characters) that was not copied on the assessment page.',
    });
    expect(describeClipboardEvent('paste', 42, 'code editor', { fromPage: true })).toEqual({
      type: 'copy_paste',
      severity: 'low',
      description: 'Pasted text into the code editor (42 characters) that was copied on the assessment page.',
    });
  });
});

describe('createClipboardTracker', () => {
  it('knows a paste of the text last copied on the page, whatever its spacing', () => {
    const clipboard = createClipboardTracker();
    expect(clipboard.cameFromPage('return a + b')).toBe(false);
    clipboard.remember('  return a\r\n  + b ');
    expect(clipboard.cameFromPage('return a + b')).toBe(true);
    expect(clipboard.cameFromPage('return a - b')).toBe(false);
    expect(clipboard.cameFromPage('')).toBe(false);
  });

  it('keeps the last copy when an empty one comes along', () => {
    const clipboard = createClipboardTracker();
    clipboard.remember('first');
    clipboard.remember('second');
    clipboard.remember('   ');
    expect(clipboard.cameFromPage('first')).toBe(false);
    expect(clipboard.cameFromPage('second')).toBe(true);
  });
});

describe('clipboard text', () => {
  const transfer = (text) => ({ getData: (type) => (type === 'text/plain' ? text : '') });

  it('prefers what the code editor put on the clipboard', () => {
    expect(copiedTextOf({ clipboardData: transfer('from editor') }, 'page selection')).toBe('from editor');
  });

  it('reads the selection of a text field, then the page selection', () => {
    const field = { value: 'abcdef', selectionStart: 1, selectionEnd: 4 };
    expect(copiedTextOf({ clipboardData: transfer(''), target: field }, 'page')).toBe('bcd');
    expect(copiedTextOf({ target: { value: 'abc', selectionStart: null } }, 'page')).toBe('page');
    expect(copiedTextOf({ target: null })).toBe('');
    expect(copiedTextOf(undefined, undefined)).toBe('');
  });

  it('reads pasted text, or nothing', () => {
    expect(pastedTextOf({ clipboardData: transfer('pasted') })).toBe('pasted');
    expect(pastedTextOf({})).toBe('');
  });
});

describe('the face model', () => {
  it("is Google's published BlazeFace short-range model", () => {
    // storage.googleapis.com/mediapipe-models/face_detector/blaze_face_short_range/float16/1/
    const model = readFileSync(path.resolve(__dirname, '../../public/models/blaze_face_short_range.tflite'));
    expect(createHash('sha256').update(model).digest('hex'))
      .toBe('b4578f35940bf5a1a655214a1cce5cab13eba73c1297cd78e1a04c2380b0152f');
  });
});

describe('countFaces', () => {
  const face = (score, originX, width = 100) => ({
    categories: [{ score }], boundingBox: { originX, originY: 50, width, height: width },
  });

  it('counts one weak detection as the candidate being there', () => {
    expect(countFaces([])).toBe(0);
    expect(countFaces([face(0.42, 100)])).toBe(1);
  });

  it('counts another face only when it is clear and separate', () => {
    expect(countFaces([face(0.9, 100), face(0.85, 400)])).toBe(2);
    expect(countFaces([face(0.9, 100), face(0.55, 400)])).toBe(1);
    expect(countFaces([face(0.9, 100), face(0.8, 120)])).toBe(1);
    expect(countFaces([face(0.8, 130, 40), face(0.9, 100)])).toBe(1);
  });
});

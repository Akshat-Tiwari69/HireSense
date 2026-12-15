import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  configureErrorReporting,
  installErrorReporting,
  reportError,
  scrubText,
} from './errorReporting';

const TOKEN = 'Zq3secretAssessmentToken0123456789abcdefXYZ';

function readBlob(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsText(blob);
  });
}

async function sentReports(beacon) {
  return Promise.all(beacon.mock.calls.map(async ([url, blob]) => ({
    url,
    type: blob.type,
    body: JSON.parse(await readBlob(blob)),
  })));
}

describe('browser error reports', () => {
  let beacon;

  beforeEach(() => {
    beacon = vi.fn(() => true);
    Object.defineProperty(window.navigator, 'sendBeacon', { value: beacon, configurable: true });
    configureErrorReporting({ enabled: true });
    window.history.replaceState(null, '', `/assessment?email=priya@example.com#token=${TOKEN}`);
  });

  afterEach(() => {
    configureErrorReporting({ enabled: false });
    delete window.navigator.sendBeacon;
    window.history.replaceState(null, '', '/');
    vi.unstubAllGlobals();
  });

  it('sends the error, its stack and only the page path', async () => {
    const error = new TypeError(`Cannot read name of undefined for priya@example.com (${TOKEN})`);
    error.stack = `TypeError: x\n    at CandidateRow (https://hiresense.example/assets/index-a1.js?token=${TOKEN}:12:34)`;

    expect(reportError(error, { kind: 'render', componentStack: '\n    at CandidateRow' })).toBe(true);

    const [report] = await sentReports(beacon);
    expect(report.url).toBe('/api/client-errors');
    expect(report.type).toBe('application/json');
    expect(report.body).toEqual({
      kind: 'render',
      name: 'TypeError',
      message: 'Cannot read name of undefined for [email] ([token])',
      stack: 'TypeError: x\n    at CandidateRow (https://hiresense.example/assets/index-a1.js',
      component_stack: '\n    at CandidateRow',
      path: '/assessment',
    });
    expect(JSON.stringify(report)).not.toContain(TOKEN);
    expect(JSON.stringify(report)).not.toContain('priya@example.com');
  });

  it('reports the same error once and at most five per page', () => {
    const repeated = new Error('same');
    expect(reportError(repeated)).toBe(true);
    expect(reportError(repeated)).toBe(false);
    for (let number = 0; number < 6; number += 1) {
      reportError(new Error(`different ${number}`));
    }
    expect(beacon).toHaveBeenCalledTimes(5);
  });

  it('skips noise: API failures, aborts, other origins and extensions', () => {
    const apiError = Object.assign(new Error('Request failed with status code 500'), { isAxiosError: true });
    const aborted = Object.assign(new Error('The user aborted a request.'), { name: 'AbortError' });
    const extension = new Error('boom');
    extension.stack = 'Error: boom\n    at chrome-extension://abcdef/content.js:1:1';

    for (const error of [apiError, aborted, extension, 'Script error.', new Error('ResizeObserver loop completed with undelivered notifications.')]) {
      expect(reportError(error)).toBe(false);
    }
    expect(beacon).not.toHaveBeenCalled();
  });

  it('stays silent until switched on, as in development builds', () => {
    configureErrorReporting({ enabled: false });
    expect(reportError(new Error('dev only'))).toBe(false);
    expect(beacon).not.toHaveBeenCalled();
  });

  it('falls back to fetch where beacons are unavailable', async () => {
    delete window.navigator.sendBeacon;
    const fetchMock = vi.fn(() => Promise.resolve({ ok: true }));
    vi.stubGlobal('fetch', fetchMock);

    reportError(new Error('no beacon'));

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, options] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/client-errors');
    expect(options).toMatchObject({ method: 'POST', keepalive: true, credentials: 'omit' });
    expect(JSON.parse(options.body).message).toBe('no beacon');
  });

  it('catches uncaught errors and unhandled rejections', async () => {
    const page = new EventTarget();
    const uncaughtEvent = (error) => Object.assign(new Event('error'), { error, message: error.message });
    const uninstall = installErrorReporting(page);
    page.dispatchEvent(uncaughtEvent(new Error('uncaught')));
    page.dispatchEvent(Object.assign(new Event('unhandledrejection'), { reason: new Error('rejected') }));
    uninstall();
    page.dispatchEvent(uncaughtEvent(new Error('after uninstall')));

    const reports = await sentReports(beacon);
    expect(reports.map((report) => [report.body.kind, report.body.message])).toEqual([
      ['error', 'uncaught'],
      ['unhandledrejection', 'rejected'],
    ]);
  });
});

describe('scrubText', () => {
  it('removes emails, JWTs, tokens and URL queries', () => {
    expect(scrubText('mail a@b.co with eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig')).toBe('mail [email] with [jwt]');
    expect(scrubText(`see https://x.example/a?b=c#d and ${TOKEN}`)).toBe('see https://x.example/a and [token]');
    expect(scrubText('Cannot read properties of undefined')).toBe('Cannot read properties of undefined');
    expect(scrubText(undefined)).toBe('');
  });
});

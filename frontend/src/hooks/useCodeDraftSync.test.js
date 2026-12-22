import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api } from '../services/api';
import useCodeDraftSync, { DRAFT_SEND_MS } from './useCodeDraftSync';

vi.mock('../services/api', () => ({ API_BASE_URL: '', api: { put: vi.fn() } }));

const problem = { id: 7, starter_code: { python: 'start', javascript: 'begin' } };
const NONE = {};
const props = (overrides) => ({
  active: true, assessmentId: 99, problem, codes: { python: 'start' }, savedSolution: null, serverCodes: NONE, ...overrides,
});
const render = (overrides) => renderHook((current) => useCodeDraftSync(current), { initialProps: props(overrides) });
const wait = (ms = DRAFT_SEND_MS) => act(() => vi.advanceTimersByTimeAsync(ms));
const sentCodes = () => api.put.mock.calls.map(([, { language, code }]) => `${language}: ${code}`);

describe('useCodeDraftSync', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    api.put.mockReset();
    api.put.mockResolvedValue({ data: {} });
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve()));
    window.sessionStorage.setItem('assessmentToken', 'candidate-token');
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    window.sessionStorage.clear();
  });

  it('sends code the server does not have, once', async () => {
    const { rerender } = render();
    await wait();
    expect(api.put).not.toHaveBeenCalled();

    rerender(props({ codes: { python: 'typed', javascript: 'begin' } }));
    await wait();
    await wait();
    expect(api.put.mock.calls).toEqual([[
      '/api/interviewee/assessment/99/code-draft',
      { language: 'python', code: 'typed', problem_id: 7 },
      { timeout: 10_000 },
    ]]);

    rerender(props({ codes: { python: 'start' } }));
    await wait();
    expect(sentCodes()).toEqual(['python: typed', 'python: start']);
  });

  it('knows the drafts and the saved solution it began with', async () => {
    const codes = { python: 'saved', javascript: 'draft' };
    const savedSolution = { language: 'python', code: 'saved' };
    const { rerender } = render({ codes, savedSolution, serverCodes: { javascript: 'draft' } });
    await wait();
    expect(api.put).not.toHaveBeenCalled();

    // Saving again makes the server's earlier drafts out of date, so they are sent anew.
    rerender(props({ codes, savedSolution: { ...savedSolution } }));
    await wait();
    expect(sentCodes()).toEqual(['javascript: draft']);
  });

  it('tries again after a failure and stops when the assessment ends', async () => {
    api.put.mockRejectedValueOnce(new Error('offline'));
    const { rerender } = render({ codes: { python: 'typed' } });
    await wait();
    await wait();
    expect(sentCodes()).toEqual(['python: typed', 'python: typed']);

    rerender(props({ active: false, codes: { python: 'more' } }));
    await wait();
    window.dispatchEvent(new Event('pagehide'));
    expect(api.put).toHaveBeenCalledTimes(2);
    expect(fetch).not.toHaveBeenCalled();
  });

  it('sends what is left when the page goes away', () => {
    render({ codes: { python: 'last words' } });

    window.dispatchEvent(new Event('pagehide'));

    expect(fetch).toHaveBeenCalledTimes(1);
    const [url, options] = fetch.mock.calls[0];
    expect(url).toBe('/api/interviewee/assessment/99/code-draft');
    expect(options).toMatchObject({
      method: 'PUT', keepalive: true, headers: { 'X-Assessment-Token': 'candidate-token' },
    });
    expect(JSON.parse(options.body)).toEqual({ language: 'python', code: 'last words', problem_id: 7 });
  });

  it('lets a save wait for a draft on its way', async () => {
    let arrive;
    api.put.mockReturnValue(new Promise((resolve) => { arrive = resolve; }));
    const { result } = render({ codes: { python: 'typed' } });
    await wait();
    const settled = vi.fn();
    const waiting = result.current().then(settled);

    await wait(10);
    expect(settled).not.toHaveBeenCalled();
    arrive({});
    await act(() => waiting);
    expect(settled).toHaveBeenCalled();
  });
});

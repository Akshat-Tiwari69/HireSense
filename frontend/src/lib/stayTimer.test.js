import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { STAY_INTERVAL_MS, startStayTimer } from './stayTimer';

let hidden;
let stop;

beforeEach(() => {
  hidden = false;
  vi.useFakeTimers();
  vi.stubGlobal('fetch', vi.fn(() => Promise.reject(new Error('offline'))));
  vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden);
  window.history.replaceState(null, '', '/assessment?token=secret#secret');
  stop = startStayTimer();
});

afterEach(() => {
  stop();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.history.replaceState(null, '', '/');
});

describe('startStayTimer', () => {
  it('asks for the page headers while the tab is in front, without the query or hash', () => {
    vi.advanceTimersByTime(STAY_INTERVAL_MS * 2);
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch).toHaveBeenCalledWith('/assessment', expect.objectContaining({ method: 'HEAD', credentials: 'omit' }));
  });

  it('asks once when the tab is left and then stays quiet', () => {
    hidden = true;
    document.dispatchEvent(new Event('visibilitychange'));
    vi.advanceTimersByTime(STAY_INTERVAL_MS * 3);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it('stops when told to', () => {
    stop();
    vi.advanceTimersByTime(STAY_INTERVAL_MS);
    document.dispatchEvent(new Event('visibilitychange'));
    expect(fetch).not.toHaveBeenCalled();
  });
});

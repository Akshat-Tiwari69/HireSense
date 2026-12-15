import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api } from '../services/api';
import {
  pollDelay,
  runTask,
  TaskError,
  taskLabel,
  taskResult,
  waitForTask,
} from './tasks';

const snapshot = (state, extra = {}) => ({ data: { data: { id: 7, state, ...extra } } });

const httpError = (status, message) => Object.assign(new Error(`HTTP ${status}`), {
  response: { status, data: { message } },
});

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

// Let the pending promise chain and timers run until the wait settles.
const settle = async (promise) => {
  const outcome = promise.then((value) => ({ value }), (error) => ({ error }));
  await vi.runAllTimersAsync();
  return outcome;
};

describe('background task polling', () => {
  it('checks quickly at first, then every few seconds', () => {
    expect([0, 1, 2, 3, 4].map((attempt) => pollDelay(attempt))).toEqual([500, 1000, 2000, 3000, 3000]);
    expect(pollDelay(6, 10000)).toBe(10000);
  });

  it('reports each snapshot and resolves with the finished task', async () => {
    const get = vi.spyOn(api, 'get')
      .mockResolvedValueOnce(snapshot('queued'))
      .mockResolvedValueOnce(snapshot('running'))
      .mockResolvedValueOnce(snapshot('succeeded', { result: { enhanced_title: 'Staff Engineer' } }));
    const states = [];

    const { value } = await settle(waitForTask(7, { onUpdate: (task) => states.push(task.state) }));

    expect(value.result.enhanced_title).toBe('Staff Engineer');
    expect(states).toEqual(['queued', 'running', 'succeeded']);
    expect(get).toHaveBeenCalledWith('/api/tasks/7', expect.objectContaining({ signal: undefined }));
  });

  it('waits for a custom condition, such as every file of an upload', async () => {
    vi.spyOn(api, 'get')
      .mockResolvedValueOnce(snapshot('succeeded', { progress: { finished: false } }))
      .mockResolvedValueOnce(snapshot('succeeded', { progress: { finished: true } }));

    const { value } = await settle(waitForTask(7, { done: (task) => task.progress?.finished }));

    expect(value.progress.finished).toBe(true);
  });

  it('rides out a few failed checks but stops when the task is gone', async () => {
    vi.spyOn(api, 'get')
      .mockRejectedValueOnce(new Error('Network Error'))
      .mockRejectedValueOnce(httpError(502))
      .mockResolvedValueOnce(snapshot('succeeded', { result: { stored: true } }));
    expect((await settle(taskResult(7))).value).toEqual({ stored: true });

    vi.spyOn(api, 'get').mockRejectedValue(httpError(404, 'Task not found'));
    const { error } = await settle(waitForTask(8));
    expect(error).toBeInstanceOf(TaskError);
    expect(error.message).toBe('Task not found');
    expect(error.gone).toBe(true);
  });

  it('gives up after repeated failed checks or when the wait is over', async () => {
    vi.spyOn(api, 'get').mockRejectedValue(new Error('Network Error'));
    const lost = await settle(waitForTask(7));
    expect(lost.error.message).toMatch(/Lost contact with the server/);
    expect(lost.error.gone).toBe(false);

    vi.spyOn(api, 'get').mockResolvedValue(snapshot('running'));
    const slow = await settle(waitForTask(7, { timeoutMs: 5000 }));
    expect(slow.error).toBeInstanceOf(TaskError);
    expect(slow.error.task.state).toBe('running');
  });

  it('turns a failed task into its message', async () => {
    vi.spyOn(api, 'get').mockResolvedValue(snapshot('failed', { message: 'AI enhancement is not configured.' }));

    const { error } = await settle(taskResult(7));

    expect(error.message).toBe('AI enhancement is not configured.');
    expect(error.task.state).toBe('failed');
  });

  it('stops polling when the page no longer waits', async () => {
    const get = vi.spyOn(api, 'get').mockResolvedValue(snapshot('running'));
    const controller = new AbortController();

    const outcome = waitForTask(7, { signal: controller.signal }).catch((error) => error);
    await vi.advanceTimersByTimeAsync(600);
    controller.abort();
    const error = await outcome;

    expect(error.name).toBe('AbortError');
    const calls = get.mock.calls.length;
    await vi.advanceTimersByTimeAsync(10000);
    expect(get.mock.calls.length).toBe(calls);
  });

  it('starts a task with a request and returns its result', async () => {
    const request = vi.fn().mockResolvedValue({ status: 202, data: { data: { task: { id: 9 } } } });
    vi.spyOn(api, 'get').mockResolvedValue(snapshot('succeeded', { id: 9, result: { matches: [] } }));

    const { value } = await settle(runTask(request));

    expect(value).toEqual({ matches: [] });
    await expect(runTask(() => Promise.resolve({ data: { data: {} } }))).rejects.toThrow(TaskError);
  });

  it('names task kinds in plain words', () => {
    expect(taskLabel('resume_analysis')).toBe('Resume screening');
    expect(taskLabel('future_kind')).toBe('future kind');
  });
});

import { api } from '../services/api';

// Slow work (resume screening, bulk uploads, question banks, role matching and
// AI writing help) runs as a background task on the server. The request that
// starts it answers 202 with { task: { id } }, and the page polls the task.

const FINISHED_STATES = ['succeeded', 'failed', 'cancelled'];

const isFinished = (task) => FINISHED_STATES.includes(task?.state);

// Quick checks at first, then every few seconds.
export const pollDelay = (attempt, maxDelay = 3000) => Math.min(500 * 2 ** attempt, maxDelay);

// Consecutive status checks that may fail (a flaky network, a deploy) before giving up.
const MAX_FAILED_CHECKS = 5;

const TASK_LABELS = {
  resume_analysis: 'Resume screening',
  application_email: 'Application confirmation',
  assessment_reminder: 'Assessment reminder',
  bulk_upload: 'Resume archive',
  resume_import: 'Imported resume',
  question_bank: 'Question bank',
  assessment_questions: 'Assessment questions',
  candidate_match: 'Role matching',
  text_enhance: 'AI writing help',
};

export const taskLabel = (kind) => TASK_LABELS[kind] || String(kind || 'Task').replace(/_/g, ' ');

export class TaskError extends Error {
  // `gone`: the task no longer exists for this account (deleted, or another account's).
  constructor(message, task = null, { gone = false } = {}) {
    super(message);
    this.name = 'TaskError';
    this.task = task;
    this.gone = gone;
  }
}

export const isAbortError = (error) => (
  error?.name === 'AbortError' || error?.name === 'CanceledError' || error?.code === 'ERR_CANCELED'
);

const abortError = () => {
  const error = new Error('The wait was cancelled.');
  error.name = 'AbortError';
  return error;
};

const sleep = (ms, signal) => new Promise((resolve, reject) => {
  if (signal?.aborted) {
    reject(abortError());
    return;
  }
  const onAbort = () => {
    clearTimeout(timer);
    reject(abortError());
  };
  const timer = setTimeout(() => {
    signal?.removeEventListener('abort', onAbort);
    resolve();
  }, ms);
  signal?.addEventListener('abort', onAbort, { once: true });
});

const fetchTask = async (taskId, { signal } = {}) => {
  const response = await api.get(`/api/tasks/${encodeURIComponent(taskId)}`, { signal });
  return response.data.data;
};

/**
 * Poll a task until `done(task)` holds (by default, until it finished) and
 * resolve with that snapshot. `onUpdate` receives every snapshot. Rejects with
 * a TaskError when the task is gone or the wait is over, and with an
 * AbortError when `signal` aborts.
 */
export const waitForTask = async (taskId, {
  onUpdate,
  signal,
  done = isFinished,
  timeoutMs = 5 * 60 * 1000,
  maxDelay = 3000,
} = {}) => {
  const deadline = Date.now() + timeoutMs;
  let failedChecks = 0;
  let task = null;
  for (let attempt = 0; ; attempt += 1) {
    try {
      task = await fetchTask(taskId, { signal });
      failedChecks = 0;
    } catch (error) {
      if (isAbortError(error)) throw error;
      const status = error?.response?.status;
      if (status === 401 || status === 403 || status === 404) {
        throw new TaskError(error.response?.data?.message || 'This task is no longer available.', null, { gone: true });
      }
      failedChecks += 1;
      if (failedChecks >= MAX_FAILED_CHECKS) {
        throw new TaskError('Lost contact with the server. The work continues there; check back in a minute.', task);
      }
    }
    if (task && failedChecks === 0) {
      onUpdate?.(task);
      if (done(task)) return task;
    }
    if (Date.now() >= deadline) {
      throw new TaskError('This is taking longer than usual. The work continues on the server; check back later.', task);
    }
    await sleep(pollDelay(attempt, maxDelay), signal);
  }
};

/** Wait for a task someone is waiting on and return its result, or throw its message. */
export const taskResult = async (taskId, options) => {
  const task = await waitForTask(taskId, options);
  if (task.state === 'succeeded') return task.result || {};
  throw new TaskError(task.message || 'The work could not be finished.', task);
};

/** POST a request that starts a task, then wait for the task's result. */
export const runTask = async (request, options) => {
  const response = await request();
  const taskId = response?.data?.data?.task?.id;
  if (!taskId) throw new TaskError('The server did not start the work.');
  return taskResult(taskId, options);
};

export const retryTask = async (taskId) => {
  const response = await api.post(`/api/admin/tasks/${encodeURIComponent(taskId)}/retry`);
  return response.data.data;
};

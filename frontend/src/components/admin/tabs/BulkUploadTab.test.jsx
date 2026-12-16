import { useState } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { Tabs } from '../../ui/tabs';
import { api } from '../../../services/api';
import BulkUploadTab, { BULK_TASK_KEY } from './BulkUploadTab';

vi.mock('../../ui/select', () => ({
  Select: ({ children }) => <div>{children}</div>,
  SelectContent: ({ children }) => <div>{children}</div>,
  SelectItem: ({ children }) => <div>{children}</div>,
  SelectTrigger: ({ children, id }) => <div id={id}>{children}</div>,
  SelectValue: () => null,
}));

const { toast } = vi.hoisted(() => ({ toast: vi.fn() }));
vi.mock('../../../hooks/use-toast', () => ({ useToast: () => ({ toast }) }));

const Harness = ({ initialFile = null }) => {
  const [bulkFile, setBulkFile] = useState(initialFile);
  const [bulkJobId, setBulkJobId] = useState('3');
  const [bulkUploading, setBulkUploading] = useState(false);
  const [bulkTask, setBulkTask] = useState(null);
  return (
    <Tabs value="bulk-upload">
      <BulkUploadTab
        jobPostings={[{ id: 3, title: 'Backend Engineer', department: 'Platform', status: 'active' }]}
        bulkFile={bulkFile}
        setBulkFile={setBulkFile}
        bulkJobId={bulkJobId}
        setBulkJobId={setBulkJobId}
        bulkUploading={bulkUploading}
        setBulkUploading={setBulkUploading}
        bulkTask={bulkTask}
        setBulkTask={setBulkTask}
      />
    </Tabs>
  );
};

const item = (taskId, filename, state, extra = {}) => ({
  task_id: taskId, filename, state, attempts: 1, max_attempts: 3, message: null, result: null, can_retry: false, ...extra,
});

const snapshot = (progress, items) => ({
  data: {
    data: {
      id: 50,
      kind: 'bulk_upload',
      state: 'succeeded',
      label: 'march.zip',
      result: { total: 2, job: { id: 3, title: 'Backend Engineer' } },
      progress,
      items,
    },
  },
});

const running = snapshot(
  { total: 2, done: 1, finished: false, queued: 0, running: 1, success: 1, duplicates: 0, errors: 0 },
  [
    item(51, 'ada.pdf', 'succeeded', { result: { status: 'success', name: 'Ada', email: 'ada@example.test', match_score: 82, missing: [] } }),
    item(52, 'scan.pdf', 'running'),
  ],
);

const finished = snapshot(
  { total: 2, done: 2, finished: true, queued: 0, running: 0, success: 1, duplicates: 0, errors: 1 },
  [
    item(51, 'ada.pdf', 'succeeded', { result: { status: 'success', name: 'Ada', email: 'ada@example.test', match_score: 82, missing: [] } }),
    item(52, 'scan.pdf', 'failed', { attempts: 3, message: 'Too many files are being read right now.', can_retry: true }),
  ],
);

beforeEach(() => {
  window.sessionStorage.clear();
  toast.mockReset();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('BulkUploadTab', () => {
  it('uploads the archive, then shows each resume as the server screens it', async () => {
    const post = vi.spyOn(api, 'post').mockResolvedValue({
      status: 202,
      data: {
        message: 'Uploaded 2 resume file(s). Screening has started.',
        data: {
          task: { id: 50, kind: 'bulk_upload', state: 'queued' },
          summary: { total: 2, job: { id: 3, title: 'Backend Engineer', department: 'Platform' } },
        },
      },
    });
    vi.spyOn(api, 'get').mockResolvedValueOnce(running).mockResolvedValue(finished);
    const archive = new File(['zip'], 'march.zip', { type: 'application/zip' });
    render(<Harness initialFile={archive} />);

    fireEvent.click(screen.getByRole('button', { name: 'Upload and process' }));

    expect(await screen.findByText('Screened 1 of 2 resumes')).toBeInTheDocument();
    expect(post).toHaveBeenCalledWith('/api/admin/bulk-upload', expect.any(FormData), expect.anything());
    expect(window.sessionStorage.getItem(BULK_TASK_KEY)).toBe('50');
    expect(screen.getByText('Screening')).toBeInTheDocument();

    expect(await screen.findByText('Screened all 2 resumes', {}, { timeout: 3000 })).toBeInTheDocument();
    const rows = within(screen.getByRole('table', { name: 'Resume import results' })).getAllByRole('row').slice(1);
    expect(rows[0]).toHaveTextContent('Added');
    expect(rows[0]).toHaveTextContent('82%');
    expect(rows[1]).toHaveTextContent('Failed');
    expect(rows[1]).toHaveTextContent('Too many files are being read right now.');
    expect(toast).toHaveBeenCalledWith(expect.objectContaining({ title: 'Resume import complete' }));
  });

  it('picks up an import that was running before the page reloaded, and retries a failed resume', async () => {
    window.sessionStorage.setItem(BULK_TASK_KEY, '50');
    const get = vi.spyOn(api, 'get').mockResolvedValue(finished);
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: { data: { id: 52, state: 'queued' } } });
    render(<Harness />);

    const retry = await screen.findByRole('button', { name: 'Retry scan.pdf' });
    expect(get).toHaveBeenCalledWith('/api/tasks/50', expect.anything());
    expect(toast).not.toHaveBeenCalled(); // it had finished before the page opened

    get.mockResolvedValue(running);
    fireEvent.click(retry);

    await waitFor(() => expect(post).toHaveBeenCalledWith('/api/admin/tasks/52/retry'));
    expect(await screen.findByText('Screened 1 of 2 resumes')).toBeInTheDocument();
  });

  it('forgets an import the server no longer has', async () => {
    window.sessionStorage.setItem(BULK_TASK_KEY, '50');
    vi.spyOn(api, 'get').mockRejectedValue(Object.assign(new Error('HTTP 404'), {
      response: { status: 404, data: { message: 'Task not found' } },
    }));
    render(<Harness />);

    expect(await screen.findByRole('button', { name: 'Upload and process' })).toBeInTheDocument();
    expect(window.sessionStorage.getItem(BULK_TASK_KEY)).toBeNull();
  });
});

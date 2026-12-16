import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { Tabs } from '../../ui/tabs';
import { api } from '../../../services/api';
import TasksTab from './TasksTab';

const { toast } = vi.hoisted(() => ({ toast: vi.fn() }));
vi.mock('../../../hooks/use-toast', () => ({ useToast: () => ({ toast }) }));

const task = (id, kind, state, extra = {}) => ({
  id,
  kind,
  state,
  attempts: 1,
  max_attempts: 3,
  message: null,
  created_at: '2026-12-15T05:00:00Z',
  retry_at: null,
  label: null,
  created_by: { id: 2, name: 'Asha Verma' },
  can_retry: false,
  ...extra,
});

const page = (tasks) => ({
  data: {
    data: {
      tasks,
      counts: { queued: 0, running: 0, succeeded: 1, failed: 1, cancelled: 0 },
      next_before: null,
    },
  },
});

beforeEach(() => {
  toast.mockReset();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('TasksTab', () => {
  it('lists tasks in plain words, filters them, and retries a failure', async () => {
    const get = vi.spyOn(api, 'get').mockResolvedValue(page([
      task(8, 'resume_import', 'failed', {
        attempts: 3, label: 'scan.pdf', message: 'Too many files are being read right now.', can_retry: true,
      }),
      task(7, 'resume_analysis', 'succeeded', { label: 'Ada Candidate', created_by: null }),
    ]));
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: { data: task(8, 'resume_import', 'queued', { attempts: 0 }) } });
    render(<Tabs value="tasks"><TasksTab /></Tabs>);

    const table = await screen.findByRole('table', { name: 'Background tasks' });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows[0]).toHaveTextContent('Imported resume');
    expect(rows[0]).toHaveTextContent('scan.pdf');
    expect(rows[0]).toHaveTextContent('3/3');
    expect(rows[1]).toHaveTextContent('Resume screening');
    expect(rows[1]).toHaveTextContent('Candidate or system');
    expect(within(rows[1]).queryByRole('button', { name: /Retry/ })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /^Failed/ }));
    await waitFor(() => expect(get).toHaveBeenLastCalledWith('/api/admin/tasks', { params: { limit: 50, state: 'failed' } }));

    fireEvent.click(within(rows[0]).getByRole('button', { name: 'Retry Imported resume scan.pdf' }));
    await waitFor(() => expect(post).toHaveBeenCalledWith('/api/admin/tasks/8/retry'));
    expect(toast).toHaveBeenCalledWith(expect.objectContaining({ title: 'Queued again' }));
  });

  it('says when a failed task will run again', async () => {
    vi.spyOn(api, 'get').mockResolvedValue(page([
      task(9, 'question_bank', 'queued', { retry_at: '2026-12-15T05:10:00Z', message: 'The reader stopped.' }),
    ]));
    render(<Tabs value="tasks"><TasksTab /></Tabs>);

    const row = within(await screen.findByRole('table', { name: 'Background tasks' })).getAllByRole('row')[1];
    expect(row).toHaveTextContent('Retrying');
    expect(row).toHaveTextContent('The reader stopped. Next try');
  });
});

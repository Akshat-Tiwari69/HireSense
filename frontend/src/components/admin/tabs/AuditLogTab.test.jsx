import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

import { Tabs } from '../../ui/tabs';
import { api } from '../../../services/api';
import AuditLogTab from './AuditLogTab';

const { toast } = vi.hoisted(() => ({ toast: vi.fn() }));
vi.mock('../../../hooks/use-toast', () => ({ useToast: () => ({ toast }) }));

const entry = (id, action, extra = {}) => ({
  id,
  created_at: '2026-12-16T04:30:00+00:00',
  user_id: 2,
  user_email: 'asha@hiresense.test',
  action,
  entity_type: 'candidate',
  entity_id: 7,
  details: null,
  ip_address: '203.0.113.9',
  user_agent: null,
  ...extra,
});

const page = (entries, extra = {}) => ({
  data: {
    data: {
      entries,
      next_before: null,
      actions: ['final_decision', 'update_candidate', 'void_assessment'],
      entity_types: ['assessment', 'candidate'],
      ...extra,
    },
  },
});

const renderTab = () => render(<Tabs value="audit-log"><AuditLogTab /></Tabs>);
const rowsOf = async () => within(await screen.findByRole('table', { name: 'Administrative audit trail' }))
  .getAllByRole('row').slice(1);

const originalTimeZone = process.env.TZ;
const originalScrollIntoView = Element.prototype.scrollIntoView;

// jsdom does no layout, so the select menu's scrolling is stubbed.
beforeAll(() => {
  Element.prototype.scrollIntoView = () => {};
});

afterAll(() => {
  if (originalScrollIntoView) Element.prototype.scrollIntoView = originalScrollIntoView;
  else delete Element.prototype.scrollIntoView;
});

beforeEach(() => {
  toast.mockReset();
});

afterEach(() => {
  vi.restoreAllMocks();
  if (originalTimeZone === undefined) delete process.env.TZ;
  else process.env.TZ = originalTimeZone;
});

describe('AuditLogTab', () => {
  it('shows who did what, what changed, and from where', async () => {
    process.env.TZ = 'Asia/Kolkata';
    const get = vi.spyOn(api, 'get').mockResolvedValue(page([
      entry(4, 'schedule_assessment', {
        entity_type: 'scheduled_assessment',
        entity_id: 12,
        details: { scheduled_time: '2026-12-16T07:58:00+00:00' },
      }),
      entry(3, 'update_candidate', {
        details: {
          changes: { status: { from: 'applied', to: 'under_review' }, phone: 'changed' },
          applied_job_id: 4,
        },
        user_agent: 'Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0',
      }),
      entry(2, 'accept_assessment_rules', {
        user_id: null,
        user_email: null,
        entity_type: 'assessment',
        entity_id: 99,
        details: { actor: 'candidate', rules_version: '2026-12-14' },
      }),
      entry(1, 'demo_reset', {
        user_id: null, user_email: null, entity_type: null, entity_id: null, ip_address: null,
        details: { deleted_rows: { candidates: 12 } },
      }),
      entry(0, 'request_password_reset', {
        user_id: null, user_email: null, entity_type: 'user', entity_id: 5,
        details: { actor: 'visitor', delivered: true },
      }),
    ]));
    renderTab();

    const [scheduled, ...rows] = await rowsOf();
    expect(get).toHaveBeenCalledWith('/api/admin/audit-log', { params: { limit: 50 } });
    // Times in the details read in the admin's time zone, like the entry's own.
    expect(scheduled).toHaveTextContent('scheduled assessment #12');
    expect(scheduled).toHaveTextContent(/scheduled time: .*1:28\s?PM/);
    expect(scheduled).not.toHaveTextContent('2026-12-16T07:58');
    expect(rows[0]).toHaveTextContent('asha@hiresense.test');
    expect(rows[0]).toHaveTextContent('update candidate');
    expect(rows[0]).toHaveTextContent('candidate #7');
    expect(rows[0]).toHaveTextContent('status from applied → to under_review');
    expect(rows[0]).toHaveTextContent('phone changed');
    expect(rows[0]).toHaveTextContent('applied job id: 4');
    expect(rows[0]).toHaveTextContent('203.0.113.9');
    expect(within(rows[0]).getByTitle('Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0')).toBeInTheDocument();

    expect(rows[1]).toHaveTextContent('Candidate');
    expect(rows[1]).toHaveTextContent('rules version: 2026-12-14');
    expect(rows[1]).not.toHaveTextContent('actor:');

    expect(rows[2]).toHaveTextContent('System');
    expect(rows[2]).toHaveTextContent('deleted rows: {"candidates":12}');

    expect(rows[3]).toHaveTextContent('Signed-out visitor');
    expect(rows[3]).toHaveTextContent('request password reset');
    expect(rows[3]).toHaveTextContent('delivered: yes');
  });

  it('sends the chosen filters, with dates as whole days in the admin’s time zone', async () => {
    process.env.TZ = 'Asia/Kolkata';
    const get = vi.spyOn(api, 'get').mockResolvedValue(page([entry(1, 'final_decision')]));
    renderTab();
    await rowsOf();

    fireEvent.change(screen.getByLabelText('Staff email'), { target: { value: ' asha ' } });
    fireEvent.click(screen.getByRole('combobox', { name: 'Action' }));
    fireEvent.click(await screen.findByRole('option', { name: 'final decision' }));
    fireEvent.change(screen.getByLabelText('Record number'), { target: { value: '42' } });
    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-12-15' } });
    fireEvent.change(screen.getByLabelText('To'), { target: { value: '2026-12-16' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply filters' }));

    await waitFor(() => expect(get).toHaveBeenLastCalledWith('/api/admin/audit-log', {
      params: {
        limit: 50,
        actor: 'asha',
        action: 'final_decision',
        entity_id: '42',
        since: '2026-12-14T18:30:00.000Z',
        until: '2026-12-16T18:30:00.000Z',
      },
    }));

    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    await waitFor(() => expect(get).toHaveBeenLastCalledWith('/api/admin/audit-log', { params: { limit: 50 } }));
    expect(screen.getByLabelText('Staff email')).toHaveValue('');
  });

  it('explains a filter it cannot use instead of sending it', async () => {
    const get = vi.spyOn(api, 'get').mockResolvedValue(page([entry(1, 'final_decision')]));
    renderTab();
    await rowsOf();

    fireEvent.change(screen.getByLabelText('Record number'), { target: { value: 'abc' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply filters' }));
    expect(screen.getByRole('alert')).toHaveTextContent('The record number must be a whole number');

    fireEvent.change(screen.getByLabelText('Record number'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-12-16' } });
    fireEvent.change(screen.getByLabelText('To'), { target: { value: '2026-12-15' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply filters' }));
    expect(screen.getByRole('alert')).toHaveTextContent('The start date must be on or before the end date.');
    expect(get).toHaveBeenCalledTimes(1);
  });

  it('pages back through older entries', async () => {
    const get = vi.spyOn(api, 'get')
      .mockResolvedValueOnce(page([entry(9, 'final_decision'), entry(8, 'final_decision')], { next_before: 8 }))
      .mockResolvedValueOnce(page([entry(7, 'void_assessment')]));
    renderTab();
    expect(await rowsOf()).toHaveLength(2);

    fireEvent.click(screen.getByRole('button', { name: 'Show older entries' }));
    await waitFor(async () => expect(await rowsOf()).toHaveLength(3));
    expect(get).toHaveBeenLastCalledWith('/api/admin/audit-log', { params: { limit: 50, before: 8 } });
    expect(screen.queryByRole('button', { name: 'Show older entries' })).toBeNull();
  });

  it('says when no entry matches, and when the trail cannot load', async () => {
    vi.spyOn(api, 'get')
      .mockResolvedValueOnce(page([entry(1, 'final_decision')]))
      .mockResolvedValueOnce(page([]))
      .mockRejectedValueOnce({ response: { data: { message: 'Internal server error' } } });
    renderTab();
    await rowsOf();

    fireEvent.change(screen.getByLabelText('Staff email'), { target: { value: 'nobody' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply filters' }));
    expect(await screen.findByText('No audit entries match these filters')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      variant: 'destructive',
      title: 'Could not load the audit trail',
      description: 'Internal server error',
    })));
  });
});

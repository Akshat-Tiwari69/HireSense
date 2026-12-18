import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api } from '../../../services/api';
import CandidatePrivacyDialog from './CandidatePrivacyDialog';

const { toast } = vi.hoisted(() => ({ toast: vi.fn() }));
vi.mock('../../../hooks/use-toast', () => ({ useToast: () => ({ toast }) }));

const SUMMARY = {
  email: 'meera@example.com',
  applications: [
    { id: 4, job_title: 'Data Analyst', status: 'under_review', created_at: '2026-12-01T05:00:00Z', has_resume: true },
    { id: 9, job_title: 'BI Engineer', status: 'applied', created_at: '2026-12-10T05:00:00Z', has_resume: false },
  ],
  assessments: 1,
  screenshots: 2,
  emails: 3,
  consent: [{ notice_version: '2026-12-16', recorded_at: '2026-12-01T05:00:00Z' }],
};

const renderDialog = (props = {}) => render(
  <CandidatePrivacyDialog candidate={{ id: 4, name: 'Meera' }} onClose={vi.fn()} onErased={vi.fn()} {...props} />,
);

beforeEach(() => {
  toast.mockReset();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('CandidatePrivacyDialog', () => {
  it('shows everything stored about the person before anything is done', async () => {
    const get = vi.spyOn(api, 'get').mockResolvedValue({ data: { data: SUMMARY } });
    renderDialog();

    expect(await screen.findByText('meera@example.com')).toBeInTheDocument();
    expect(get).toHaveBeenCalledWith('/api/admin/candidates/4/privacy');
    expect(screen.getByText(/Data Analyst/)).toHaveTextContent('under review');
    expect(screen.getByText(/BI Engineer/)).toHaveTextContent('resume deleted');
    expect(screen.getByText(/1 assessment, 2 screenshots, 3 emails sent/))
      .toHaveTextContent('Agreed to the privacy notice version 2026-12-16.');
  });

  it('downloads a copy as a ZIP', async () => {
    const zip = new Blob(['zip']);
    vi.spyOn(api, 'get').mockImplementation((url) => Promise.resolve(
      url.endsWith('/export') ? { data: zip } : { data: { data: SUMMARY } },
    ));
    const created = vi.fn(() => 'blob:export');
    const revoked = vi.fn();
    vi.stubGlobal('URL', { ...URL, createObjectURL: created, revokeObjectURL: revoked });
    // jsdom cannot follow a download link.
    const clicked = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    renderDialog();

    fireEvent.click(await screen.findByRole('button', { name: 'Download a copy' }));

    await waitFor(() => expect(created).toHaveBeenCalledWith(zip));
    expect(api.get).toHaveBeenCalledWith('/api/admin/candidates/4/export', { responseType: 'blob' });
    expect(clicked).toHaveBeenCalledTimes(1);
    expect(revoked).toHaveBeenCalledWith('blob:export');
    expect(toast).toHaveBeenCalledWith(expect.objectContaining({ title: 'Export ready' }));
    vi.unstubAllGlobals();
  });

  it('erases only once the email is typed back', async () => {
    vi.spyOn(api, 'get').mockResolvedValue({ data: { data: SUMMARY } });
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: { data: { application_ids: [4, 9] } } });
    const onClose = vi.fn();
    const onErased = vi.fn();
    renderDialog({ onClose, onErased });

    const erase = await screen.findByRole('button', { name: /Erase all of this person/ });
    const confirmation = screen.getByLabelText('Type meera@example.com to confirm');
    expect(erase).toBeDisabled();
    fireEvent.change(confirmation, { target: { value: 'someone@example.com' } });
    expect(erase).toBeDisabled();
    fireEvent.change(confirmation, { target: { value: ' Meera@Example.com ' } });
    fireEvent.click(erase);

    await waitFor(() => expect(post).toHaveBeenCalledWith(
      '/api/admin/candidates/4/erase', { confirm_email: 'Meera@Example.com' },
    ));
    expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      title: 'Candidate data erased',
      description: '2 applications and everything linked to them were deleted.',
    }));
    expect(onErased).toHaveBeenCalled();
    expect(onClose).toHaveBeenCalled();
  });

  it('says when the data cannot be loaded', async () => {
    vi.spyOn(api, 'get').mockRejectedValue({ response: { data: { message: 'Candidate not found' } } });
    renderDialog();

    expect(await screen.findByRole('alert')).toHaveTextContent('Candidate not found');
    expect(screen.queryByRole('button', { name: 'Download a copy' })).toBeNull();
  });
});

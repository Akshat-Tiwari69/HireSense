import { act, renderHook, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api } from '../services/api';
import useJobPostings, { jobPayload } from './useJobPostings';

vi.mock('../services/api', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

const form = {
  title: 'Backend Engineer',
  description: 'Own the hiring APIs.',
  required_skills: 'Python, Flask',
  preferred_skills: '',
  min_experience: '2',
  max_experience: '5',
  department: 'Platform',
  work_mode: 'Remote',
  sector_id: '3',
  status: 'active',
  employment_type: 'full-time',
  experience_level: 'mid',
  salary_range: '',
  closes_at: '',
  role_complexity_level: 'intermediate',
  blind_review: true,
};

describe('jobPayload', () => {
  it('sends the chosen sector for admins, or none', () => {
    expect(jobPayload(form)).toEqual(expect.objectContaining({
      sector_id: 3, min_experience: 2, max_experience: 5, closes_at: null, blind_review: true,
    }));
    expect(jobPayload({ ...form, sector_id: 'none' }).sector_id).toBeNull();
    expect(jobPayload({ ...form, sector_id: '' }).sector_id).toBeNull();
  });

  it('never sends a sector for staff limited to one', () => {
    const payload = jobPayload(form, { sectorScoped: true });

    expect(payload).not.toHaveProperty('sector_id');
    expect(payload).toEqual(expect.objectContaining({ title: 'Backend Engineer', status: 'active' }));
  });
});

describe('useJobPostings', () => {
  const toast = vi.fn();
  const render = async (options) => {
    const view = renderHook(
      () => useJobPostings({ toast, sectorScoped: true, ...options }), { wrapper: MemoryRouter },
    );
    await waitFor(() => expect(view.result.current.jobList.loading).toBe(false));
    return view;
  };
  const job = {
    id: 4, title: 'Backend Engineer', required_skills: 'Python, Flask', preferred_skills: '',
    min_experience: 2, max_experience: 5, department: 'Platform', work_mode: 'Remote',
    sector_id: 2, sector_name: 'Engineering', status: 'active', employment_type: 'full-time',
    experience_level: 'mid', salary_range: '', closes_at: null, role_complexity_level: 'intermediate',
  };

  beforeEach(() => {
    api.get.mockResolvedValue({ data: { data: [job], total: 1 } });
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it('pauses a role without naming a sector and reloads the list', async () => {
    api.put.mockResolvedValue({ data: { status: 'success' } });
    const { result } = await render();

    act(() => result.current.openEditJob(job));
    act(() => result.current.setJobForm((current) => ({ ...current, status: 'paused' })));
    await act(() => result.current.handleSaveJob());

    expect(api.put).toHaveBeenCalledTimes(1);
    const [url, payload] = api.put.mock.calls[0];
    expect(url).toBe('/api/jobs/postings/4');
    expect(payload.status).toBe('paused');
    expect(payload).not.toHaveProperty('sector_id');
    expect(api.get.mock.calls.map(([url]) => url)).toEqual(
      Array(2).fill('/api/jobs/postings?status=all&page=1&page_size=25'),
    );
    expect(result.current.jobModalOpen).toBe(false);
  });

  it('keeps the form open and explains a refusal', async () => {
    api.post.mockRejectedValue({ response: { data: { message: 'You can only create jobs in your own sector' } } });
    const { result } = await render();

    act(() => result.current.openCreateJob());
    act(() => result.current.setJobForm((current) => ({ ...current, title: 'Analyst', required_skills: 'SQL' })));
    await act(() => result.current.handleSaveJob());

    expect(result.current.jobModalOpen).toBe(true);
    expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      variant: 'destructive', description: 'You can only create jobs in your own sector',
    }));
  });

  it('closes a role and tells the person it was kept', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    api.delete.mockResolvedValue({ data: { data: { action: 'archived' }, message: 'Job posting archived' } });
    const { result } = await render();

    await act(() => result.current.handleDeleteJob(4));

    expect(api.delete).toHaveBeenCalledWith('/api/jobs/postings/4');
    expect(toast).toHaveBeenCalledWith(expect.objectContaining({ title: 'Job closed' }));
    window.confirm.mockRestore();
  });

  it('refreshes the pipeline when a confirmed match adds an application', async () => {
    const onApplicationCreated = vi.fn();
    api.patch.mockResolvedValue({ data: { message: 'Added', data: { application_created: true } } });
    api.get.mockResolvedValue({ data: { data: [] } });
    const { result } = await render({ onApplicationCreated });

    await act(() => result.current.handleReviewCandidateMatch(7, 4, 'confirmed'));

    expect(api.patch).toHaveBeenCalledWith('/api/jobs/matches/7/4', { status: 'confirmed' });
    expect(api.get).toHaveBeenCalledWith('/api/jobs/postings/4/candidates');
    expect(onApplicationCreated).toHaveBeenCalledTimes(1);
  });
});

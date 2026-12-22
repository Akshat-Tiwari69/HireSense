import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { api } from '../../../services/api';
import JobModal from './JobModal';

vi.mock('../../ui/select', () => ({
  Select: ({ children }) => <div>{children}</div>,
  SelectContent: ({ children }) => <div>{children}</div>,
  SelectItem: ({ children }) => <div>{children}</div>,
  SelectTrigger: ({ children, id }) => <div id={id}>{children}</div>,
  SelectValue: () => null,
}));

afterEach(() => {
  vi.restoreAllMocks();
});

const renderModal = (form = {}, props = {}) => render(
  <JobModal
    jobModalOpen
    setJobModalOpen={vi.fn()}
    editingJob={null}
    jobForm={{
      title: '',
      description: '',
      required_skills: '',
      preferred_skills: '',
      min_experience: 0,
      max_experience: '',
      department: '',
      work_mode: 'On-Site',
      sector_id: '',
      status: 'draft',
      employment_type: 'full-time',
      experience_level: 'mid',
      salary_range: '',
      closes_at: '',
      role_complexity_level: 'intermediate',
      ...form,
    }}
    setJobForm={vi.fn()}
    savingJob={false}
    enhancingJob={false}
    setEnhancingJob={vi.fn()}
    sectors={[]}
    handleSaveJob={vi.fn()}
    {...props}
  />,
);

describe('JobModal posting controls', () => {
  it('switches blind review on for the role', () => {
    const setJobForm = vi.fn();
    renderModal({ title: 'Analyst' }, { setJobForm });

    fireEvent.click(screen.getByRole('checkbox', { name: /blind review/i }));

    expect(setJobForm).toHaveBeenCalledWith(expect.objectContaining({ title: 'Analyst', blind_review: true }));
  });

  it('exposes the canonical work mode and supported publishing fields on create', () => {
    renderModal();

    expect(screen.getByText('Work mode')).toBeInTheDocument();
    expect(screen.getByText('On-site')).toBeInTheDocument();
    expect(screen.getByText('Draft')).toBeInTheDocument();
    expect(screen.getByText('Role complexity')).toBeInTheDocument();
    expect(screen.getByLabelText('Applications close')).toHaveAttribute('type', 'datetime-local');
  });
});

describe('JobModal AI writing help', () => {
  it('fills the form from the finished background task', async () => {
    const post = vi.spyOn(api, 'post').mockResolvedValue({
      status: 202,
      data: { status: 'success', data: { task: { id: 41, kind: 'text_enhance', state: 'queued' } } },
    });
    const get = vi.spyOn(api, 'get').mockResolvedValue({
      data: {
        data: {
          id: 41,
          state: 'succeeded',
          result: {
            enhanced_title: 'Senior Backend Engineer',
            enhanced_description: 'Own the hiring APIs.',
            required_skills: 'Python, Flask',
            preferred_skills: 'Redis',
          },
        },
      },
    });
    const setJobForm = vi.fn();
    const setEnhancingJob = vi.fn();
    renderModal({ title: 'backend dev' }, { setJobForm, setEnhancingJob });

    fireEvent.click(screen.getByRole('button', { name: 'Refine with AI' }));

    await waitFor(() => expect(setJobForm).toHaveBeenCalled());
    expect(post).toHaveBeenCalledWith('/api/admin/ai-enhance', expect.objectContaining({ type: 'job', title: 'backend dev' }));
    expect(get).toHaveBeenCalledWith('/api/tasks/41', expect.anything());
    const update = setJobForm.mock.calls[0][0];
    expect(update({ title: 'backend dev', description: '' })).toEqual(expect.objectContaining({
      title: 'Senior Backend Engineer',
      required_skills: 'Python, Flask',
    }));
    await waitFor(() => expect(setEnhancingJob).toHaveBeenLastCalledWith(false));
  });

  it('shows why the enhancement failed', async () => {
    vi.spyOn(api, 'post').mockResolvedValue({ data: { data: { task: { id: 42 } } } });
    vi.spyOn(api, 'get').mockResolvedValue({
      data: { data: { id: 42, state: 'failed', message: 'The AI provider could not enhance this text.' } },
    });
    const setJobForm = vi.fn();
    const setEnhancingJob = vi.fn();
    renderModal({ title: 'backend dev' }, { setJobForm, setEnhancingJob });

    fireEvent.click(screen.getByRole('button', { name: 'Refine with AI' }));

    await waitFor(() => expect(setEnhancingJob).toHaveBeenLastCalledWith(false));
    expect(setJobForm).not.toHaveBeenCalled();
  });
});

describe('JobModal for staff limited to one sector', () => {
  it('shows their sector instead of a choice and leaves out AI writing help', () => {
    renderModal({ title: 'backend dev' }, {
      sectors: [{ id: 2, name: 'Engineering' }, { id: 3, name: 'Sales' }],
      canRefine: false,
      fixedSectorName: 'Engineering',
    });

    const sector = screen.getByLabelText('Sector');
    expect(sector).toHaveValue('Engineering');
    expect(sector).toHaveAttribute('readonly');
    expect(screen.getByText('Your roles stay in your sector.')).toBeInTheDocument();
    expect(screen.queryByText('No sector')).not.toBeInTheDocument();
    expect(screen.queryByText('Sales')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Refine with AI' })).not.toBeInTheDocument();
  });
});

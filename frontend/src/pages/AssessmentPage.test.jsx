import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import AssessmentPage from './AssessmentPage';
import { api } from '../services/api';

vi.mock('../services/api', () => ({
  api: { get: vi.fn(), post: vi.fn() },
}));

vi.mock('../hooks/useProctorStream', () => ({
  useProctorStream: () => ({ mediaStream: null, isStreaming: false, streamError: null }),
}));

const START_URL = '/api/interviewee/assessment/start';

const verification = (overrides = {}) => ({
  candidate_name: 'Ada Candidate',
  scheduled_time: '2026-12-14T10:00:00+00:00',
  can_start: true,
  already_started: false,
  assessment_status: 'scheduled',
  // The lobby's camera check has its own tests; these cover the page's flow.
  proctoring_enabled: false,
  duration_minutes: 60,
  rules_version: '2026-12-14',
  start_window: { opens_in_seconds: 0, closes_in_seconds: 40 * 60 },
  sections: [{ key: 'knowledge', count: 1 }],
  ...overrides,
});

const session = (overrides = {}) => ({
  assessment_id: 99,
  candidate_name: 'Ada Candidate',
  proctoring_enabled: false,
  is_technical_role: false,
  mcq_questions: [{ id: 1, question: 'Which structure is first in, first out?', options: ['Stack', 'Queue', 'Tree', 'Graph'] }],
  psychometric_scenarios: [],
  coding_problem: null,
  remaining_seconds: 3600,
  saved_mcq_answers: {},
  saved_psychometric_answers: {},
  saved_coding: null,
  ...overrides,
});

const renderPage = () => render(
  <MemoryRouter>
    <AssessmentPage />
  </MemoryRouter>,
);

const verifyWith = (data) => api.get.mockResolvedValue({ data: { status: 'success', data } });

describe('AssessmentPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.sessionStorage.setItem('assessmentToken', 'candidate-token');
  });

  it('opens the lobby without starting the assessment', async () => {
    verifyWith(verification());
    renderPage();

    expect(await screen.findByRole('heading', { name: 'Welcome, Ada Candidate' })).toBeInTheDocument();
    expect(api.get).toHaveBeenCalledWith('/api/interviewee/assessment/verify', expect.anything());
    expect(api.post).not.toHaveBeenCalled();
  });

  it('starts from the lobby with the accepted rules and opens the questions', async () => {
    verifyWith(verification());
    api.post.mockResolvedValue({ data: { status: 'success', data: session() } });
    renderPage();

    await screen.findByRole('heading', { name: 'Welcome, Ada Candidate' });
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: 'Start assessment' }));

    expect(await screen.findByText('Which structure is first in, first out?')).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post.mock.calls[0][0]).toBe(START_URL);
    expect(api.post.mock.calls[0][1]).toEqual({ rules_version: '2026-12-14' });
    expect(screen.queryByRole('heading', { name: 'Welcome, Ada Candidate' })).not.toBeInTheDocument();
  });

  it('resumes a started assessment without the lobby', async () => {
    verifyWith(verification({ already_started: true, assessment_status: 'in_progress', sections: undefined }));
    api.post.mockResolvedValue({
      data: { status: 'success', data: session({ is_resume: true, remaining_seconds: 1200 }) },
    });
    renderPage();

    expect(await screen.findByText('Which structure is first in, first out?')).toBeInTheDocument();
    expect(api.post.mock.calls[0][0]).toBe(START_URL);
    expect(api.post.mock.calls[0][1]).toBeNull();
    expect(screen.getByText('20:00')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Welcome, Ada Candidate' })).not.toBeInTheDocument();
  });

  it('asks for the rules when a started assessment never recorded them', async () => {
    // Started 40 minutes ago, so the start window has closed; resuming is still allowed.
    verifyWith(verification({
      already_started: true,
      assessment_status: 'in_progress',
      can_start: false,
      start_window: { opens_in_seconds: 0, closes_in_seconds: 0 },
      sections: undefined,
    }));
    api.post
      .mockRejectedValueOnce({
        response: { status: 400, data: { message: 'Review and accept the assessment rules before you start.', data: { rules_required: true } } },
      })
      .mockResolvedValueOnce({ data: { status: 'success', data: session({ is_resume: true }) } });
    renderPage();

    expect(await screen.findByRole('heading', { name: 'Welcome, Ada Candidate' })).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: 'Start assessment' }));

    expect(await screen.findByText('Which structure is first in, first out?')).toBeInTheDocument();
    expect(api.post.mock.calls[1][1]).toEqual({ rules_version: '2026-12-14' });
  });

  it('keeps the candidate in the lobby when the rules changed since the page opened', async () => {
    verifyWith(verification());
    api.post.mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          message: 'The assessment rules have been updated. Reload this page to review them before you start.',
          data: { rules_required: true, rules_version: '2027-01-01' },
        },
      },
    });
    renderPage();

    await screen.findByRole('heading', { name: 'Welcome, Ada Candidate' });
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: 'Start assessment' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(/Reload this page/);
    expect(screen.getByRole('heading', { name: 'Welcome, Ada Candidate' })).toBeInTheDocument();
    expect(window.sessionStorage.getItem('assessmentToken')).toBe('candidate-token');
  });

  it('shows a closed link when starting finds the assessment finished', async () => {
    verifyWith(verification());
    api.post.mockRejectedValueOnce({
      response: { status: 400, data: { message: 'This assessment has already been completed.' } },
    });
    renderPage();

    await screen.findByRole('heading', { name: 'Welcome, Ada Candidate' });
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: 'Start assessment' }));

    expect(await screen.findByRole('heading', { name: 'Assessment unavailable' })).toBeInTheDocument();
    expect(screen.getByText('This assessment has already been completed.')).toBeInTheDocument();
    await waitFor(() => expect(window.sessionStorage.getItem('assessmentToken')).toBeNull());
  });

  it('explains a missed start window instead of showing the lobby', async () => {
    verifyWith(verification({ can_start: false, assessment_status: 'expired' }));
    renderPage();

    expect(await screen.findByRole('heading', { name: 'Assessment unavailable' })).toBeInTheDocument();
    expect(screen.getByText(/time to start this assessment has passed/)).toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });
});

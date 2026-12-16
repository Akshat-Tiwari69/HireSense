import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { EditorView } from '@codemirror/view';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import AssessmentPage from './AssessmentPage';
import { loadCodeDraft, saveCodeDraft } from '../lib/codeDrafts';
import { api } from '../services/api';

vi.mock('../services/api', () => ({
  api: { get: vi.fn(), post: vi.fn() },
}));

const proctorStream = vi.hoisted(() => ({
  current: {},
}));

vi.mock('../hooks/useProctorStream', () => ({
  useProctorStream: () => ({
    mediaStream: null,
    isStreaming: false,
    cameraError: null,
    connectionError: null,
    liveVideo: { state: 'idle', route: null, viewers: 0 },
    ...proctorStream.current,
  }),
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

const problem = {
  id: 5,
  title: 'Add two numbers',
  description: 'Return the sum of a and b.',
  difficulty: 'easy',
  starter_code: {
    python: 'def solve(a, b):\n    pass\n',
    javascript: 'function solve(a, b) {\n}\n',
  },
  test_cases: [{ input: '1, 2', expected: '3', is_hidden: false }],
};
const savedCode = 'def solve(a, b):\n    return a + b\n';

const codingSession = (overrides = {}) => session({
  is_resume: true,
  is_technical_role: true,
  mcq_questions: [],
  coding_problem: problem,
  saved_coding: { problem_id: 5, language: 'python', code: savedCode, test_cases_passed: 1, total_test_cases: 1 },
  ...overrides,
});

const resumeWith = (data) => {
  verifyWith(verification({ already_started: true, assessment_status: 'in_progress', sections: undefined }));
  api.post.mockResolvedValue({ data: { status: 'success', data } });
};

const renderPage = () => render(
  <MemoryRouter>
    <AssessmentPage />
  </MemoryRouter>,
);

const verifyWith = (data) => api.get.mockResolvedValue({ data: { status: 'success', data } });

describe('AssessmentPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    proctorStream.current = {};
    window.sessionStorage.setItem('assessmentToken', 'candidate-token');
    window.localStorage.clear();
  });

  const violationPosts = () => api.post.mock.calls.filter(([url]) => url.endsWith('/violation'));

  it('records a camera problem as a proctoring event', async () => {
    proctorStream.current = { cameraError: 'Camera access ended during the assessment.' };
    resumeWith(session({ is_resume: true, proctoring_enabled: true }));
    renderPage();

    expect(await screen.findByText('Camera access ended during the assessment.')).toBeInTheDocument();
    await waitFor(() => expect(violationPosts()).toHaveLength(1));
    expect(violationPosts()[0]).toEqual([
      '/api/interviewee/assessment/99/violation',
      expect.objectContaining({ violation_type: 'camera_interrupted', severity: 'high' }),
    ]);
  });

  it('shows a failed video connection without recording it against the candidate', async () => {
    proctorStream.current = {
      isStreaming: true,
      connectionError: 'Unable to connect to live proctoring. Retrying automatically.',
      liveVideo: { state: 'failed', route: null, viewers: 1 },
    };
    resumeWith(session({ is_resume: true, proctoring_enabled: true }));
    renderPage();

    expect(await screen.findByText(/Live video to staff could not connect/)).toBeInTheDocument();
    expect(screen.getByText('Unable to connect to live proctoring. Retrying automatically.')).toBeInTheDocument();
    expect(violationPosts()).toEqual([]);
  });

  it('tells the candidate when staff watch through a relay', async () => {
    proctorStream.current = {
      isStreaming: true,
      liveVideo: { state: 'connected', route: 'relay', viewers: 1 },
    };
    resumeWith(session({ is_resume: true, proctoring_enabled: true }));
    renderPage();

    expect(await screen.findByText('Staff are viewing your camera live, through a relay server.')).toBeInTheDocument();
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

  it('restores unsaved code from this device after a reload', async () => {
    const draftCode = 'def solve(a, b):\n    return b + a  # unsaved\n';
    saveCodeDraft(99, {
      language: 'python',
      codes: { python: draftCode },
      savedSolution: { language: 'python', code: savedCode },
    });
    resumeWith(codingSession());
    renderPage();

    const editor = await screen.findByRole('textbox', { name: 'Code solution' });
    expect(editor).toHaveTextContent('# unsaved');
    expect(screen.getByText(/Restored your unsaved code from this device/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save solution' })).toBeEnabled();
  });

  it('prefers a solution saved after the draft was written, for example on another device', async () => {
    saveCodeDraft(99, {
      language: 'python',
      codes: { python: 'stale draft' },
      savedSolution: { language: 'python', code: 'def solve(a, b):\n    return 0\n' },
    });
    resumeWith(codingSession());
    renderPage();

    const editor = await screen.findByRole('textbox', { name: 'Code solution' });
    expect(editor).toHaveTextContent('return a + b');
    expect(editor).not.toHaveTextContent('stale draft');
    expect(screen.queryByText(/Restored your unsaved code/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Solution saved' })).toBeDisabled();
  });

  it('keeps the code on this device as the candidate types', async () => {
    resumeWith(codingSession({ saved_coding: null }));
    renderPage();

    const editor = await screen.findByRole('textbox', { name: 'Code solution' });
    const view = EditorView.findFromDOM(editor);
    view.dispatch({ changes: { from: view.state.doc.length, insert: '# thinking' } });

    await waitFor(() => expect(loadCodeDraft(99, null)?.codes.python).toBe(`${problem.starter_code.python}# thinking`));
  });

  it('removes the code kept on this device once the assessment is submitted', async () => {
    resumeWith(codingSession());
    renderPage();

    const editor = await screen.findByRole('textbox', { name: 'Code solution' });
    const view = EditorView.findFromDOM(editor);
    view.dispatch({ changes: { from: view.state.doc.length, insert: '# final' } });
    await waitFor(() => expect(window.localStorage.getItem('hiresense:code-draft:99')).toContain('# final'));

    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Submit assessment' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledWith('/api/interviewee/assessment/99/complete'));
    expect(api.post).toHaveBeenCalledWith('/api/interviewee/assessment/99/submit-answer', expect.objectContaining({
      type: 'coding',
      code: `${savedCode}# final`,
    }));
    await waitFor(() => expect(window.localStorage.getItem('hiresense:code-draft:99')).toBeNull());
  });

  it('explains a missed start window instead of showing the lobby', async () => {
    verifyWith(verification({ can_start: false, assessment_status: 'expired' }));
    renderPage();

    expect(await screen.findByRole('heading', { name: 'Assessment unavailable' })).toBeInTheDocument();
    expect(screen.getByText(/time to start this assessment has passed/)).toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });
});

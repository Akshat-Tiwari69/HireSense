import {
  act, fireEvent, render, screen, waitFor, within,
} from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { EditorView } from '@codemirror/view';
import {
  afterEach, beforeEach, describe, expect, it, onTestFinished, vi,
} from 'vitest';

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

// The detector has its own tests; the page decides when it runs and what an
// event becomes.
const faceDetection = vi.hoisted(() => ({ status: 'idle', calls: [] }));

vi.mock('../hooks/useFaceDetection', () => ({
  useFaceDetection: (videoRef, enabled, onEvent) => {
    faceDetection.calls.push({ videoRef, enabled, onEvent });
    return faceDetection.status;
  },
}));

// A stand-in for the browser's clipboard data in a copy, cut or paste event.
const clipboardData = (text = '') => {
  const data = new Map(text ? [['text/plain', text]] : []);
  return {
    getData: (type) => data.get(type) || '',
    setData: (type, value) => data.set(type, value),
    clearData: () => data.clear(),
  };
};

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
    faceDetection.status = 'idle';
    faceDetection.calls = [];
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

  it('runs face checks only while a proctored camera is live, and records what they find', async () => {
    vi.spyOn(window.HTMLMediaElement.prototype, 'play').mockResolvedValue();
    vi.spyOn(window.HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage: vi.fn() });
    vi.spyOn(window.HTMLCanvasElement.prototype, 'toDataURL').mockReturnValue('data:image/jpeg;base64,c25hcHNob3Q=');
    proctorStream.current = { mediaStream: { id: 'camera' }, isStreaming: true };
    resumeWith(session({ is_resume: true, proctoring_enabled: true }));
    renderPage();

    const preview = await screen.findByLabelText('Your camera preview');
    Object.defineProperties(preview, { videoWidth: { value: 640 }, videoHeight: { value: 480 } });
    await waitFor(() => expect(faceDetection.calls.at(-1).enabled).toBe(true));
    expect(faceDetection.calls.at(-1).videoRef.current).toBe(preview);
    expect(screen.getByText(/face presence, tab and window focus, and copy or paste actions are monitored/)).toBeInTheDocument();

    const { onEvent } = faceDetection.calls.at(-1);
    await act(async () => onEvent({ type: 'no_face', severity: 'high', description: 'No face was visible.' }));
    await act(async () => onEvent({ type: 'face_detection_unavailable', severity: 'low', description: 'Could not start.' }));

    await waitFor(() => expect(violationPosts()).toHaveLength(2));
    expect(violationPosts()[0][1]).toEqual({
      violation_type: 'no_face',
      description: 'No face was visible.',
      severity: 'high',
      screenshot: 'data:image/jpeg;base64,c25hcHNob3Q=',
    });
    // Nothing on camera explains a detector that cannot start, so no snapshot.
    expect(violationPosts()[1][1]).toMatchObject({ violation_type: 'face_detection_unavailable', screenshot: null });
    vi.restoreAllMocks();
  });

  it('tells the candidate when face checks cannot run', async () => {
    faceDetection.status = 'unavailable';
    resumeWith(session({ is_resume: true, proctoring_enabled: true }));
    renderPage();

    expect(await screen.findByText(/Face checks are unavailable in this browser/)).toBeInTheDocument();
    // Without a live camera the detector is never switched on.
    expect(faceDetection.calls.every(({ enabled }) => enabled === false)).toBe(true);
  });

  it('records copy and paste without their text, and tells a paste from the page from one from elsewhere', async () => {
    // jsdom has no layout, and the code editor measures text after a paste.
    window.Range.prototype.getClientRects = () => Object.assign([], { item: () => null });
    onTestFinished(() => { delete window.Range.prototype.getClientRects; });
    resumeWith(codingSession());
    renderPage();

    const editor = await screen.findByRole('textbox', { name: 'Code solution' });
    const view = EditorView.findFromDOM(editor);
    act(() => {
      view.focus();
      view.dispatch({ selection: { anchor: 0, head: 3 } });
    });
    fireEvent.copy(editor, { clipboardData: clipboardData() });
    fireEvent.paste(editor, { clipboardData: clipboardData('def') });
    fireEvent.paste(editor, { clipboardData: clipboardData('print(secret_answer)') });
    // A second paste from elsewhere inside ten seconds is not recorded again.
    fireEvent.paste(editor, { clipboardData: clipboardData('another_answer = 1') });

    await waitFor(() => expect(violationPosts()).toHaveLength(3));
    expect(violationPosts().map(([, body]) => [body.severity, body.description])).toEqual([
      ['low', 'Copied text from the code editor (3 characters).'],
      ['low', 'Pasted text into the code editor (3 characters) that was copied on the assessment page.'],
      ['medium', 'Pasted text into the code editor (20 characters) that was not copied on the assessment page.'],
    ]);
    expect(violationPosts().every(([, body]) => body.violation_type === 'copy_paste' && body.screenshot === null)).toBe(true);
    expect(JSON.stringify(violationPosts())).not.toMatch(/secret_answer|another_answer/);
  });

  it('records copying from the page outside the code editor', async () => {
    resumeWith(session({ is_resume: true }));
    renderPage();

    const question = await screen.findByText('Which structure is first in, first out?');
    vi.spyOn(window, 'getSelection').mockReturnValue({ toString: () => 'first in, first out' });
    fireEvent.copy(question, { clipboardData: clipboardData() });
    vi.restoreAllMocks();

    await waitFor(() => expect(violationPosts()).toHaveLength(1));
    expect(violationPosts()[0][1]).toMatchObject({
      violation_type: 'copy_paste',
      severity: 'low',
      description: 'Copied text from the assessment page (19 characters).',
    });
  });

  it('records the window losing focus while the assessment stays visible, but not a tab switch', async () => {
    resumeWith(session({ is_resume: true }));
    renderPage();
    await screen.findByText('Which structure is first in, first out?');
    const hasFocus = vi.spyOn(document, 'hasFocus').mockReturnValue(false);

    // Switching tabs hides the page; that is recorded as tab_hidden instead.
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    fireEvent.blur(window);
    await new Promise((resolve) => { setTimeout(resolve, 300); });
    expect(violationPosts()).toEqual([]);
    visibility.mockRestore();

    fireEvent.blur(window);
    await waitFor(() => expect(violationPosts()).toHaveLength(1));
    expect(violationPosts()[0][1]).toMatchObject({ violation_type: 'focus_lost', severity: 'low', screenshot: null });

    // Focus that came back before the check is not a loss.
    hasFocus.mockReturnValue(true);
    fireEvent.blur(window);
    await new Promise((resolve) => { setTimeout(resolve, 300); });
    expect(violationPosts()).toHaveLength(1);
    hasFocus.mockRestore();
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
    expect(screen.getByText(/Restored your unsaved code/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save solution' })).toBeEnabled();
  });

  it('goes on with the code typed on another device', async () => {
    resumeWith(codingSession({
      code_drafts: [{ problem_id: 7, language: 'python', code: 'def solve(a, b):\n    return b  # elsewhere\n', age_seconds: 20 }],
    }));
    renderPage();

    const editor = await screen.findByRole('textbox', { name: 'Code solution' });
    expect(editor).toHaveTextContent('# elsewhere');
    expect(screen.getByText(/Restored your unsaved code/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save solution' })).toBeEnabled();
  });

  it('leaving an idle page does not make its code look new', async () => {
    resumeWith(codingSession());
    renderPage();
    await screen.findByRole('textbox', { name: 'Code solution' });
    const written = () => JSON.parse(window.localStorage.getItem('hiresense:code-draft:99'))?.savedAt;
    await waitFor(() => expect(written()).toBeGreaterThan(0));
    const before = written();

    vi.spyOn(Date, 'now').mockReturnValue(before + 60_000);
    window.dispatchEvent(new Event('pagehide'));

    expect(written()).toBe(before);
    Date.now.mockRestore();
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

  describe('answering', () => {
    // Moving between sections scrolls to the top, which jsdom does not implement.
    beforeEach(() => {
      vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
    });
    afterEach(() => {
      vi.restoreAllMocks();
    });

    const ANSWER_URL = '/api/interviewee/assessment/99/submit-answer';
    const COMPLETE_URL = '/api/interviewee/assessment/99/complete';
    const twoOfEach = () => session({
      is_resume: true,
      mcq_questions: [
        { id: 1, question: 'Which structure is first in, first out?', options: ['Stack', 'Queue', 'Tree', 'Graph'], category: 'data structures' },
        { id: 2, question: 'Which HTTP status means Not Found?', options: ['200', '301', '404', '500'] },
      ],
      psychometric_scenarios: [
        { id: 11, trait: 'teamwork', scenario: 'A teammate breaks the build.', options: ['Revert quietly', 'Pair on a fix', 'Report them'] },
        { id: 12, trait: 'resilience', scenario: 'Your design is rejected late.', options: ['Ask what to change', 'Argue', 'Give up'] },
      ],
    });
    // The server's answers: the session on start, then a plain success for every save.
    const serverAnswers = (data, { failAnswers = false } = {}) => {
      verifyWith(verification({ already_started: true, assessment_status: 'in_progress', sections: undefined }));
      api.post.mockImplementation((url) => {
        if (url === START_URL) return Promise.resolve({ data: { status: 'success', data } });
        if (url === ANSWER_URL && failAnswers) {
          return Promise.reject({ response: { data: { message: 'The assessment is no longer active.' } } });
        }
        return Promise.resolve({ data: { status: 'success', data: {} } });
      });
    };
    const choose = async (group, option) => {
      const radio = within(await screen.findByRole('radiogroup', { name: group })).getByRole('radio', { name: new RegExp(option) });
      fireEvent.click(radio);
      return radio;
    };

    it('saves each answer as the server expects and submits once the candidate confirms', async () => {
      serverAnswers(twoOfEach());
      renderPage();

      await choose('Answers for question 1', 'Queue');
      await waitFor(() => expect(api.post).toHaveBeenCalledWith(ANSWER_URL, {
        type: 'mcq', questionId: 1, answer: 'B', timeSpent: expect.any(Number),
      }));
      fireEvent.click(screen.getByRole('button', { name: /Next question/ }));
      await choose('Answers for question 2', '404');
      fireEvent.click(screen.getByRole('button', { name: /Continue/ }));

      await choose('Responses for scenario 1', 'Pair on a fix');
      await waitFor(() => expect(api.post).toHaveBeenCalledWith(ANSWER_URL, {
        type: 'psychometric', questionId: 11, selectedOption: 1,
      }));
      fireEvent.click(screen.getByRole('button', { name: /Next scenario/ }));
      await choose('Responses for scenario 2', 'Ask what to change');
      fireEvent.click(screen.getByRole('button', { name: /Submit assessment/ }));

      const confirm = await screen.findByRole('dialog', { name: 'Submit assessment?' });
      expect(within(confirm).getByText('Every multiple-choice and work-style item has an answer.')).toBeInTheDocument();
      fireEvent.click(within(confirm).getByRole('button', { name: 'Submit assessment' }));

      expect(await screen.findByRole('heading', { name: 'Assessment submitted' })).toBeInTheDocument();
      expect(api.post).toHaveBeenCalledWith(COMPLETE_URL);
      expect(api.post.mock.calls.filter(([url]) => url === ANSWER_URL)).toHaveLength(4);
      expect(window.sessionStorage.getItem('assessmentToken')).toBeNull();
    });

    it('warns about unanswered items before submitting', async () => {
      serverAnswers(twoOfEach());
      renderPage();

      await choose('Answers for question 1', 'Queue');
      fireEvent.click(screen.getByRole('button', { name: 'Submit' }));

      const confirm = await screen.findByRole('dialog', { name: 'Submit assessment?' });
      expect(within(confirm).getByText('You still have 3 unanswered items.')).toBeInTheDocument();
      fireEvent.click(within(confirm).getByRole('button', { name: 'Continue working' }));
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
      expect(api.post).not.toHaveBeenCalledWith(COMPLETE_URL);
    });

    it('takes back an answer the server did not save', async () => {
      serverAnswers(twoOfEach(), { failAnswers: true });
      renderPage();

      const queue = await choose('Answers for question 1', 'Queue');
      await waitFor(() => expect(api.post).toHaveBeenCalledWith(ANSWER_URL, expect.objectContaining({ questionId: 1 })));
      await waitFor(() => expect(queue).not.toBeChecked());
      expect(screen.getByText('0 of 2 answered')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: /Work style/ }));
      const pair = await choose('Responses for scenario 1', 'Pair on a fix');
      await waitFor(() => expect(pair).not.toBeChecked());
    });

    it('records a hidden tab as a proctoring event', async () => {
      serverAnswers(twoOfEach());
      renderPage();
      await screen.findByRole('radiogroup', { name: 'Answers for question 1' });

      const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
      try {
        document.dispatchEvent(new Event('visibilitychange'));
        await waitFor(() => expect(violationPosts()).toHaveLength(1));
      } finally {
        visibility.mockRestore();
      }
      expect(violationPosts()[0][1]).toEqual(expect.objectContaining({ violation_type: 'tab_hidden', severity: 'medium' }));
    });

    it('continues after the last answer when reopened, with the recorded events still counted', async () => {
      const answers = twoOfEach();
      serverAnswers({
        ...answers, is_resume: true, proctoring_enabled: true, recorded_events: 2,
        saved_mcq_answers: { [answers.mcq_questions[0].id]: 'A' },
      });
      renderPage();

      expect(await screen.findByRole('radiogroup', { name: 'Answers for question 2' })).toBeInTheDocument();
      expect(screen.getByText('Session events recorded: 2')).toBeInTheDocument();
    });

    it('submits on its own when the server says the time is up', async () => {
      serverAnswers(twoOfEach());
      renderPage();
      await screen.findByRole('radiogroup', { name: 'Answers for question 1' });

      api.get.mockResolvedValue({ data: { status: 'success', data: { remaining_seconds: 0 } } });
      document.dispatchEvent(new Event('visibilitychange'));

      expect(await screen.findByRole('heading', { name: 'Assessment submitted' })).toBeInTheDocument();
      expect(screen.getByText(/Time ran out, so your saved answers were submitted/)).toBeInTheDocument();
      expect(api.get).toHaveBeenCalledWith('/api/interviewee/assessment/99/remaining-time');
      expect(api.post).toHaveBeenCalledWith(COMPLETE_URL);
    });
  });

  it('runs the code and the examples on the server and shows what came back', async () => {
    resumeWith(codingSession());
    api.post.mockImplementation((url) => Promise.resolve({
      data: {
        status: 'success',
        data: url === '/api/interviewee/run-code'
          ? { output: '3', expected: '3', passed: true }
          : codingSession(),
      },
    }));
    renderPage();

    fireEvent.click(await screen.findByRole('button', { name: /Run code/ }));
    expect(await screen.findByText(/Returned: 3/)).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith('/api/interviewee/run-code', {
      language: 'python', code: savedCode, problem_id: 5, test_case_index: 0,
    });

    fireEvent.click(screen.getByRole('button', { name: /Run examples/ }));
    expect(await screen.findByText(/Example 1/)).toBeInTheDocument();
  });

  it('explains a missed start window instead of showing the lobby', async () => {
    verifyWith(verification({ can_start: false, assessment_status: 'expired' }));
    renderPage();

    expect(await screen.findByRole('heading', { name: 'Assessment unavailable' })).toBeInTheDocument();
    expect(screen.getByText(/time to start this assessment has passed/)).toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });
});

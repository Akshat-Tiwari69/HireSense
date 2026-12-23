import { describe, expect, it, vi } from 'vitest';

import {
  describeCameraError,
  describeRulesAcceptance,
  describeRunResult,
  describeSectionScores,
  finalizeAssessmentSubmission,
  describeTimeWarning,
  formatAssessmentTime,
  formatWaitTime,
  getCodeLanguages,
  getStarterCode,
  isRulesRequired,
  normalizeSavedMcqAnswers,
  normalizeSavedPsychometricAnswers,
  resolveCandidateStatus,
  resolveAssessmentToken,
  resumePosition,
} from './assessment';

describe('assessment utilities', () => {
  it('normalizes saved MCQ letters and indices', () => {
    expect(normalizeSavedMcqAnswers({ 1: 'A', 2: 'd', 3: 2, 4: '9' })).toEqual({
      1: 0,
      2: 3,
      3: 2,
    });
  });

  it('normalizes only valid psychometric option indices', () => {
    expect(normalizeSavedPsychometricAnswers({ 1: '2', 2: 0, 3: '-1', 4: 'nope' })).toEqual({
      1: 2,
      2: 0,
    });
  });

  it('only exposes languages backed by assigned starter code', () => {
    const problem = {
      starter_code: {
        python: 'def solve():\n    pass',
        javascript: '   ',
        function_signature: 'def ignored():',
      },
    };

    expect(getCodeLanguages(problem)).toEqual(['python']);
    expect(getStarterCode({ starter_code: { python: 'def solve():\n    pass' } }, 'python'))
      .toBe('def solve():\n    pass');
    expect(getStarterCode(problem, 'javascript')).toBe('');
  });

  it('formats remaining time without producing negative values', () => {
    expect(formatAssessmentTime(65)).toBe('01:05');
    expect(formatAssessmentTime(-10)).toBe('00:00');
  });

  it('announces the last five minutes and the last minute, once each', () => {
    expect([301, 0].map(describeTimeWarning)).toEqual(['', '']);
    expect(new Set([300, 200, 61].map(describeTimeWarning))).toEqual(new Set(['Less than 5 minutes remaining.']));
    expect(new Set([60, 1].map(describeTimeWarning))).toEqual(new Set(['Less than 1 minute remaining.']));
  });

  it('prefers a route token and stores it for the tab-scoped session', () => {
    const storage = new Map([['assessmentToken', 'stored-token']]);
    const adapter = {
      getItem: (key) => storage.get(key) || null,
      setItem: (key, value) => storage.set(key, value),
    };

    expect(resolveAssessmentToken(' route-token ', adapter)).toBe('route-token');
    expect(storage.get('assessmentToken')).toBe('route-token');
    expect(resolveAssessmentToken(undefined, adapter)).toBe('route-token');
  });

  it('derives display status from terminal candidate and active assessment states', () => {
    expect(resolveCandidateStatus('hired', 'in_progress')).toBe('Hired');
    expect(resolveCandidateStatus('rejected', 'completed')).toBe('Rejected');
    expect(resolveCandidateStatus('applied', 'scheduled')).toBe('Scheduled');
    expect(resolveCandidateStatus('pending', 'in_progress')).toBe('In Progress');
    expect(resolveCandidateStatus('under_review', 'completed')).toBe('Completed');
  });

  it('shows a missed start window as expired until it is rescheduled', () => {
    expect(resolveCandidateStatus('under_review', 'expired')).toBe('Expired');
    expect(resolveCandidateStatus('rejected', 'expired')).toBe('Rejected');
  });

  it('ignores cancelled assessments and falls back to candidate state', () => {
    expect(resolveCandidateStatus('under_review', 'cancelled')).toBe('Under Review');
    expect(resolveCandidateStatus(null, 'cancelled')).toBe('Pending');
  });

  it('still completes an automatic timeout submission when final code save fails', async () => {
    const saveCode = vi.fn().mockRejectedValue(new Error('deadline reached'));
    const complete = vi.fn().mockResolvedValue({ status: 'success' });

    const result = await finalizeAssessmentSubmission({
      automatic: true,
      shouldSaveCode: true,
      saveCode,
      complete,
    });

    expect(saveCode).toHaveBeenCalledWith({ quiet: true });
    expect(complete).toHaveBeenCalledOnce();
    expect(result.saveError).toEqual(expect.any(Error));
  });

  it('keeps manual submission retryable when final code save fails', async () => {
    const saveCode = vi.fn().mockRejectedValue(new Error('runner unavailable'));
    const complete = vi.fn();

    await expect(finalizeAssessmentSubmission({
      automatic: false,
      shouldSaveCode: true,
      saveCode,
      complete,
    })).rejects.toThrow('runner unavailable');

    expect(complete).not.toHaveBeenCalled();
  });

  it('describes the returned value separately from printed output', () => {
    expect(describeRunResult({
      output: '[0,1]', stdout: 'checking', stderr: '', expected: '[0,1]', passed: true,
    })).toBe('Returned: [0,1]\nPrinted:\nchecking\nExpected: [0,1]\nResult: Passed');
    expect(describeRunResult({ output: null, stderr: 'NameError', expected: '4', passed: false }))
      .toBe('Error:\nNameError\nExpected: 4\nResult: Not passed');
    expect(describeRunResult({})).toBe('(No output)\nExpected: —\nResult: Not passed');
  });

  it('explains a run the code runner stopped', () => {
    expect(describeRunResult({
      output: null,
      stdout: 'starting',
      message: 'Time limit exceeded (3000 ms)',
      expected: '4',
      passed: false,
    })).toBe('Printed:\nstarting\nStopped: Time limit exceeded (3000 ms)\nExpected: 4\nResult: Not passed');
  });

  it('shows section scores over everything assigned, with how much was answered', () => {
    expect(describeSectionScores({
      mcq_score: 20,
      mcq_answered: 2,
      mcq_total: 10,
      coding_score: 66.67,
      coding_tests_passed: 2,
      coding_tests_total: 3,
      coding_submitted: true,
    })).toEqual({
      mcq: { value: '20%', detail: 'Answered 2 of 10' },
      coding: { value: '67%', detail: '2 of 3 tests passed' },
    });
  });

  it('separates unsubmitted code from a section that was never assigned', () => {
    expect(describeSectionScores({
      mcq_score: 0, mcq_answered: 0, mcq_total: 10, coding_score: 0, coding_submitted: false,
    })).toEqual({
      mcq: { value: '0%', detail: 'Answered 0 of 10' },
      coding: { value: '0%', detail: 'Not submitted' },
    });
    expect(describeSectionScores({ mcq_score: null, coding_score: null, is_technical_role: false }))
      .toEqual({
        mcq: { value: '—', detail: 'Not scored' },
        coding: { value: '—', detail: 'No coding section' },
      });
    expect(describeSectionScores({ coding_score: null, is_technical_role: true }).coding)
      .toEqual({ value: '—', detail: 'Not scored' });
  });

  it('tells staff when the candidate accepted the rules, and when nothing was recorded', () => {
    expect(describeRulesAcceptance({ accepted_at: '2026-12-14T04:32:00Z', rules_version: '2026-12-14' }))
      .toMatch(/^Candidate accepted the assessment rules and monitoring on .+ \(rules version 2026-12-14\)\.$/);
    expect(describeRulesAcceptance(null)).toBe('No rules acceptance was recorded for this assessment.');
    expect(describeRulesAcceptance({ accepted_at: 'not a date' })).toBe('No rules acceptance was recorded for this assessment.');
  });

  it('gives recovery steps for each way the camera can fail', () => {
    expect(describeCameraError({ name: 'NotAllowedError' }).title).toBe('Camera access is blocked');
    expect(describeCameraError({ name: 'NotAllowedError' }).steps.join(' ')).toMatch(/address bar/);
    expect(describeCameraError({ name: 'NotFoundError' }).title).toBe('No camera was found');
    expect(describeCameraError({ name: 'NotReadableError' }).steps.join(' ')).toMatch(/video calls/);
    expect(describeCameraError({ name: 'NotSupportedError' }).title).toMatch(/browser/);
    expect(describeCameraError(new Error('odd')).title).toBe('The camera check failed');
  });

  it('formats a wait until the start window opens', () => {
    expect(formatWaitTime(45)).toBe('45 sec');
    expect(formatWaitTime(61)).toBe('2 min');
    expect(formatWaitTime(15 * 60)).toBe('15 min');
    expect(formatWaitTime(2 * 3600 + 5 * 60)).toBe('2 hr 5 min');
    expect(formatWaitTime(3600)).toBe('1 hr');
    expect(formatWaitTime(-5)).toBe('0 sec');
  });

  it('recognises a start that asks for the rules to be accepted first', () => {
    expect(isRulesRequired({ response: { data: { data: { rules_required: true } } } })).toBe(true);
    expect(isRulesRequired({ response: { status: 403, data: { message: 'Too early' } } })).toBe(false);
    expect(isRulesRequired(new Error('offline'))).toBe(false);
  });
});

describe('resumePosition', () => {
  const questions = [{ id: 1 }, { id: 2 }, { id: 3 }];
  const scenarios = [{ id: 8 }, { id: 9 }];

  it('starts a new assessment at the first question', () => {
    expect(resumePosition({ questions, scenarios })).toEqual({ section: 'knowledge', mcqQuestion: 0, workstyleQuestion: 0 });
    expect(resumePosition({}).section).toBe('knowledge');
    expect(resumePosition({ scenarios }).section).toBe('workstyle');
  });

  it('goes on after the last answer', () => {
    expect(resumePosition({ questions, scenarios, mcqAnswers: { 1: 0 } })).toMatchObject({ section: 'knowledge', mcqQuestion: 1 });
    expect(resumePosition({ questions, scenarios, mcqAnswers: { 2: 0 } })).toMatchObject({ mcqQuestion: 2 });
    // Only a skipped question is left.
    expect(resumePosition({ questions, scenarios, mcqAnswers: { 1: 0, 3: 1 } })).toMatchObject({ section: 'knowledge', mcqQuestion: 1 });
  });

  it('opens the next section once one is finished', () => {
    const mcqAnswers = { 1: 0, 2: 0, 3: 0 };
    expect(resumePosition({ questions, scenarios, mcqAnswers })).toMatchObject({ section: 'workstyle', mcqQuestion: 2 });
    expect(resumePosition({ questions, scenarios, mcqAnswers, hasCoding: true }).section).toBe('coding');
    expect(resumePosition({ questions, scenarios, mcqAnswers, hasCoding: true, codeSaved: true }).section).toBe('workstyle');
    expect(resumePosition({ questions, scenarios, mcqAnswers, hasCoding: true, codeSaved: true, codeStarted: true }).section).toBe('coding');
    expect(resumePosition({ questions, scenarios, mcqAnswers, psychometricAnswers: { 8: 1, 9: 1 } }))
      .toEqual({ section: 'workstyle', mcqQuestion: 2, workstyleQuestion: 1 });
  });
});

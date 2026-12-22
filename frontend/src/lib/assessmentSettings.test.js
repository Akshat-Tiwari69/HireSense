import { describe, expect, it } from 'vitest';

import {
  assessmentSettings,
  assessmentSettingsForm,
  assessmentSettingsPayload,
  describeAssessment,
  describeScoring,
} from './assessmentSettings';

describe('assessment settings', () => {
  it('fills the settings an older role does not have', () => {
    expect(assessmentSettings(null).duration_minutes).toBe(60);
    expect(assessmentSettings({ duration_minutes: 90 })).toEqual(expect.objectContaining({
      duration_minutes: 90, mcq_count: 10, coding: 'optional', proctoring: true,
    }));
  });

  it('sends whole numbers whatever was typed', () => {
    const form = { ...assessmentSettingsForm({ duration_minutes: 90 }), mcq_count: '05' };
    expect(form.duration_minutes).toBe('90');
    expect(assessmentSettingsPayload(form)).toEqual({ ...assessmentSettings(), duration_minutes: 90, mcq_count: 5 });
  });

  it('describes what an assessment holds', () => {
    expect(describeAssessment(assessmentSettings())).toBe('60 minutes, 10 questions, 3 scenarios, coding exercise optional');
    expect(describeAssessment(assessmentSettings({ mcq_count: 1, scenario_count: 0, proctoring: false }), true))
      .toBe('60 minutes, 1 question, a coding exercise, not proctored');
    expect(describeAssessment(assessmentSettings({ coding: 'never' }))).toBe('60 minutes, 10 questions, 3 scenarios');
  });

  it('explains only the shares that were used', () => {
    expect(describeScoring(assessmentSettings(), true)).toBe(
      'Overall is 70% technical and 30% psychometric. Technical is 60% MCQ and 40% coding. '
      + 'Hire is recommended from 70%, an interview from 50%.',
    );
    expect(describeScoring(assessmentSettings({ scenario_count: 0, hire_threshold: 85 }), false))
      .toBe('Hire is recommended from 85%, an interview from 50%.');
  });
});

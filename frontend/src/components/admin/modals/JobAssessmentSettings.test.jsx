import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { assessmentSettings, assessmentSettingsForm } from '../../../lib/assessmentSettings';
import JobAssessmentSettings from './JobAssessmentSettings';

describe('JobAssessmentSettings', () => {
  it('summarises the settings and says who a change reaches', () => {
    render(<JobAssessmentSettings settings={assessmentSettingsForm({ duration_minutes: 90 })} onChange={vi.fn()} />);

    expect(screen.getByText('90 minutes, 10 questions, 3 scenarios, coding exercise optional')).toBeInTheDocument();
    expect(screen.getByText(/already scheduled or taken keep the settings they had/i)).toBeInTheDocument();
  });

  it('changes one setting and keeps the rest', () => {
    const onChange = vi.fn();
    const settings = assessmentSettingsForm({ technical_weight: 80 });
    render(<JobAssessmentSettings settings={settings} onChange={onChange} />);

    expect(screen.getByLabelText(/technical share of the overall/i)).toHaveAccessibleDescription('Work style counts for the other 20%.');
    fireEvent.change(screen.getByLabelText('Time limit (minutes)'), { target: { value: '45' } });
    expect(onChange).toHaveBeenLastCalledWith({ ...settings, duration_minutes: '45' });
    fireEvent.click(screen.getByLabelText(/proctor the assessment/i));
    expect(onChange).toHaveBeenLastCalledWith({ ...settings, proctoring: false });
  });

  it('opens when a hidden value is refused', () => {
    render(<JobAssessmentSettings settings={assessmentSettings({ duration_minutes: 900 })} onChange={vi.fn()} />);
    const minutes = screen.getByLabelText('Time limit (minutes)');
    const details = minutes.closest('details');
    expect(details.open).toBe(false);

    fireEvent.invalid(minutes);

    expect(details.open).toBe(true);
  });
});

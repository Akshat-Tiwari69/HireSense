import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import CandidateDetailsModal from './CandidateDetailsModal';

describe('CandidateDetailsModal', () => {
  it('presents the AI recommendation as evidence, not lifecycle status', () => {
    render(
      <CandidateDetailsModal
        open
        onOpenChange={vi.fn()}
        selectedCandidate={{
          id: 7,
          name: 'Ada Candidate',
          email: 'ada@example.com',
          status: 'Applied',
          aiRecommendation: 'High Match',
          aiMatchScore: 91,
          pros: [],
          cons: [],
        }}
        assessmentDetails={null}
        decisionLoading={false}
        onDownloadResume={vi.fn()}
        onFinalDecision={vi.fn()}
      />,
    );

    expect(screen.getByText('Screening result')).toBeInTheDocument();
    expect(screen.getByText('High Match')).toBeInTheDocument();
    expect(screen.getByText(/applied/i)).toBeInTheDocument();
  });

  it('explains the score and hides the person during blind review', () => {
    render(
      <CandidateDetailsModal
        open
        onOpenChange={vi.fn()}
        selectedCandidate={{
          id: 7, name: 'Candidate #7', email: null, status: 'Applied', personHidden: true,
          aiRecommendation: 'Needs Review', aiMatchScore: 38, pros: [], cons: [],
          scoreBreakdown: {
            rule_score: 41, ai_reason: 'Little SQL evidence.', matched_skills: ['Python'],
            missing_skills: ['SQL', 'Kafka'], experience: 1, min_experience: 3, experience_gap: 2, blind: true,
          },
        }}
        assessmentDetails={null}
        decisionLoading={false}
        onDownloadResume={vi.fn()}
        onFinalDecision={vi.fn()}
      />,
    );

    expect(screen.getByText('Blind review: shown once an assessment is scheduled')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /resume/i })).toBeDisabled();
    expect(screen.getByText('SQL, Kafka')).toBeInTheDocument();
    expect(screen.getByText('1 year found, 3 years required (2 years short)')).toBeInTheDocument();
    expect(screen.getByText('Final score 38%. Little SQL evidence.')).toBeInTheDocument();
    expect(screen.getByText(/low score never rejects anyone/)).toBeInTheDocument();
  });

  it('shows progress while completed assessment evidence is loading', () => {
    render(
      <CandidateDetailsModal
        open
        onOpenChange={vi.fn()}
        selectedCandidate={{
          id: 7,
          name: 'Ada Candidate',
          email: 'ada@example.com',
          status: 'Completed',
          pros: [],
          cons: [],
        }}
        assessmentDetails={null}
        assessmentLoading
        decisionLoading={false}
        onDownloadResume={vi.fn()}
        onFinalDecision={vi.fn()}
      />,
    );

    expect(screen.getByRole('status', { name: /loading assessment evidence/i })).toBeInTheDocument();
    expect(screen.queryByText(/results are not available/i)).not.toBeInTheDocument();
  });

  it('renders the completed assessment score contract', () => {
    render(
      <CandidateDetailsModal
        open
        onOpenChange={vi.fn()}
        selectedCandidate={{
          id: 7,
          name: 'Ada Candidate',
          email: 'ada@example.com',
          status: 'Completed',
          pros: [],
          cons: [],
        }}
        assessmentDetails={{
          id: 17,
          status: 'completed',
          is_technical_role: true,
          assessment_settings: { technical_weight: 80 },
          overall_score: 80,
          technical_score: 82,
          psychometric_score: 74,
          mcq_score: 20,
          mcq_answered: 2,
          mcq_total: 10,
          coding_score: 70,
          coding_tests_passed: 7,
          coding_tests_total: 10,
          coding_submitted: true,
          automated_recommendation: 'Recommend for Hire',
          automated_rationale: 'Strong evidence across the assessment.',
          rules_acceptance: { accepted_at: '2026-12-14T04:32:00Z', rules_version: '2026-12-14' },
        }}
        assessmentLoading={false}
        decisionLoading={false}
        onDownloadResume={vi.fn()}
        onFinalDecision={vi.fn()}
      />,
    );

    expect(screen.getByRole('progressbar', { name: 'Overall' })).toHaveAttribute('aria-valuenow', '80');
    expect(screen.getByText('Strong evidence across the assessment.')).toBeInTheDocument();
    expect(screen.queryByText(/results are not available/i)).not.toBeInTheDocument();
    // Unanswered questions count against the MCQ score, as in the official result.
    expect(screen.getByText('20%')).toBeInTheDocument();
    expect(screen.getByText('Answered 2 of 10')).toBeInTheDocument();
    expect(screen.getByText('70%')).toBeInTheDocument();
    expect(screen.getByText('7 of 10 tests passed')).toBeInTheDocument();
    expect(screen.getByText(/Overall is 80% technical and 20% psychometric\. Technical is 60% MCQ/)).toBeInTheDocument();
    expect(screen.getByText(/accepted the assessment rules and monitoring on .+ \(rules version 2026-12-14\)/)).toBeInTheDocument();
  });

  it('warns beside the recommendation when integrity needs weighing, and shows the evidence', () => {
    const details = (integrity) => ({
      id: 17,
      status: 'completed',
      overall_score: 80,
      technical_score: 82,
      psychometric_score: 74,
      automated_recommendation: 'Recommend for Hire',
      automated_rationale: 'Strong evidence across the assessment.',
      started_at: '2026-12-15T10:00:00Z',
      integrity,
    });
    const candidate = { id: 7, name: 'Ada Candidate', email: 'ada@example.com', status: 'Completed', pros: [], cons: [] };
    const flagged = {
      events_total: 1,
      by_severity: { critical: 0, high: 1, medium: 0, low: 0 },
      by_type: [{ type: 'multiple_faces', count: 1, highest_severity: 'high' }],
      events: [{
        id: 3, type: 'multiple_faces', severity: 'high', description: 'Two faces on camera.',
        timestamp: '2026-12-15T10:09:00Z', screenshot_url: null,
      }],
      proctor_assigned: true,
      verdict: { verdict: 'integrity_concern', notes: 'A second person helped.', proctor_name: 'Ira Sen', recorded_at: null },
    };
    const { rerender } = render(
      <CandidateDetailsModal
        open
        onOpenChange={vi.fn()}
        selectedCandidate={candidate}
        assessmentDetails={details(flagged)}
        decisionLoading={false}
        onDownloadResume={vi.fn()}
        onFinalDecision={vi.fn()}
      />,
    );

    const warning = screen.getByText(/1 high-severity integrity event was recorded/);
    expect(warning).toHaveTextContent('The proctor raised an integrity concern.');
    expect(warning).toHaveTextContent('does not account for integrity');
    expect(screen.getByRole('heading', { name: 'Integrity' })).toBeInTheDocument();
    expect(screen.getByText('A second person helped.')).toBeInTheDocument();
    expect(screen.getByText('Two faces on camera.')).toBeInTheDocument();

    rerender(
      <CandidateDetailsModal
        open
        onOpenChange={vi.fn()}
        selectedCandidate={candidate}
        assessmentDetails={details({
          ...flagged,
          events_total: 1,
          by_severity: { critical: 0, high: 0, medium: 0, low: 1 },
          verdict: { verdict: 'clear', notes: null, proctor_name: 'Ira Sen', recorded_at: null },
        })}
        decisionLoading={false}
        onDownloadResume={vi.fn()}
        onFinalDecision={vi.fn()}
      />,
    );
    expect(screen.queryByText(/high-severity integrity event/)).not.toBeInTheDocument();
    expect(screen.getByText('Nothing in the session needs follow-up.')).toBeInTheDocument();
  });

  it("names the role and lists the person's other applications", () => {
    render(
      <CandidateDetailsModal
        open
        onOpenChange={vi.fn()}
        selectedCandidate={{
          id: 7,
          name: 'Ada Candidate',
          email: 'ada@example.com',
          status: 'Applied',
          jobTitle: 'Backend Engineer',
          otherApplications: [
            { id: 9, jobTitle: 'Data Analyst', status: 'Hired', appliedAt: '2026-11-02T06:00:00Z' },
            { id: 11, jobTitle: null, status: 'Rejected', appliedAt: null },
          ],
          pros: [],
          cons: [],
        }}
        assessmentDetails={null}
        decisionLoading={false}
        onDownloadResume={vi.fn()}
        onFinalDecision={vi.fn()}
      />,
    );

    expect(screen.getByText('Applied for', { exact: false })).toHaveTextContent('Applied for Backend Engineer');
    const others = screen.getByRole('region', { name: 'Other applications' });
    const items = within(others).getAllByRole('listitem');
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent('Data Analyst');
    expect(items[0]).toHaveTextContent(/hired/i);
    expect(items[0]).toHaveTextContent(/Applied .*2026/);
    expect(items[1]).toHaveTextContent('Role not recorded');
    expect(items[1]).toHaveTextContent(/rejected/i);
  });

  it('leaves out the other applications section for a single application', () => {
    render(
      <CandidateDetailsModal
        open
        onOpenChange={vi.fn()}
        selectedCandidate={{
          id: 7,
          name: 'Ada Candidate',
          email: 'ada@example.com',
          status: 'Applied',
          jobTitle: 'Backend Engineer',
          otherApplications: [],
          pros: [],
          cons: [],
        }}
        assessmentDetails={null}
        decisionLoading={false}
        onDownloadResume={vi.fn()}
        onFinalDecision={vi.fn()}
      />,
    );

    expect(screen.queryByRole('region', { name: 'Other applications' })).not.toBeInTheDocument();
  });

  it('asks for a rationale and a confirmation before a final decision', () => {
    const onFinalDecision = vi.fn();
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    render(
      <CandidateDetailsModal
        open
        onOpenChange={vi.fn()}
        selectedCandidate={{ id: 7, name: 'Ada Candidate', status: 'Completed', pros: [], cons: [] }}
        assessmentDetails={{ overall_score: 80 }}
        decisionLoading={false}
        onDownloadResume={vi.fn()}
        onFinalDecision={onFinalDecision}
      />,
    );
    const hire = screen.getByRole('button', { name: 'Hire candidate' });

    fireEvent.click(hire);
    expect(screen.getByRole('alert')).toHaveTextContent('Write a short rationale');
    expect(confirm).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText(/Reviewer rationale/), { target: { value: ' Clear SQL. ' } });
    fireEvent.click(hire);
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('Hire Ada Candidate?'));
    expect(onFinalDecision).not.toHaveBeenCalled();

    confirm.mockReturnValue(true);
    fireEvent.click(screen.getByRole('button', { name: 'No hire' }));
    expect(onFinalDecision).toHaveBeenCalledWith('no-hire', 'Clear SQL.', null);
    confirm.mockRestore();
  });
});

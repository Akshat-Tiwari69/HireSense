import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { Tabs } from '../../ui/tabs';
import { pagedList } from '../../../test/pagedList';
import JobPostingsTab from './JobPostingsTab';

const renderTab = (overrides = {}) => {
  const props = {
    list: pagedList([]),
    sectors: [],
    expandedJob: null,
    setExpandedJob: vi.fn(),
    deletingJob: null,
    selectedJobForCandidates: 10,
    jobCandidates: [{
      id: 99,
      candidate_id: 7,
      name: 'Ada Lovelace',
      email: 'ada@example.test',
      match_score: 92,
      skill_match_score: 95,
      experience_match_score: 88,
      ai_reasoning: 'Strong fit',
      status: 'confirmed',
      reviewed_at: '2026-07-16T10:00:00Z',
    }],
    openSector: vi.fn(),
    openCreateJob: vi.fn(),
    openEditJob: vi.fn(),
    handleDeleteJob: vi.fn(),
    fetchJobCandidates: vi.fn(),
    handleReviewCandidateMatch: vi.fn(),
    reviewingMatch: null,
    ...overrides,
  };

  render(
    <Tabs value="job-postings">
      <JobPostingsTab {...props} />
    </Tabs>,
  );
  return props;
};

describe('JobPostingsTab candidate review', () => {
  it('shows the stored review state and sends decisions with canonical ids', () => {
    const props = renderTab();

    expect(screen.getByText('confirmed')).toBeInTheDocument();
    expect(screen.getByText(/Reviewed/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Reject Ada Lovelace match' }));

    expect(props.handleReviewCandidateMatch).toHaveBeenCalledWith(7, 10, 'rejected');
  });

  it("says whether each person applied for this role or another one", () => {
    renderTab({
      jobCandidates: [
        {
          id: 1, candidate_id: 7, name: 'Own Applicant', email: 'own@example.test',
          match_score: 90, skill_match_score: 90, experience_match_score: 90,
          status: 'auto_matched', applied_job_id: 10, applied_job_title: 'Backend Engineer',
          job_application_id: 7,
        },
        {
          id: 2, candidate_id: 8, name: 'Other Applicant', email: 'other@example.test',
          match_score: 80, skill_match_score: 80, experience_match_score: 80,
          status: 'auto_matched', applied_job_id: 12, applied_job_title: 'Data Analyst',
          job_application_id: null,
        },
        {
          id: 3, candidate_id: 9, name: 'Added Applicant', email: 'added@example.test',
          match_score: 70, skill_match_score: 70, experience_match_score: 70,
          status: 'confirmed', applied_job_id: 12, applied_job_title: 'Data Analyst',
          job_application_id: 31,
        },
      ],
    });

    const rows = screen.getAllByRole('row');
    const rowFor = (name) => rows.find((row) => row.textContent.includes(name));
    expect(rowFor('Own Applicant')).toHaveTextContent('Applied for this role');
    expect(rowFor('Own Applicant')).not.toHaveTextContent("In this role's pipeline");
    expect(rowFor('Other Applicant')).toHaveTextContent('Applied for Data Analyst');
    expect(rowFor('Other Applicant')).not.toHaveTextContent("In this role's pipeline");
    expect(rowFor('Added Applicant')).toHaveTextContent('Applied for Data Analyst');
    expect(rowFor('Added Applicant')).toHaveTextContent("In this role's pipeline");
  });
});

describe('JobPostingsTab scope', () => {
  const sectors = [{ id: 2, name: 'Engineering' }, { id: 3, name: 'Sales' }];
  const jobPostings = [{ id: 10, title: 'Backend Engineer', status: 'paused', sector_name: 'Engineering' }];

  it('lets admins add sectors and create roles', () => {
    const props = renderTab({ sectors, list: pagedList(jobPostings), selectedJobForCandidates: null });

    expect(screen.getByText('Open roles')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Add sector' }));
    fireEvent.click(screen.getByRole('button', { name: 'Create role' }));

    expect(props.openSector).toHaveBeenLastCalledWith();
    fireEvent.click(screen.getByRole('button', { name: /^Edit sector\s*Sales/ }));
    expect(props.openSector).toHaveBeenLastCalledWith(sectors[1]);
    expect(props.openCreateJob).toHaveBeenCalledTimes(1);
  });

  it("shows sector staff only their sector's roles, without sector tools", () => {
    const props = renderTab({
      sectors,
      list: pagedList(jobPostings),
      sectorName: 'Engineering',
      openSector: undefined,
      selectedJobForCandidates: null,
    });

    expect(screen.getByText('Roles in Engineering')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add sector' })).not.toBeInTheDocument();
    expect(screen.queryByText('Sales')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Edit Backend Engineer' }));
    fireEvent.click(screen.getByRole('button', { name: 'View matches for Backend Engineer' }));

    expect(props.openEditJob).toHaveBeenCalledWith(jobPostings[0]);
    expect(props.fetchJobCandidates).toHaveBeenCalledWith(10);
  });

  it('names the role whose matches are shown', () => {
    renderTab({ list: pagedList(jobPostings), selectedJobTitle: 'Backend Engineer' });

    expect(screen.getByRole('region', { name: 'Matched candidates' })).toHaveTextContent('Results for Backend Engineer.');
  });
});

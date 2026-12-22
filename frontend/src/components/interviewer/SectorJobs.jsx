import { useEffect, useRef, useState } from 'react';

import useJobPostings from '../../hooks/useJobPostings';
import { api } from '../../services/api';
import JobModal from '../admin/modals/JobModal';
import JobPostingsTab from '../admin/tabs/JobPostingsTab';

/**
 * The roles of a recruiter's or sector admin's own sector, with the people
 * matched to each. It renders the "job-postings" tab of the surrounding Tabs.
 * The server limits every list and change to the sector in the session, so
 * this only hides what the role cannot do: sectors and AI writing help.
 */
const SectorJobs = ({ sectorId, active, refreshKey = 0, toast, onApplicationCreated }) => {
  const jobs = useJobPostings({ toast, sectorScoped: true, active, onApplicationCreated });
  const { fetchJobPostings } = jobs;
  const refreshed = useRef(refreshKey);
  const [sectorName, setSectorName] = useState('');

  // The list loads when its tab opens, and here when the workspace is refreshed.
  useEffect(() => {
    if (refreshed.current === refreshKey) return;
    refreshed.current = refreshKey;
    if (active) fetchJobPostings();
  }, [active, fetchJobPostings, refreshKey]);

  useEffect(() => {
    let current = true;
    api.get('/api/jobs/sectors')
      .then((res) => {
        const sector = (res?.data?.data || []).find((item) => item.id === sectorId);
        if (current && sector) setSectorName(sector.name);
      })
      .catch(() => {});
    return () => {
      current = false;
    };
  }, [sectorId]);

  return (
    <>
      <JobPostingsTab
        list={jobs.jobList}
        sectorName={sectorName || 'your sector'}
        expandedJob={jobs.expandedJob}
        setExpandedJob={jobs.setExpandedJob}
        deletingJob={jobs.deletingJob}
        selectedJobForCandidates={jobs.selectedJobForCandidates}
        selectedJobTitle={jobs.selectedJobTitle}
        jobCandidates={jobs.jobCandidates}
        openCreateJob={jobs.openCreateJob}
        openEditJob={jobs.openEditJob}
        handleDeleteJob={jobs.handleDeleteJob}
        fetchJobCandidates={jobs.fetchJobCandidates}
        handleReviewCandidateMatch={jobs.handleReviewCandidateMatch}
        reviewingMatch={jobs.reviewingMatch}
      />
      <JobModal
        jobModalOpen={jobs.jobModalOpen}
        setJobModalOpen={jobs.setJobModalOpen}
        editingJob={jobs.editingJob}
        jobForm={jobs.jobForm}
        setJobForm={jobs.setJobForm}
        savingJob={jobs.savingJob}
        enhancingJob={jobs.enhancingJob}
        setEnhancingJob={jobs.setEnhancingJob}
        handleSaveJob={jobs.handleSaveJob}
        canRefine={false}
        fixedSectorName={sectorName || 'Your sector'}
      />
    </>
  );
};

export default SectorJobs;

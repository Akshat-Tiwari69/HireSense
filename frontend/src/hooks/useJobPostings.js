import { useCallback, useRef, useState } from 'react';

import { assessmentSettingsForm, assessmentSettingsPayload } from '../lib/assessmentSettings';
import { isoToLocalInputValue, localInputValueToIso } from '../lib/datetime';
import { api } from '../services/api';
import usePagedList from './usePagedList';

const EMPTY_JOB_FORM = Object.freeze({
  title: '',
  description: '',
  required_skills: '',
  preferred_skills: '',
  min_experience: 0,
  max_experience: '',
  department: '',
  work_mode: 'On-Site',
  sector_id: '',
  status: 'active',
  employment_type: 'full-time',
  experience_level: 'mid',
  salary_range: '',
  closes_at: '',
  role_complexity_level: 'intermediate',
  blind_review: false,
  assessment_settings: assessmentSettingsForm(),
});

const formFromJob = (job) => ({
  title: job.title || '',
  description: job.description || '',
  required_skills: job.required_skills || '',
  preferred_skills: job.preferred_skills || '',
  min_experience: job.min_experience || 0,
  max_experience: job.max_experience || '',
  department: job.department || '',
  work_mode: job.work_mode || 'On-Site',
  sector_id: job.sector_id ? String(job.sector_id) : '',
  status: job.status || 'active',
  employment_type: job.employment_type || 'full-time',
  experience_level: job.experience_level || 'mid',
  salary_range: job.salary_range || '',
  // The form shows local time; the API stores the instant.
  closes_at: isoToLocalInputValue(job.closes_at),
  role_complexity_level: job.role_complexity_level || 'intermediate',
  blind_review: Boolean(job.blind_review),
  assessment_settings: assessmentSettingsForm(job.assessment_settings),
});

// What the API receives for the form. Staff limited to one sector send no
// sector: the server files their roles under their own and keeps it on edits.
export const jobPayload = (form, { sectorScoped = false } = {}) => {
  const { sector_id: sectorId, ...fields } = form;
  const payload = {
    ...fields,
    min_experience: parseInt(form.min_experience, 10) || 0,
    max_experience: form.max_experience ? parseInt(form.max_experience, 10) : null,
    closes_at: localInputValueToIso(form.closes_at),
    assessment_settings: assessmentSettingsPayload(form.assessment_settings),
  };
  if (!sectorScoped) {
    payload.sector_id = sectorId && sectorId !== 'none' ? parseInt(sectorId, 10) : null;
  }
  return payload;
};

const NO_FILTERS = { status: 'all' };

const errorMessage = (error, fallback) => error?.response?.data?.message || fallback;

/**
 * Job postings, the role form, and the candidates matched to each role. The
 * admin workspace uses it for every sector; recruiters and sector admins for
 * their own, which the server enforces on every request. The list loads while
 * `active`, that is while its tab is open.
 */
const useJobPostings = ({ toast, sectorScoped = false, active = true, onApplicationCreated } = {}) => {
  const jobList = usePagedList('/api/jobs/postings', {
    filters: NO_FILTERS,
    enabled: active,
    onError: (err) => toast({ variant: 'destructive', title: 'Error', description: errorMessage(err, 'Failed to load job postings') }),
  });
  const { reload: fetchJobPostings, rows: jobPostings } = jobList;
  const [jobModalOpen, setJobModalOpen] = useState(false);
  const [jobForm, setJobForm] = useState(EMPTY_JOB_FORM);
  const [editingJob, setEditingJob] = useState(null);
  const [savingJob, setSavingJob] = useState(false);
  const [deletingJob, setDeletingJob] = useState(null);
  const [enhancingJob, setEnhancingJob] = useState(false);
  const [expandedJob, setExpandedJob] = useState(null);
  const [jobCandidates, setJobCandidates] = useState([]);
  const [selectedJobForCandidates, setSelectedJobForCandidates] = useState(null);
  const [selectedJobTitle, setSelectedJobTitle] = useState(null);
  const [reviewingMatch, setReviewingMatch] = useState(null);
  const applicationCreated = useRef(onApplicationCreated);
  applicationCreated.current = onApplicationCreated;

  const openCreateJob = useCallback(() => {
    setEditingJob(null);
    setJobForm(EMPTY_JOB_FORM);
    setJobModalOpen(true);
  }, []);

  const openEditJob = useCallback((job) => {
    setEditingJob(job);
    setJobForm(formFromJob(job));
    setJobModalOpen(true);
  }, []);

  const handleSaveJob = async () => {
    if (!jobForm.required_skills || !jobForm.required_skills.trim()) {
      toast({ variant: 'destructive', title: 'Validation Error', description: 'Required skills must be specified for the job posting' });
      return;
    }
    setSavingJob(true);
    try {
      const payload = jobPayload(jobForm, { sectorScoped });
      if (editingJob) {
        await api.put(`/api/jobs/postings/${editingJob.id}`, payload);
        toast({ title: 'Success', description: 'Job posting updated successfully' });
      } else {
        await api.post('/api/jobs/postings', payload);
        toast({ title: 'Success', description: 'Job posting created successfully' });
      }
      setJobModalOpen(false);
      setEditingJob(null);
      setJobForm(EMPTY_JOB_FORM);
      fetchJobPostings();
    } catch (err) {
      toast({ variant: 'destructive', title: 'Error', description: errorMessage(err, 'Failed to save job') });
    } finally {
      setSavingJob(false);
    }
  };

  const handleDeleteJob = async (jobId) => {
    if (!window.confirm('Remove this job posting? Jobs with hiring history will be closed and preserved.')) return;
    setDeletingJob(jobId);
    try {
      const response = await api.delete(`/api/jobs/postings/${jobId}`);
      toast({
        title: response.data?.data?.action === 'archived' ? 'Job closed' : 'Job removed',
        description: response.data?.message || 'Job posting updated',
      });
      fetchJobPostings();
    } catch (err) {
      toast({ variant: 'destructive', title: 'Unable to remove job', description: errorMessage(err, 'Please try again.') });
    } finally {
      setDeletingJob(null);
    }
  };

  const fetchJobCandidates = async (jobId) => {
    try {
      setSelectedJobForCandidates(jobId);
      // Kept from here on: the role may leave the page of the list that is shown.
      const title = jobPostings.find((job) => job.id === jobId)?.title;
      if (title) setSelectedJobTitle(title);
      const res = await api.get(`/api/jobs/postings/${jobId}/candidates`);
      setJobCandidates(res.data.data || []);
    } catch (err) {
      setJobCandidates([]);
      toast({ variant: 'destructive', title: 'Error', description: errorMessage(err, 'Failed to load matched candidates') });
    }
  };

  const handleReviewCandidateMatch = async (candidateId, jobId, status) => {
    setReviewingMatch(`${candidateId}:${jobId}`);
    try {
      const res = await api.patch(`/api/jobs/matches/${candidateId}/${jobId}`, { status });
      toast({ title: 'Match reviewed', description: res.data?.message || `Candidate match ${status}.` });
      await fetchJobCandidates(jobId);
      if (res.data?.data?.application_created) applicationCreated.current?.();
    } catch (err) {
      toast({
        variant: 'destructive',
        title: 'Review failed',
        description: errorMessage(err, 'Could not save the match decision'),
      });
    } finally {
      setReviewingMatch(null);
    }
  };

  return {
    jobList,
    fetchJobPostings,
    jobModalOpen,
    setJobModalOpen,
    jobForm,
    setJobForm,
    editingJob,
    savingJob,
    enhancingJob,
    setEnhancingJob,
    deletingJob,
    expandedJob,
    setExpandedJob,
    jobCandidates,
    selectedJobForCandidates,
    selectedJobTitle,
    reviewingMatch,
    openCreateJob,
    openEditJob,
    handleSaveJob,
    handleDeleteJob,
    fetchJobCandidates,
    handleReviewCandidateMatch,
  };
};

export default useJobPostings;

import { useState, useEffect, useCallback, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import { Tabs, TabsList, TabsTrigger } from '../components/ui/tabs';
import {
  Users, Shield, UserPlus, BarChart3, Mail, Briefcase,
  AlertTriangle, Upload, BookOpen, ListChecks,
} from 'lucide-react';
import { useToast } from '../hooks/use-toast';
import useJobPostings from '../hooks/useJobPostings';
import usePagedList, { useUrlTab } from '../hooks/usePagedList';
import { useVisibleRefresh } from '../hooks/useVisibleRefresh';
import { fetchAllPages } from '../lib/fetchAllPages';
import { runTask } from '../lib/tasks';
import { api } from '../services/api';
import LoadingScreen from '../components/common/LoadingScreen';
import { useAuth } from '../contexts/AuthContext';
import WorkspaceShell from '../components/workspace/WorkspaceShell';
import MetricCard from '../components/workspace/MetricCard';

// Tab components
import UsersTab from '../components/admin/tabs/UsersTab';
import CandidatesTab from '../components/admin/tabs/CandidatesTab';
import AbsenceTab from '../components/admin/tabs/AbsenceTab';
import EmailLogsTab from '../components/admin/tabs/EmailLogsTab';
import JobPostingsTab from '../components/admin/tabs/JobPostingsTab';
import BulkUploadTab from '../components/admin/tabs/BulkUploadTab';
import QuestionBankTab from '../components/admin/tabs/QuestionBankTab';
import QuestionBankDialog from '../components/admin/modals/QuestionBankDialog';
import AnalyticsTab from '../components/admin/tabs/AnalyticsTab';
import AuditLogTab from '../components/admin/tabs/AuditLogTab';
import TasksTab from '../components/admin/tabs/TasksTab';

// Modal components
import UserModal from '../components/admin/modals/UserModal';
import CandidateModal from '../components/admin/modals/CandidateModal';
import CandidatePrivacyDialog from '../components/admin/modals/CandidatePrivacyDialog';
import JobModal from '../components/admin/modals/JobModal';
import SectorModal from '../components/admin/modals/SectorModal';

// Resumes are screened in the background; while any is, the list refreshes this often.
const SCREENING_REFRESH_MS = 15000;

const TABS = [
  'users', 'candidates', 'absence-details', 'email-logs', 'job-postings', 'bulk-upload',
  'question-bank', 'analytics', 'tasks', 'audit-log',
];
const CANDIDATE_FILTERS = { status: 'all' };
const EMAIL_FILTERS = { status: 'all' };

const AdminDashboardPage = () => {
  const navigate = useNavigate();
  const { toast } = useToast();
  const { signOut, user } = useAuth();

  const [tab, setTab] = useUrlTab('tab', TABS);

  const handleLoadError = useCallback((fallback) => (err) => {
    if (err?.response?.status === 403) {
      toast({ variant: 'destructive', title: 'Access Denied', description: 'Admin role required' });
      navigate('/dashboard');
    } else {
      toast({ variant: 'destructive', title: 'Error', description: err?.response?.data?.message || fallback });
    }
  }, [navigate, toast]);

  // Each tab loads one page of its own list, and only while it is open.
  const userList = usePagedList('/api/admin/users', {
    enabled: tab === 'users', onError: handleLoadError('Failed to load staff accounts'),
  });
  const candidateList = usePagedList('/api/admin/candidates', {
    enabled: tab === 'candidates', filters: CANDIDATE_FILTERS, onError: handleLoadError('Failed to load candidates'),
  });
  const absenceList = usePagedList('/api/admin/absence-of-details', {
    enabled: tab === 'absence-details', onError: handleLoadError('Missing-detail records could not be retrieved.'),
  });
  const emailList = usePagedList('/api/admin/email-logs', {
    enabled: tab === 'email-logs', filters: EMAIL_FILTERS, onError: handleLoadError('Failed to load email logs'),
  });
  const questionBankList = usePagedList('/api/admin/question-bank', {
    enabled: tab === 'question-bank', onError: handleLoadError('Failed to load question banks'),
  });
  // Roles and their matches; a confirmed match can add an application.
  const refreshOverviewRef = useRef(null);
  const jobs = useJobPostings({
    toast,
    active: tab === 'job-postings',
    onApplicationCreated: () => refreshOverviewRef.current?.(),
  });
  const listsByTab = {
    users: userList,
    candidates: candidateList,
    'absence-details': absenceList,
    'email-logs': emailList,
    'job-postings': jobs.jobList,
    'question-bank': questionBankList,
  };
  // Every open role, for the lists to choose from in an import or a question bank.
  const [openRoles, setOpenRoles] = useState([]);

  const [dbStats, setDbStats] = useState(null);
  const [sectors, setSectors] = useState([]);
  const [sectorModalOpen, setSectorModalOpen] = useState(false);
  const [editingSector, setEditingSector] = useState(null);
  const [sectorForm, setSectorForm] = useState({ name: '', description: '', email_alias: '' });
  const [matchingCandidate, setMatchingCandidate] = useState(null);
  const [analytics, setAnalytics] = useState({ candidates: {}, assessments: {} });
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);

  // Modals
  const [userModalOpen, setUserModalOpen] = useState(false);
  const [editingUser, setEditingUser] = useState(null);
  const [userForm, setUserForm] = useState({ name: '', email: '', password: '', role: 'interviewer', sector_id: '' });

  const [candidateModalOpen, setCandidateModalOpen] = useState(false);
  const [editingCandidate, setEditingCandidate] = useState(null);
  const [candidateForm, setCandidateForm] = useState({ name: '', email: '', phone: '', status: 'applied', match_score: 0 });

  // Button loading states
  const [savingUser, setSavingUser] = useState(false);
  const [deletingUser, setDeletingUser] = useState(null);
  const [savingCandidate, setSavingCandidate] = useState(false);
  const [deletingCandidate, setDeletingCandidate] = useState(null);
  const [privacyCandidate, setPrivacyCandidate] = useState(null);
  const [resettingStatus, setResettingStatus] = useState(null);
  const [enhancingSector, setEnhancingSector] = useState(false);

  // Bulk Upload State
  const [bulkFile, setBulkFile] = useState(null);
  const [bulkJobId, setBulkJobId] = useState('');
  const [bulkUploading, setBulkUploading] = useState(false);
  const [bulkTask, setBulkTask] = useState(null);

  // Absence of Details State
  const [absenceEditing, setAbsenceEditing] = useState(null);
  const [absenceForm, setAbsenceForm] = useState({ name: '', email: '', phone: '' });
  const [absenceSaving, setAbsenceSaving] = useState(false);

  // Question Bank State
  const [qbUploading, setQbUploading] = useState(false);
  const [qbFile, setQbFile] = useState(null);
  const [qbDescription, setQbDescription] = useState('');
  const [qbTags, setQbTags] = useState('');
  const [qbReviewId, setQbReviewId] = useState(null);

  // The counts above the tabs, and the sectors the forms offer.
  const loadOverview = useCallback(async ({ silent = false } = {}) => {
    try {
      const [statsRes, sectorsRes] = await Promise.all([
        api.get('/api/admin/db/stats'),
        api.get('/api/jobs/sectors').catch(() => null),
      ]);
      setDbStats(statsRes.data.data || {});
      if (sectorsRes) setSectors(sectorsRes.data.data || []);
    } catch (err) {
      if (!silent) handleLoadError('Failed to load admin data')(err);
    } finally {
      setLoading(false);
    }
  }, [handleLoadError]);
  refreshOverviewRef.current = loadOverview;

  useEffect(() => {
    loadOverview();
  }, [loadOverview]);

  // Other people change these too: the counts, and the open list without a spinner.
  useVisibleRefresh(() => Promise.all([
    loadOverview({ silent: true }),
    listsByTab[tab]?.reload({ silent: true }),
  ]));

  // After a change: the counts, and the open list without a spinner.
  const refreshRecords = () => Promise.all([loadOverview(), listsByTab[tab]?.reload({ silent: true })]);

  const fetchAnalytics = useCallback(async () => {
    try {
      const res = await api.get('/api/admin/analytics');
      setAnalytics(res.data.data || { candidates: {}, assessments: {} });
    } catch {
      toast({ variant: 'destructive', title: 'Error', description: 'Failed to load analytics' });
    }
  }, [toast]);

  const fetchOpenRoles = useCallback(async () => {
    try {
      setOpenRoles(await fetchAllPages('/api/jobs/postings', { status: 'active' }));
    } catch {
      toast({ variant: 'destructive', title: 'Error', description: 'Failed to load the open roles' });
    }
  }, [toast]);

  useEffect(() => {
    if (tab === 'analytics') fetchAnalytics();
    if (tab === 'bulk-upload' || tab === 'question-bank') fetchOpenRoles();
  }, [fetchAnalytics, fetchOpenRoles, tab]);

  const refreshWorkspace = async () => {
    setRefreshing(true);
    await Promise.all([
      loadOverview(),
      listsByTab[tab]?.reload(),
      tab === 'analytics' ? fetchAnalytics() : null,
      tab === 'bulk-upload' || tab === 'question-bank' ? fetchOpenRoles() : null,
    ]);
    setRefreshing(false);
  };

  const handleLogout = () => {
    signOut();
    navigate('/login');
  };

  // User Management
  const handleSaveUser = async () => {
    setSavingUser(true);
    try {
      if (editingUser) {
        await api.put(`/api/admin/users/${editingUser.id}`, userForm);
        toast({ title: 'Success', description: 'User updated successfully' });
      } else {
        await api.post('/api/admin/users', userForm);
        toast({ title: 'Success', description: 'User created successfully' });
      }
      setUserModalOpen(false);
      setEditingUser(null);
      setUserForm({ name: '', email: '', password: '', role: 'interviewer', sector_id: '' });
      refreshRecords();
    } catch (err) {
      toast({ variant: 'destructive', title: 'Error', description: err?.response?.data?.message || 'Failed to save user' });
    } finally {
      setSavingUser(false);
    }
  };

  const handleDeleteUser = async (userId) => {
    if (!confirm('Are you sure you want to delete this user?')) return;
    setDeletingUser(userId);
    try {
      await api.delete(`/api/admin/users/${userId}`);
      toast({ title: 'Success', description: 'User deleted successfully' });
      refreshRecords();
    } catch (err) {
      toast({ variant: 'destructive', title: 'Error', description: err?.response?.data?.message || 'Failed to delete user' });
    } finally {
      setDeletingUser(null);
    }
  };

  const openEditUser = (user) => {
    setEditingUser(user);
    setUserForm({ name: user.name, email: user.email, password: '', role: user.role, sector_id: user.sector_id || '' });
    setUserModalOpen(true);
  };

  // Candidate Management
  const handleSaveCandidate = async () => {
    setSavingCandidate(true);
    try {
      await api.put(`/api/admin/candidates/${editingCandidate.id}`, candidateForm);
      toast({ title: 'Success', description: 'Candidate updated successfully' });
      setCandidateModalOpen(false);
      setEditingCandidate(null);
      refreshRecords();
    } catch (err) {
      toast({ variant: 'destructive', title: 'Error', description: err?.response?.data?.message || 'Failed to save candidate' });
    } finally {
      setSavingCandidate(false);
    }
  };

  const handleDeleteCandidate = async (candidateId) => {
    if (!confirm('Are you sure you want to delete this candidate? This will also delete all their assessments.')) return;
    setDeletingCandidate(candidateId);
    try {
      await api.delete(`/api/admin/candidates/${candidateId}`);
      toast({ title: 'Success', description: 'Candidate deleted successfully' });
      refreshRecords();
    } catch (err) {
      toast({ variant: 'destructive', title: 'Error', description: err?.response?.data?.message || 'Failed to delete candidate' });
    } finally {
      setDeletingCandidate(null);
    }
  };

  const handleResetCandidateStatus = async (candidateId) => {
    if (!confirm('Reset this candidate status to Applied?')) return;
    setResettingStatus(candidateId);
    try {
      await api.post(`/api/admin/reset-candidate-status/${candidateId}`);
      toast({ title: 'Success', description: 'Candidate status reset to Applied' });
      refreshRecords();
    } catch (err) {
      toast({ variant: 'destructive', title: 'Error', description: err?.response?.data?.message || 'Failed to reset status' });
    } finally {
      setResettingStatus(null);
    }
  };

  const openEditCandidate = (candidate) => {
    setEditingCandidate(candidate);
    setCandidateForm({
      name: candidate.name,
      email: candidate.email,
      phone: candidate.phone || '',
      status: candidate.status || 'applied',
      match_score: candidate.match_score || 0
    });
    setCandidateModalOpen(true);
  };

  // ── Absence of Details Handlers ──
  const startEditAbsence = (candidate) => {
    setAbsenceEditing(candidate.id);
    setAbsenceForm({ name: candidate.name || '', email: candidate.email || '', phone: candidate.phone || '' });
  };

  const cancelEditAbsence = () => {
    setAbsenceEditing(null);
    setAbsenceForm({ name: '', email: '', phone: '' });
  };

  const saveAbsenceDetails = async (candidateId) => {
    if (!absenceForm.name?.trim() || !absenceForm.email?.trim()) {
      toast({ variant: 'destructive', title: 'Name and Email are required' });
      return;
    }
    setAbsenceSaving(true);
    try {
      await api.put(`/api/admin/candidates/${candidateId}`, {
        name: absenceForm.name.trim(),
        email: absenceForm.email.trim(),
        phone: absenceForm.phone?.trim() || '',
        status: 'applied'
      });
      toast({ title: 'Candidate updated', description: 'Status changed to Applied' });
      setAbsenceEditing(null);
      refreshRecords();
    } catch (err) {
      toast({ variant: 'destructive', title: 'Update failed', description: err?.response?.data?.message || 'Error' });
    } finally {
      setAbsenceSaving(false);
    }
  };

  // ── Question Bank Functions ──
  const handleQbUpload = async () => {
    if (!qbFile) {
      toast({ variant: 'destructive', title: 'No file', description: 'Please select a PDF or DOCX file' });
      return;
    }
    setQbUploading(true);
    try {
      const formData = new FormData();
      formData.append('file', qbFile);
      formData.append('description', qbDescription);
      formData.append('tags', qbTags);
      // The server reads the file as a background task; wait for the stored bank.
      const bank = await runTask(() => api.post('/api/admin/question-bank/upload', formData, {
        headers: { 'Content-Type': 'multipart/form-data' }
      }), { timeoutMs: 10 * 60 * 1000 });
      toast({
        title: 'Question bank added',
        description: `${bank.questions_count} ${bank.questions_count === 1 ? 'question' : 'questions'} from ${bank.filename || 'the file'}. Review them before assessments use them.`,
      });
      setQbFile(null);
      setQbDescription('');
      setQbTags('');
      setQbReviewId(bank.id);
      questionBankList.reload({ silent: true });
    } catch (err) {
      const msg = err?.response?.data?.message || (err?.name === 'TaskError' ? err.message : 'Upload failed');
      toast({ variant: 'destructive', title: 'Upload Error', description: msg });
    } finally {
      setQbUploading(false);
    }
  };

  const handleQbDelete = async (id) => {
    if (!window.confirm('Permanently delete this question bank?')) return;
    try {
      await api.delete(`/api/admin/question-bank/${id}`);
      questionBankList.reload({ silent: true });
      toast({ title: 'Deleted', description: 'Question bank removed' });
    } catch {
      toast({ variant: 'destructive', title: 'Error', description: 'Failed to delete' });
    }
  };

  const handleQbToggle = async (id) => {
    try {
      const res = await api.patch(`/api/admin/question-bank/${id}/toggle`);
      questionBankList.setRows(prev => prev.map(q => q.id === id ? { ...q, is_active: res.data.is_active } : q));
    } catch (err) {
      toast({ variant: 'destructive', title: 'Error', description: err.response?.data?.message || 'Failed to toggle status' });
    }
  };

  const fetchSectors = async () => {
    try {
      const res = await api.get('/api/jobs/sectors');
      setSectors(res.data.data || []);
    } catch {
      toast({ variant: 'destructive', title: 'Error', description: 'Failed to load sectors' });
    }
  };

  // Opens the form for a new sector, or filled in with the one to change.
  const openSector = (sector = null) => {
    setEditingSector(sector);
    setSectorForm({
      name: sector?.name || '',
      description: sector?.description || '',
      email_alias: sector?.email_alias || '',
    });
    setSectorModalOpen(true);
  };

  const handleSaveSector = async () => {
    try {
      if (editingSector) await api.put(`/api/jobs/sectors/${editingSector.id}`, sectorForm);
      else await api.post('/api/jobs/sectors', sectorForm);
      toast({ title: 'Success', description: editingSector ? 'Sector saved' : 'Sector created successfully' });
      setSectorModalOpen(false);
      fetchSectors();
    } catch (err) {
      toast({ variant: 'destructive', title: 'Error', description: err?.response?.data?.message || 'Failed to save the sector' });
    }
  };

  const handleDeleteSector = async () => {
    if (!window.confirm(`Delete the sector ${editingSector.name}? This cannot be undone.`)) return;
    try {
      await api.delete(`/api/jobs/sectors/${editingSector.id}`);
      toast({ title: 'Success', description: 'Sector deleted' });
      setSectorModalOpen(false);
      fetchSectors();
    } catch (err) {
      toast({ variant: 'destructive', title: 'Not deleted', description: err?.response?.data?.message || 'Failed to delete the sector' });
    }
  };

  const screeningPending = tab === 'candidates'
    && candidateList.rows.some((candidate) => candidate.analysis_status === 'pending');
  const { reload: reloadCandidates } = candidateList;
  useEffect(() => {
    if (!screeningPending) return undefined;
    const timer = window.setInterval(() => reloadCandidates({ silent: true }), SCREENING_REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [reloadCandidates, screeningPending]);

  const handleMatchCandidate = async (candidateId) => {
    setMatchingCandidate(candidateId);
    try {
      // Matching runs as a background task; wait for its suggestions.
      const result = await runTask(() => api.post('/api/jobs/match-candidate', { candidate_id: candidateId }));
      const matches = result.matches || [];
      const best = matches[0];
      toast({
        title: 'AI Matching Complete',
        description: best
          ? `${matches.length} suggested ${matches.length === 1 ? 'role' : 'roles'}. Best: ${best.job_title} (${best.match_score}%). Review them on the Roles tab.`
          : 'No open role is a close match.',
      });
      refreshRecords();
    } catch (err) {
      const message = err?.response?.data?.message || (err?.name === 'TaskError' ? err.message : 'Could not match candidate');
      toast({ variant: 'destructive', title: 'Matching Failed', description: message });
    } finally {
      setMatchingCandidate(null);
    }
  };

  if (loading) {
    return <LoadingScreen message="Loading Admin Dashboard" />;
  }

  return (
    <WorkspaceShell
      role="admin"
      title="Hiring operations"
      description="Manage staff access, applicants, open roles, assessment content, and the system audit trail."
      user={user}
      onRefresh={refreshWorkspace}
      refreshing={refreshing}
      onSignOut={handleLogout}
    >
        <div className="mb-6 grid gap-4 sm:grid-cols-3">
          <MetricCard label="Staff accounts" value={dbStats?.total_users || 0} hint="All authorized users" icon={Users} />
          <MetricCard
            label="Applications"
            value={dbStats?.total_candidates || 0}
            hint={`From ${dbStats?.total_people || 0} ${dbStats?.total_people === 1 ? 'person' : 'people'}`}
            icon={UserPlus}
            tone="success"
          />
          <MetricCard label="Assessments" value={dbStats?.total_assessments || 0} hint="Created assessment sessions" icon={BarChart3} tone="neutral" />
        </div>

        {/* Main Tabs */}
        <Tabs value={tab} onValueChange={setTab} className="space-y-5">
          <TabsList className="w-full justify-start" aria-label="Admin workspace sections">
            <TabsTrigger value="users">
              <Users className="mr-2 h-4 w-4" />
              Staff
            </TabsTrigger>
            <TabsTrigger value="candidates">
              <UserPlus className="mr-2 h-4 w-4" />
              Candidates
            </TabsTrigger>
            <TabsTrigger value="absence-details">
              <AlertTriangle className="mr-2 h-4 w-4" />
              Missing details
            </TabsTrigger>
            <TabsTrigger value="email-logs">
              <Mail className="mr-2 h-4 w-4" />
              Email activity
            </TabsTrigger>
            <TabsTrigger value="job-postings">
              <Briefcase className="mr-2 h-4 w-4" />
              Roles
            </TabsTrigger>
            <TabsTrigger value="bulk-upload">
              <Upload className="mr-2 h-4 w-4" />
              Resume import
            </TabsTrigger>
            <TabsTrigger value="question-bank">
              <BookOpen className="mr-2 h-4 w-4" />
              Questions
            </TabsTrigger>
            <TabsTrigger value="analytics">
              <BarChart3 className="mr-2 h-4 w-4" />
              Analytics
            </TabsTrigger>
            <TabsTrigger value="tasks">
              <ListChecks className="mr-2 h-4 w-4" />
              Tasks
            </TabsTrigger>
            <TabsTrigger value="audit-log">
              <Shield className="mr-2 h-4 w-4" />
              Audit trail
            </TabsTrigger>
          </TabsList>

          <UsersTab
            list={userList}
            deletingUser={deletingUser}
            openEditUser={openEditUser}
            handleDeleteUser={handleDeleteUser}
            setEditingUser={setEditingUser}
            setUserForm={setUserForm}
            setUserModalOpen={setUserModalOpen}
            currentUserRole={user?.role}
          />

          <CandidatesTab
            list={candidateList}
            deletingCandidate={deletingCandidate}
            resettingStatus={resettingStatus}
            matchingCandidate={matchingCandidate}
            openEditCandidate={openEditCandidate}
            handleResetCandidateStatus={handleResetCandidateStatus}
            handleMatchCandidate={handleMatchCandidate}
            handleDeleteCandidate={handleDeleteCandidate}
            openCandidatePrivacy={setPrivacyCandidate}
          />

          <AbsenceTab
            list={absenceList}
            absenceEditing={absenceEditing}
            absenceForm={absenceForm}
            setAbsenceForm={setAbsenceForm}
            absenceSaving={absenceSaving}
            startEditAbsence={startEditAbsence}
            cancelEditAbsence={cancelEditAbsence}
            saveAbsenceDetails={saveAbsenceDetails}
            handleDeleteCandidate={handleDeleteCandidate}
          />

          <EmailLogsTab
            list={emailList}
          />

          <JobPostingsTab
            list={jobs.jobList}
            sectors={sectors}
            expandedJob={jobs.expandedJob}
            setExpandedJob={jobs.setExpandedJob}
            deletingJob={jobs.deletingJob}
            selectedJobForCandidates={jobs.selectedJobForCandidates}
            selectedJobTitle={jobs.selectedJobTitle}
            jobCandidates={jobs.jobCandidates}
            openSector={openSector}
            openCreateJob={jobs.openCreateJob}
            openEditJob={jobs.openEditJob}
            handleDeleteJob={jobs.handleDeleteJob}
            fetchJobCandidates={jobs.fetchJobCandidates}
            handleReviewCandidateMatch={jobs.handleReviewCandidateMatch}
            reviewingMatch={jobs.reviewingMatch}
          />

          <BulkUploadTab
            openRoles={openRoles}
            bulkFile={bulkFile}
            setBulkFile={setBulkFile}
            bulkJobId={bulkJobId}
            setBulkJobId={setBulkJobId}
            bulkUploading={bulkUploading}
            setBulkUploading={setBulkUploading}
            bulkTask={bulkTask}
            setBulkTask={setBulkTask}
          />

          <QuestionBankTab
            list={questionBankList}
            qbUploading={qbUploading}
            qbFile={qbFile}
            setQbFile={setQbFile}
            qbDescription={qbDescription}
            setQbDescription={setQbDescription}
            qbTags={qbTags}
            setQbTags={setQbTags}
            handleQbUpload={handleQbUpload}
            handleQbDelete={handleQbDelete}
            handleQbToggle={handleQbToggle}
            handleQbReview={setQbReviewId}
          />

          <AnalyticsTab
            analytics={analytics}
          />

          <TasksTab />

          <AuditLogTab />

        </Tabs>

      <UserModal
        userModalOpen={userModalOpen}
        setUserModalOpen={setUserModalOpen}
        editingUser={editingUser}
        userForm={userForm}
        setUserForm={setUserForm}
        savingUser={savingUser}
        handleSaveUser={handleSaveUser}
        sectors={sectors}
        currentUserRole={user?.role}
      />

      <CandidatePrivacyDialog
        candidate={privacyCandidate}
        onClose={() => setPrivacyCandidate(null)}
        onErased={refreshRecords}
      />

      <CandidateModal
        candidateModalOpen={candidateModalOpen}
        setCandidateModalOpen={setCandidateModalOpen}
        candidateForm={candidateForm}
        setCandidateForm={setCandidateForm}
        savingCandidate={savingCandidate}
        handleSaveCandidate={handleSaveCandidate}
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
        sectors={sectors}
        handleSaveJob={jobs.handleSaveJob}
      />

      {qbReviewId ? (
        <QuestionBankDialog
          key={qbReviewId}
          bankId={qbReviewId}
          jobs={openRoles.map(({ id, title }) => ({ id, name: title }))}
          sectors={sectors}
          onClose={() => setQbReviewId(null)}
          onSaved={() => questionBankList.reload({ silent: true })}
        />
      ) : null}

      <SectorModal
        sectorModalOpen={sectorModalOpen}
        setSectorModalOpen={setSectorModalOpen}
        sectorForm={sectorForm}
        setSectorForm={setSectorForm}
        enhancingSector={enhancingSector}
        setEnhancingSector={setEnhancingSector}
        handleSaveSector={handleSaveSector}
        editing={Boolean(editingSector)}
        handleDeleteSector={handleDeleteSector}
      />
    </WorkspaceShell>
  );
};

export default AdminDashboardPage;

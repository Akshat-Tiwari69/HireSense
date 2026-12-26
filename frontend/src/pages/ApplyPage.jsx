import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft,
  ArrowRight,
  Check,
  CheckCircle2,
  FileText,
  Loader2,
  LockKeyhole,
  MapPin,
  UploadCloud,
  X,
} from 'lucide-react';
import { Link, useLocation, useParams } from 'react-router-dom';

import Logo from '../components/Logo';
import RoleChoice from '../components/apply/RoleChoice';
import { Badge } from '../components/ui/badge';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import { useDemoMode } from '../hooks/useDemoMode';
import { ANY_ROLE, fillContact } from '../lib/application';
import { jobPostingJson } from '../lib/jobPosting';
import { applyPageMeta, metaForJob } from '../lib/pageMeta';
import { PRIVACY_NOTICE_VERSION } from '../lib/privacy';
import { fetchAllPages } from '../lib/fetchAllPages';
import { formatFileSize } from '../lib/utils';
import { api } from '../services/api';

const MAX_FILE_SIZE_MB = 10;
const MAX_FILE_SIZE = MAX_FILE_SIZE_MB * 1024 * 1024;
const ACCEPTED_EXTENSIONS = new Set(['pdf', 'docx']);

const NOT_READ = { state: 'waiting', suggestions: [], message: '' };
const EMPTY_CONTACT = { name: '', email: '', phone: '' };

const Step = ({ number, title, note, children, last = false }) => (
  <section className={last ? 'pt-8' : `border-b pb-8 ${number > 1 ? 'pt-8' : ''}`}>
    <div className="mb-5 flex items-center gap-3">
      <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-accent text-sm font-semibold text-primary">{number}</span>
      <div><h2 className="text-lg font-semibold">{title}</h2><p className="text-sm text-muted-foreground">{note}</p></div>
    </div>
    {children}
  </section>
);

const RoleDetails = ({ job }) => (
  <div className="rounded-xl border bg-muted/35 p-4">
    <div className="flex flex-wrap items-center gap-2"><span className="font-semibold">{job.title}</span>{job.experience_level && <Badge variant="secondary" className="capitalize">{job.experience_level}</Badge>}</div>
    <div className="mt-2 flex flex-wrap gap-4 text-sm text-muted-foreground">{job.department && <span>{job.department}</span>}{job.work_mode && <span className="inline-flex items-center gap-1"><MapPin className="h-3.5 w-3.5" />{job.work_mode}</span>}</div>
    {job.description && <p className="mt-3 whitespace-pre-line text-sm leading-6 text-muted-foreground">{job.description}</p>}
    {job.required_skills && <p className="mt-3 text-sm"><span className="font-medium">Required skills:</span> {job.required_skills}</p>}
  </div>
);

const ApplyPage = () => {
  const location = useLocation();
  const { jobId } = useParams();
  const linkedId = String(jobId || location.state?.job?.id || '');
  const fileInputRef = useRef(null);
  const [jobs, setJobs] = useState([]);
  const [jobsState, setJobsState] = useState('loading');
  const [selectedJobId, setSelectedJobId] = useState(linkedId);
  const [contact, setContact] = useState(EMPTY_CONTACT);
  const [file, setFile] = useState(null);
  const [consented, setConsented] = useState(false);
  // 'waiting' for a file and consent, 'reading', then 'read', 'empty' (no text) or 'failed'.
  const [reading, setReading] = useState(NOT_READ);
  const filled = useRef(EMPTY_CONTACT);
  // Shown from the first reading on, so choosing another file does not hide typed details.
  const [showDetails, setShowDetails] = useState(false);
  const [dragActive, setDragActive] = useState(false);
  const [errors, setErrors] = useState({});
  const [uploadError, setUploadError] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [receipt, setReceipt] = useState(null);

  useEffect(() => {
    let active = true;
    fetchAllPages('/api/jobs/postings', { status: 'active' })
      .then((openJobs) => {
        if (!active) return;
        setJobs(openJobs);
        setJobsState('ready');
        if (linkedId && !openJobs.some((job) => String(job.id) === linkedId)) {
          setSelectedJobId('');
          setUploadError('That role is no longer open. Choose another role before submitting.');
        }
      })
      .catch(() => active && setJobsState('error'));
    return () => { active = false; };
  }, [linkedId]);

  const selectedJob = useMemo(
    () => jobs.find((job) => String(job.id) === String(selectedJobId)) || null,
    [jobs, selectedJobId],
  );

  // The link's own role, which the page's title and job data describe whatever
  // is picked in the list. A demo's roles are made up, so they are only offered
  // to search engines once the server has said this is not a demo.
  const demoMode = useDemoMode();
  const searchable = demoMode === false;
  const linkedJob = linkedId ? jobs.find((job) => String(job.id) === linkedId) : null;
  useEffect(() => {
    if (jobId && linkedJob) applyPageMeta(metaForJob(linkedJob, { searchable }));
    else if (jobId && jobsState === 'ready') applyPageMeta({ title: 'Role closed', path: `/apply/${jobId}`, index: false });
  }, [jobId, jobsState, linkedJob, searchable]);
  const jobPosting = jobId && linkedJob && searchable ? jobPostingJson(linkedJob, window.location.origin) : null;

  const editContact = (field, value) => {
    setContact((current) => ({ ...current, [field]: value }));
    setErrors((current) => (current[field] ? { ...current, [field]: '' } : current));
  };

  // The resume is read once the applicant has agreed to it, and again for another file.
  useEffect(() => {
    if (!file || !consented) {
      setReading((current) => (current.state === 'reading' ? NOT_READ : current));
      return undefined;
    }
    const controller = new AbortController();
    setReading({ state: 'reading', suggestions: [], message: '' });
    const form = new FormData();
    form.append('file', file);
    form.append('privacy_notice_version', PRIVACY_NOTICE_VERSION);
    api.post('/api/resume/read', form, { signal: controller.signal })
      .then((response) => {
        if (controller.signal.aborted) return;
        const { read, details = EMPTY_CONTACT, suggestions = [] } = response?.data?.data || {};
        const previous = filled.current;
        filled.current = { ...EMPTY_CONTACT, ...details };
        setContact((current) => fillContact(current, previous, filled.current));
        setErrors((current) => ({ ...current, name: '', email: '' }));
        setReading({ state: read ? 'read' : 'empty', suggestions, message: '' });
        setShowDetails(true);
      })
      .catch((error) => {
        if (controller.signal.aborted) return;
        // A refused file is told as such; any other problem leaves typing the details.
        if (error?.response?.status === 400) {
          setFile(null);
          if (fileInputRef.current) fileInputRef.current.value = '';
          setErrors((current) => ({ ...current, file: error.response.data?.message || 'Choose another file.' }));
          setReading(NOT_READ);
          return;
        }
        setReading({
          state: 'failed',
          suggestions: [],
          message: error?.response?.status === 409 ? error.response.data?.message : '',
        });
        setShowDetails(true);
      });
    return () => controller.abort();
  }, [file, consented]);

  const chooseRole = useCallback((value) => {
    setSelectedJobId(value);
    setErrors((current) => ({ ...current, job: '' }));
  }, []);

  const chooseFile = (nextFile) => {
    if (!nextFile) return;
    const extension = nextFile.name.split('.').pop()?.toLowerCase();
    if (!ACCEPTED_EXTENSIONS.has(extension)) {
      setErrors((current) => ({ ...current, file: 'Choose a PDF or DOCX resume.' }));
      return;
    }
    if (nextFile.size > MAX_FILE_SIZE) {
      setErrors((current) => ({ ...current, file: `Resume files must be ${MAX_FILE_SIZE_MB} MB or smaller.` }));
      return;
    }
    setFile(nextFile);
    setErrors((current) => ({ ...current, file: '' }));
    setUploadError('');
  };

  const validate = () => {
    const nextErrors = {};
    if (!selectedJobId) nextErrors.job = 'Choose a role, or let the team choose.';
    if (!contact.name.trim()) nextErrors.name = 'Enter your full name.';
    if (!contact.email.trim()) nextErrors.email = 'Enter your email address.';
    else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(contact.email.trim())) nextErrors.email = 'Enter a valid email address.';
    if (!file) nextErrors.file = 'Attach your resume.';
    if (!consented) nextErrors.consent = 'Agree to the candidate privacy notice to apply.';
    setErrors(nextErrors);
    return Object.keys(nextErrors).length === 0;
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (!validate()) return;
    setSubmitting(true);
    setUploadError('');

    const form = new FormData();
    form.append('file', file);
    form.append('job_id', selectedJobId);
    form.append('name', contact.name.trim());
    form.append('email', contact.email.trim());
    if (contact.phone.trim()) form.append('phone', contact.phone.trim());
    // The server records consent to this version of the notice with the application.
    form.append('privacy_notice_version', PRIVACY_NOTICE_VERSION);

    try {
      const response = await api.post('/api/resume/upload', form);
      const data = response?.data?.data || {};
      setReceipt({
        name: contact.name.trim(),
        email: contact.email.trim(),
        jobTitle: data.selected_job?.title || selectedJob?.title,
        teamChooses: selectedJobId === ANY_ROLE,
      });
      window.scrollTo({ top: 0, behavior: 'smooth' });
    } catch (error) {
      setUploadError(error?.response?.data?.message || 'The application could not be submitted. Please try again.');
    } finally {
      setSubmitting(false);
    }
  };

  const readingNote = {
    waiting: file && !consented ? 'Agree to the privacy notice above, and we will read your resume.' : '',
    reading: 'Reading your resume…',
    read: 'We filled in your details from your resume. Check them below.',
    empty: 'We could not find text in this file, so type your details below.',
    failed: reading.message || 'Your resume could not be read just now, so type your details below.',
  }[file ? reading.state : 'waiting'];

  if (receipt) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-background px-5 py-12">
        <div className="page-enter surface-card w-full max-w-xl rounded-2xl bg-card p-7 text-center sm:p-10">
          <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-emerald-50 text-success"><CheckCircle2 className="h-7 w-7" /></div>
          <p className="eyebrow mt-7">Application received</p>
          <h1 className="display-face mt-3 text-4xl">Thank you, {receipt.name}.</h1>
          <p className="mx-auto mt-4 max-w-md leading-7 text-muted-foreground">Your application{receipt.jobTitle ? ` for ${receipt.jobTitle}` : ''} is safely in the hiring queue. {receipt.teamChooses ? 'The team will look for a role that fits you, and' : 'The team'} will contact you at <span className="font-medium text-foreground">{receipt.email}</span> if the process moves forward.</p>
          <div className="mt-7 rounded-xl border bg-muted/45 p-4 text-left text-sm">
            <div className="flex gap-3"><Check className="mt-0.5 h-4 w-4 shrink-0 text-success" /><span>Your resume and application were stored successfully.</span></div>
            <div className="mt-3 flex gap-3"><LockKeyhole className="mt-0.5 h-4 w-4 shrink-0 text-primary" /><span>Do not submit the same application again; updates should go through the recruiter.</span></div>
          </div>
          <div className="mt-8 flex flex-col justify-center gap-3 sm:flex-row">
            <Button asChild><Link to="/">Return home</Link></Button>
            <Button asChild variant="outline"><Link to="/jobs">View other roles</Link></Button>
          </div>
        </div>
      </main>
    );
  }

  return (
    <div className="min-h-screen bg-background">
      {jobPosting && <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: jobPosting }} />}
      <header className="border-b bg-card">
        <div className="page-wrap flex h-16 items-center justify-between">
          <Link to="/"><Logo /></Link>
          <Button asChild variant="ghost" size="sm"><Link to="/jobs"><ArrowLeft />Open roles</Link></Button>
        </div>
      </header>

      <main className="page-wrap grid grid-cols-1 gap-10 py-10 lg:grid-cols-[.68fr_1.32fr] lg:py-14">
        <aside className="lg:sticky lg:top-10 lg:h-fit">
          <p className="eyebrow">Candidate application</p>
          <h1 className="display-face mt-3 text-balance text-4xl sm:text-5xl">Tell us where your experience can make an impact.</h1>
          <p className="mt-5 max-w-md leading-7 text-muted-foreground">Start with your resume. We fill in your details from it and show the open roles that fit, and you check everything before it is sent.</p>
          <div className="mt-8 space-y-4 border-t pt-6 text-sm text-muted-foreground">
            <p className="flex gap-3"><LockKeyhole className="mt-0.5 h-4 w-4 shrink-0 text-primary" />{demoMode ? 'Every visitor to this demo can open what you send, until the daily reset deletes it.' : 'Your resume is available only to authorized hiring staff.'}</p>
            <p className="flex gap-3"><Check className="mt-0.5 h-4 w-4 shrink-0 text-success" />Automated extraction supports review; people make the final hiring decision.</p>
          </div>
        </aside>

        <form onSubmit={handleSubmit} className="page-enter surface-card rounded-2xl bg-card p-5 sm:p-8" noValidate>
          {demoMode && (
            <p role="note" className="mb-8 rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-950">
              This is a public demo. Use a made-up name, email and resume: every visitor can see what you send until it is deleted in the daily reset.
            </p>
          )}

          {linkedJob && (
            <section className="mb-8 border-b pb-8">
              <p className="mb-3 text-sm text-muted-foreground">You are applying for</p>
              <RoleDetails job={linkedJob} />
            </section>
          )}

          {jobsState === 'ready' && jobs.length === 0 && (
            <p className="mb-8 rounded-lg border bg-muted/40 p-4 text-sm text-muted-foreground">There are no active positions accepting applications right now.</p>
          )}

          <Step number={1} title="Your resume" note={`PDF or DOCX · maximum ${MAX_FILE_SIZE_MB} MB.`}>
            <div className="mb-5 rounded-lg border bg-muted/30 p-4 text-sm leading-6 text-muted-foreground">
              <label className="flex cursor-pointer items-start gap-3 text-foreground">
                <input
                  type="checkbox"
                  checked={consented}
                  onChange={(event) => {
                    setConsented(event.target.checked);
                    if (event.target.checked) setErrors((current) => ({ ...current, consent: '' }));
                  }}
                  aria-invalid={Boolean(errors.consent)}
                  aria-describedby={errors.consent ? 'consent-error' : undefined}
                  className="mt-1 h-4 w-4 shrink-0 rounded border-input accent-primary"
                />
                <span>
                  I have read the <Link to="/privacy" className="font-medium text-primary hover:underline">candidate privacy notice</Link> and
                  agree that my resume and answers are processed to review my application, including with AI assistance,
                  and that any assessment I take may be proctored by camera. The information I give is mine to share.
                </span>
              </label>
              {errors.consent && <p id="consent-error" className="mt-2 text-sm text-destructive">{errors.consent}</p>}
            </div>
            <div
              onDragEnter={(event) => { event.preventDefault(); setDragActive(true); }}
              onDragOver={(event) => event.preventDefault()}
              onDragLeave={(event) => { event.preventDefault(); setDragActive(false); }}
              onDrop={(event) => { event.preventDefault(); setDragActive(false); chooseFile(event.dataTransfer.files?.[0]); }}
              className={`rounded-xl border border-dashed p-5 transition-colors ${dragActive ? 'border-primary bg-accent' : errors.file ? 'border-destructive bg-destructive/5' : 'border-input bg-muted/25'}`}
            >
              <input
                ref={fileInputRef}
                type="file"
                accept=".pdf,.docx"
                className="sr-only"
                aria-label="Resume file"
                aria-invalid={Boolean(errors.file)}
                aria-describedby={errors.file ? 'resume-error' : undefined}
                onChange={(event) => chooseFile(event.target.files?.[0])}
              />
              {file ? (
                <div className="flex items-center gap-4">
                  <span className="flex h-11 w-11 items-center justify-center rounded-lg bg-card text-primary shadow-sm"><FileText className="h-5 w-5" /></span>
                  <div className="min-w-0 flex-1"><p className="truncate text-sm font-semibold">{file.name}</p><p className="mt-0.5 text-xs text-muted-foreground">{formatFileSize(file.size)}</p></div>
                  <Button type="button" variant="ghost" size="icon" onClick={() => { setFile(null); if (fileInputRef.current) fileInputRef.current.value = ''; }} aria-label="Remove resume"><X /></Button>
                </div>
              ) : (
                <button type="button" onClick={() => fileInputRef.current?.click()} className="flex w-full flex-col items-center py-5 text-center">
                  <UploadCloud className="h-7 w-7 text-primary" />
                  <span className="mt-3 text-sm font-semibold">Drop your resume here or choose a file</span>
                  <span className="mt-1 text-xs text-muted-foreground">The server validates the document before it is accepted.</span>
                </button>
              )}
            </div>
            {errors.file && <p id="resume-error" className="mt-2 text-sm text-destructive">{errors.file}</p>}
            <p role="status" className="mt-3 text-sm text-muted-foreground">{readingNote}</p>
          </Step>

          {showDetails && (
            <Step number={2} title="Check your details" note="We use these to contact you about your application.">
              <div className="grid gap-5 sm:grid-cols-2">
                <div className="space-y-2 sm:col-span-2"><Label htmlFor="name">Full name</Label><Input id="name" value={contact.name} onChange={(event) => editContact('name', event.target.value)} autoComplete="name" aria-invalid={Boolean(errors.name)} aria-describedby={errors.name ? 'name-error' : undefined} />{errors.name && <p id="name-error" className="text-sm text-destructive">{errors.name}</p>}</div>
                <div className="space-y-2"><Label htmlFor="email">Email address</Label><Input id="email" type="email" value={contact.email} onChange={(event) => editContact('email', event.target.value)} autoComplete="email" aria-invalid={Boolean(errors.email)} aria-describedby={errors.email ? 'email-error' : undefined} />{errors.email && <p id="email-error" className="text-sm text-destructive">{errors.email}</p>}</div>
                <div className="space-y-2"><Label htmlFor="phone">Phone <span className="font-normal text-muted-foreground">(optional)</span></Label><Input id="phone" type="tel" value={contact.phone} onChange={(event) => editContact('phone', event.target.value)} autoComplete="tel" /></div>
              </div>
            </Step>
          )}

          {showDetails && (
            <Step number={3} title="Choose a role" note="Pick the role you want to be considered for." last>
              <RoleChoice
                jobs={jobs}
                jobsState={jobsState}
                linkedJob={linkedJob}
                suggestions={reading.suggestions}
                resumeRead={reading.state === 'read'}
                value={selectedJobId}
                onChange={chooseRole}
                error={errors.job}
              />
              {selectedJob && selectedJob !== linkedJob && <div className="mt-4"><RoleDetails job={selectedJob} /></div>}

              {uploadError && <div role="alert" className="mt-5 rounded-lg border border-destructive/25 bg-destructive/5 p-4 text-sm text-destructive">{uploadError}</div>}

              <Button type="submit" size="lg" className="mt-6 w-full sm:w-auto" disabled={submitting || reading.state === 'reading' || jobsState !== 'ready' || jobs.length === 0}>
                {submitting ? <><Loader2 className="animate-spin" />Submitting securely…</> : <>Submit application <ArrowRight /></>}
              </Button>
            </Step>
          )}
          {!showDetails && uploadError && <div role="alert" className="mt-5 rounded-lg border border-destructive/25 bg-destructive/5 p-4 text-sm text-destructive">{uploadError}</div>}
        </form>
      </main>
    </div>
  );
};

export default ApplyPage;

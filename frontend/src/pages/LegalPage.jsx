import { useEffect, useState } from 'react';
import { ArrowLeft, FileCheck2, ShieldCheck } from 'lucide-react';
import { Link } from 'react-router-dom';

import Logo from '../components/Logo';
import { Button } from '../components/ui/button';
import { PRIVACY_NOTICE_VERSION, describeRetention } from '../lib/privacy';
import { api } from '../services/api';

const privacySections = [
  ['What we process', 'When you apply, the hiring organization may process your resume, contact details, employment history, education, skills, assessment answers, scores, and security events produced during a proctored assessment, together with a record of what you agreed to and when.'],
  ['Why it is processed', 'The information is used to review your application, match you to a role, administer an assessment, protect assessment integrity, communicate decisions, and maintain an auditable hiring process.'],
  ['Automated assistance', 'Configured AI services may help read skills and experience from your resume, score how well they fit the role, or prepare assessment material. Before an AI service reads a resume, the platform removes your name, contact details, address, date of birth and wording about gender, unless the organization has switched this off. Staff see which skills and experience a score is based on. No AI service or score rejects an application: every decision to reject or hire is made by authorized hiring staff.'],
  ['Who can access it', 'Access is limited by role to authorized administrators, interviewers, and proctors. Assessment evidence is served through authenticated, assignment-checked endpoints rather than public file links.'],
  ['Your agreement', 'Applying requires agreeing to this notice. The platform records the version you agreed to, when, and the network address the agreement came from. Before an assessment starts you also agree to its rules, including camera proctoring, and that agreement is recorded the same way.'],
  ['How long it is kept', null],
  ['Copies and erasure', 'To get a copy of your data, or to have it erased, contact the recruiter or privacy contact named in the job posting. An administrator can export everything stored about you (applications, answers, scores, security events, emails sent and agreement records, with your resume and screenshots) and can erase it. After erasure the audit trail still shows what was done to your records and when, by record number only, without your name, contact details or IP address. Copies in backups are deleted as those backups expire.'],
];

const RETENTION_FALLBACK = 'Retention periods are set by the organization running this deployment.';
const RETENTION_REST = 'Other application details are kept until the organization erases them, for example at your request.';

// The configured periods, in words; null until they load or when they cannot.
const retentionText = (retention) => {
  if (!retention) return null;
  const evidence = describeRetention(retention.evidence_days, 'Screenshots taken during a proctored assessment', 'the hiring decision on the application');
  const resumes = describeRetention(retention.resume_days, 'Resume files', 'the application last changes');
  return evidence && resumes ? `${evidence} ${resumes} ${RETENTION_REST}` : null;
};

const termsSections = [
  ['Using the service', 'Provide accurate information, submit only files you are entitled to share, and use assessment access links only for the candidate to whom they were issued.'],
  ['Assessment integrity', 'Do not share questions, impersonate another person, interfere with monitoring, or attempt to bypass time and access controls. Proctored sessions may record declared browser and camera evidence for authorized human review.'],
  ['Hiring decisions', 'Scores, matches, and recommendations are decision-support signals. Employment decisions remain with the hiring organization and are subject to its policies and applicable law.'],
  ['Availability', 'The service may be interrupted for maintenance or by external providers. If a technical issue affects an assessment, contact the recruiter rather than repeatedly submitting the session.'],
  ['Organization-specific terms', 'The organization operating this deployment is responsible for publishing any additional employment, regional, or contractual terms that apply to its candidates.'],
];

const LegalPage = ({ document }) => {
  const isPrivacy = document === 'privacy';
  const title = isPrivacy ? 'Candidate privacy notice' : 'Platform terms';
  const sections = isPrivacy ? privacySections : termsSections;
  const Icon = isPrivacy ? ShieldCheck : FileCheck2;
  const [retention, setRetention] = useState(null);

  useEffect(() => {
    if (!isPrivacy) return undefined;
    let current = true;
    api.get('/api/privacy')
      .then((response) => { if (current) setRetention(response.data?.data?.retention || null); })
      .catch(() => { if (current) setRetention(null); });
    return () => { current = false; };
  }, [isPrivacy]);

  return (
    <div className="min-h-screen bg-background">
      <header className="border-b bg-card/90 backdrop-blur">
        <div className="page-wrap flex h-16 items-center justify-between">
          <Link to="/" aria-label="HireSense home"><Logo /></Link>
          <Button asChild variant="ghost" size="sm">
            <Link to="/"><ArrowLeft />Back to home</Link>
          </Button>
        </div>
      </header>

      <main className="page-wrap py-12 sm:py-16">
        <article className="page-enter mx-auto max-w-3xl">
          <div className="mb-10 border-b pb-8">
            <div className="mb-5 inline-flex h-11 w-11 items-center justify-center rounded-xl bg-accent text-primary">
              <Icon className="h-5 w-5" />
            </div>
            <p className="eyebrow">HireSense candidate information</p>
            <h1 className="display-face mt-3 text-4xl text-foreground sm:text-5xl">{title}</h1>
            <p className="mt-4 max-w-2xl text-muted-foreground">
              {isPrivacy ? `Effective 22 December 2026 (version ${PRIVACY_NOTICE_VERSION}).` : 'Effective 15 July 2026.'} This
              notice describes the platform’s default behavior; the organization running this deployment remains
              responsible for its hiring policy.
            </p>
          </div>

          <div className="space-y-9">
            {sections.map(([heading, body]) => (
              <section key={heading}>
                <h2 className="text-lg font-semibold tracking-tight">{heading}</h2>
                <p className="mt-2 leading-7 text-muted-foreground">{body ?? (retentionText(retention) || RETENTION_FALLBACK)}</p>
              </section>
            ))}
          </div>
        </article>
      </main>
    </div>
  );
};

export default LegalPage;

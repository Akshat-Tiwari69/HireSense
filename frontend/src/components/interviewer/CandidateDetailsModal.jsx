import { useEffect, useState } from 'react';
import {
  AlertTriangle,
  Briefcase,
  Check,
  Download,
  FileText,
  LoaderCircle,
  ShieldCheck,
  X,
} from 'lucide-react';

import { Button } from '../ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../ui/dialog';
import ScreeningScore from '../workspace/ScreeningScore';
import AssessmentReview from './AssessmentReview';
import IntegritySummary from './IntegritySummary';
import RoleSuggestions from './RoleSuggestions';
import ScoreBreakdown from './ScoreBreakdown';
import StatusBadge from '../workspace/StatusBadge';
import { describeRulesAcceptance, describeSectionScores } from '../../lib/assessment';
import { assessmentSettings, describeScoring } from '../../lib/assessmentSettings';
import { formatLocalDate } from '../../lib/datetime';
import { integrityWarning } from '../../lib/integrity';

const clampScore = (value) => Math.min(100, Math.max(0, Number(value) || 0));

const ScoreRow = ({ label, value }) => {
  const score = clampScore(value);

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-4 text-sm">
        <span className="text-slate-600">{label}</span>
        <span className="font-semibold tabular-nums text-slate-950">{Math.round(score)}%</span>
      </div>
      <div
        className="h-1.5 overflow-hidden rounded-full bg-slate-100"
        role="progressbar"
        aria-label={label}
        aria-valuemin="0"
        aria-valuemax="100"
        aria-valuenow={Math.round(score)}
      >
        <div className="h-full rounded-full bg-blue-600" style={{ width: `${score}%` }} />
      </div>
    </div>
  );
};

const InsightList = ({ items, emptyLabel, tone }) => {
  const values = Array.isArray(items) ? items.filter(Boolean) : [];
  const Icon = tone === 'positive' ? Check : AlertTriangle;
  const iconClass = tone === 'positive' ? 'text-emerald-600' : 'text-amber-600';

  if (!values.length) {
    return <p className="text-sm text-slate-600">{emptyLabel}</p>;
  }

  return (
    <ul className="space-y-3">
      {values.map((item, index) => (
        <li key={`${item}-${index}`} className="flex items-start gap-2.5 text-sm leading-6 text-slate-700">
          <Icon className={`mt-1 h-4 w-4 shrink-0 ${iconClass}`} aria-hidden="true" />
          <span>{item}</span>
        </li>
      ))}
    </ul>
  );
};

// The person's other applications, each reviewed and assessed on its own.
const OtherApplications = ({ applications }) => (
  <section aria-labelledby="other-applications-heading">
    <div className="mb-4 flex items-center gap-2">
      <Briefcase className="h-4 w-4 text-slate-600" aria-hidden="true" />
      <h3 id="other-applications-heading" className="text-sm font-semibold text-slate-950">
        Other applications
      </h3>
    </div>
    <ul className="divide-y divide-slate-200 rounded-xl border border-slate-200 bg-white">
      {applications.map((application) => {
        const appliedOn = formatLocalDate(application.appliedAt);
        return (
          <li key={application.id} className="flex flex-wrap items-center justify-between gap-3 px-5 py-3.5">
            <div className="min-w-0">
              <p className="truncate text-sm font-medium text-slate-950">
                {application.jobTitle || 'Role not recorded'}
              </p>
              {appliedOn ? <p className="mt-0.5 text-xs text-slate-600">Applied {appliedOn}</p> : null}
            </div>
            <StatusBadge status={application.status} />
          </li>
        );
      })}
    </ul>
    <p className="mt-2 text-xs leading-5 text-slate-600">
      Each application has its own match, assessment and decision.
    </p>
  </section>
);

const CandidateDetailsModal = ({
  open,
  onOpenChange,
  selectedCandidate,
  assessmentDetails,
  assessmentLoading,
  decisionLoading,
  onDownloadResume,
  onFinalDecision,
  // Recruiters and sector admins can match the person to their sector's roles.
  showRoleSuggestions = false,
}) => {
  const [rationale, setRationale] = useState('');
  const [nextSteps, setNextSteps] = useState('');
  const [rationaleMissing, setRationaleMissing] = useState(false);

  useEffect(() => {
    if (open) {
      setRationale('');
      setNextSteps('');
      setRationaleMissing(false);
    }
  }, [open]);

  const initials = selectedCandidate?.name
    ?.split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0])
    .join('')
    .toUpperCase() || 'HC';
  const matchScore = clampScore(selectedCandidate?.aiMatchScore);
  const otherApplications = Array.isArray(selectedCandidate?.otherApplications)
    ? selectedCandidate.otherApplications
    : [];
  const sectionScores = describeSectionScores(assessmentDetails || {});
  const scoring = assessmentSettings(assessmentDetails?.assessment_settings);
  const warning = integrityWarning(assessmentDetails?.integrity);
  const canMakeDecision = selectedCandidate?.status === 'Completed'
    && assessmentDetails
    && !assessmentDetails.final_decision;

  const submitDecision = (decision) => {
    if (!rationale.trim()) {
      setRationaleMissing(true);
      document.getElementById('reviewer-rationale')?.focus();
      return;
    }
    const name = selectedCandidate?.name || 'this candidate';
    const question = decision === 'hire'
      ? `Hire ${name}? This is final, and they are told by email.`
      : `Record No hire for ${name}? This is final, and they are told by email.`;
    if (!window.confirm(question)) return;
    onFinalDecision(decision, rationale.trim(), nextSteps.trim() || null);
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-4xl p-0">
        <DialogHeader className="min-w-0 border-b border-slate-200 px-6 py-5 pr-14 sm:px-8">
          <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex min-w-0 items-center gap-3.5">
              <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-lg bg-slate-950 text-sm font-semibold text-white">
                {initials}
              </div>
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <DialogTitle className="truncate text-xl text-slate-950">
                    {selectedCandidate?.name || 'Candidate'}
                  </DialogTitle>
                  {selectedCandidate?.status && <StatusBadge status={selectedCandidate.status} />}
                </div>
                <DialogDescription className="mt-1 truncate">
                  {selectedCandidate?.personHidden
                    ? 'Blind review: shown once an assessment is scheduled'
                    : selectedCandidate?.email || 'No email available'}
                </DialogDescription>
                {selectedCandidate?.jobTitle ? (
                  <p className="mt-1 truncate text-sm text-slate-600">
                    Applied for <span className="font-medium text-slate-950">{selectedCandidate.jobTitle}</span>
                  </p>
                ) : null}
              </div>
            </div>
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => onDownloadResume(selectedCandidate?.id)}
              disabled={!selectedCandidate?.id || selectedCandidate.personHidden}
              className="self-start sm:self-auto"
            >
              <Download className="mr-2 h-4 w-4" aria-hidden="true" />
              Resume
            </Button>
          </div>
        </DialogHeader>

        {selectedCandidate && (
          // min-w-0 lets wide content, such as long lines of code, scroll inside
          // its own box instead of widening the dialog.
          <div className="min-w-0 space-y-8 px-6 py-6 sm:px-8">
            {selectedCandidate.invitationProblem ? (
              <div className="rounded-xl border border-red-200 bg-red-50 px-5 py-4 text-sm leading-6 text-red-800">
                <p className="font-semibold">The assessment invitation was not delivered</p>
                <p className="break-words">{selectedCandidate.invitationProblem}</p>
                <p>Close this and choose Fix email to correct the address and send a new link.</p>
              </div>
            ) : null}

            <section aria-labelledby="candidate-evidence-heading">
              <div className="mb-4 flex items-center gap-2">
                <FileText className="h-4 w-4 text-slate-600" aria-hidden="true" />
                <h3 id="candidate-evidence-heading" className="text-sm font-semibold text-slate-950">
                  Application evidence
                </h3>
              </div>
              <div className="grid gap-5 rounded-xl border border-slate-200 bg-white p-5 md:grid-cols-[12rem_1fr]">
                <div className="border-b border-slate-200 pb-5 md:border-b-0 md:border-r md:pb-0 md:pr-5">
                  <p className="text-xs font-medium uppercase tracking-[0.12em] text-slate-600">Role match</p>
                  {selectedCandidate.analysisStatus === 'pending' || selectedCandidate.analysisStatus === 'failed' ? (
                    <div className="mt-2">
                      <ScreeningScore status={selectedCandidate.analysisStatus} error={selectedCandidate.analysisError} />
                      <p className="mt-2 text-xs text-slate-600">
                        {selectedCandidate.analysisStatus === 'pending'
                          ? 'The resume is being screened. The score appears here in a minute or two.'
                          : selectedCandidate.analysisError || 'The resume could not be screened.'}
                      </p>
                    </div>
                  ) : (
                    <>
                      <p className="mt-2 text-3xl font-semibold tracking-tight text-slate-950 tabular-nums">
                        {Math.round(matchScore)}%
                      </p>
                      <div className="mt-3 h-1.5 overflow-hidden rounded-full bg-slate-100">
                        <div className="h-full rounded-full bg-blue-600" style={{ width: `${matchScore}%` }} />
                      </div>
                    </>
                  )}
                  <div className="mt-4 border-t border-slate-200 pt-4">
                    <p className="text-xs text-slate-600">Screening result</p>
                    <p className="mt-1 text-sm font-semibold text-slate-950">
                      {selectedCandidate.aiRecommendation || 'Not available'}
                    </p>
                  </div>
                </div>
                <div className="grid gap-6 sm:grid-cols-2">
                  <div>
                    <p className="mb-3 text-sm font-medium text-slate-950">Strengths</p>
                    <InsightList
                      items={selectedCandidate.pros}
                      emptyLabel="No strengths were recorded by the matcher."
                      tone="positive"
                    />
                  </div>
                  <div>
                    <p className="mb-3 text-sm font-medium text-slate-950">Considerations</p>
                    <InsightList
                      items={selectedCandidate.cons}
                      emptyLabel="No considerations were recorded by the matcher."
                      tone="caution"
                    />
                  </div>
                </div>
              </div>
              {selectedCandidate.analysisStatus !== 'pending' && selectedCandidate.scoreBreakdown ? (
                <ScoreBreakdown breakdown={selectedCandidate.scoreBreakdown} score={matchScore} />
              ) : null}
            </section>

            {otherApplications.length > 0 ? (
              <OtherApplications applications={otherApplications} />
            ) : null}

            {showRoleSuggestions ? (
              <RoleSuggestions
                key={selectedCandidate.id}
                candidateId={selectedCandidate.id}
                appliedJobIds={[
                  selectedCandidate.appliedJobId,
                  ...otherApplications.map((application) => application.jobId),
                ]}
              />
            ) : null}

            <section aria-labelledby="assessment-evidence-heading">
              <div className="mb-4 flex items-center gap-2">
                <ShieldCheck className="h-4 w-4 text-slate-600" aria-hidden="true" />
                <h3 id="assessment-evidence-heading" className="text-sm font-semibold text-slate-950">
                  Assessment evidence
                </h3>
              </div>

              {assessmentDetails ? (
                <div className="grid gap-5 lg:grid-cols-[1fr_1.1fr]">
                  <div className="space-y-4 rounded-xl border border-slate-200 p-5">
                    <ScoreRow label="Overall" value={assessmentDetails.overall_score} />
                    <ScoreRow label="Technical" value={assessmentDetails.technical_score} />
                    {scoring.scenario_count ? (
                      <ScoreRow label="Psychometric" value={assessmentDetails.psychometric_score} />
                    ) : null}
                    <div className="grid grid-cols-2 gap-4 border-t border-slate-200 pt-4">
                      {[
                        ['MCQ', sectionScores.mcq],
                        ['Coding', sectionScores.coding],
                      ].map(([label, section]) => (
                        <div key={label}>
                          <p className="text-xs text-slate-600">{label}</p>
                          <p className="mt-1 font-semibold tabular-nums text-slate-950">{section.value}</p>
                          <p className="mt-0.5 text-xs text-slate-600">{section.detail}</p>
                        </div>
                      ))}
                    </div>
                    <p className="border-t border-slate-200 pt-4 text-xs leading-5 text-slate-600">
                      {describeScoring(scoring, assessmentDetails.is_technical_role)}
                    </p>
                    <p className="text-xs leading-5 text-slate-600">
                      {describeRulesAcceptance(assessmentDetails.rules_acceptance)}
                    </p>
                  </div>

                  <div className="space-y-4 rounded-xl border border-slate-200 bg-slate-50/70 p-5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <p className="text-xs font-medium uppercase tracking-[0.12em] text-slate-600">
                        System recommendation
                      </p>
                      {assessmentDetails.automated_recommendation && (
                        <StatusBadge status={assessmentDetails.automated_recommendation} />
                      )}
                    </div>
                    <p className="text-sm leading-6 text-slate-700">
                      {assessmentDetails.automated_rationale || 'No automated rationale is available.'}
                    </p>
                    {warning ? (
                      <div className="flex gap-2.5 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm leading-6 text-amber-900">
                        <AlertTriangle className="mt-1 h-4 w-4 shrink-0" aria-hidden="true" />
                        <p>
                          <span className="font-semibold">Integrity flags. </span>
                          {warning}
                        </p>
                      </div>
                    ) : null}
                    {assessmentDetails.recommended_next_step && (
                      <div className="border-t border-slate-200 pt-4">
                        <p className="text-xs font-medium text-slate-600">Recommended next step</p>
                        <p className="mt-1 text-sm leading-6 text-slate-700">
                          {assessmentDetails.recommended_next_step}
                        </p>
                      </div>
                    )}
                    <p className="text-xs leading-5 text-slate-600">
                      Use this as supporting evidence only. The final hiring decision remains with the reviewer.
                    </p>
                  </div>
                </div>
              ) : assessmentLoading ? (
                <div
                  className="flex items-center justify-center gap-2 rounded-xl border border-dashed border-slate-300 px-5 py-8 text-sm text-slate-600"
                  role="status"
                  aria-label="Loading assessment evidence"
                >
                  <LoaderCircle className="h-4 w-4 animate-spin" aria-hidden="true" />
                  Loading assessment evidence
                </div>
              ) : (
                <div className="rounded-xl border border-dashed border-slate-300 px-5 py-8 text-center text-sm text-slate-600">
                  Assessment results are not available for this candidate yet.
                </div>
              )}
            </section>

            {assessmentDetails?.integrity ? (
              <IntegritySummary
                integrity={assessmentDetails.integrity}
                startedAt={assessmentDetails.started_at}
                proctored={scoring.proctoring}
              />
            ) : null}

            {assessmentDetails?.id ? (
              <AssessmentReview key={assessmentDetails.id} assessmentId={assessmentDetails.id} />
            ) : null}

            {assessmentDetails?.final_decision && (
              <section className="rounded-xl border border-slate-200 bg-slate-50 p-5" aria-labelledby="recorded-decision-heading">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 id="recorded-decision-heading" className="text-sm font-semibold text-slate-950">
                    Recorded final decision
                  </h3>
                  <StatusBadge status={assessmentDetails.final_decision} />
                </div>
                <p className="mt-3 text-sm leading-6 text-slate-700">
                  {assessmentDetails.final_rationale || 'No reviewer rationale was recorded.'}
                </p>
              </section>
            )}

            {canMakeDecision && (
              <section className="border-t border-slate-200 pt-7" aria-labelledby="final-decision-heading">
                <div className="max-w-2xl">
                  <h3 id="final-decision-heading" className="text-base font-semibold text-slate-950">
                    Final hiring decision
                  </h3>
                  <p className="mt-1 text-sm leading-6 text-slate-600">
                    Record the reviewer rationale before closing the candidate. The decision is final and is emailed to the candidate. The rationale stays with the hiring team.
                  </p>
                </div>

                <div className="mt-5 grid gap-4 md:grid-cols-2">
                  <label className="space-y-2 text-sm font-medium text-slate-800">
                    Reviewer rationale
                    <textarea
                      id="reviewer-rationale"
                      value={rationale}
                      onChange={(event) => {
                        setRationale(event.target.value);
                        setRationaleMissing(false);
                      }}
                      aria-required="true"
                      aria-invalid={rationaleMissing}
                      aria-describedby={rationaleMissing ? 'reviewer-rationale-error' : undefined}
                      maxLength={4000}
                      rows={4}
                      placeholder="Summarize the evidence behind this decision."
                      className="w-full resize-y rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-sm font-normal text-slate-950 outline-none transition focus:border-blue-500 focus:ring-2 focus:ring-blue-100"
                    />
                    {rationaleMissing ? (
                      <span id="reviewer-rationale-error" role="alert" className="block text-sm font-normal text-red-700">
                        Write a short rationale before you decide.
                      </span>
                    ) : null}
                  </label>
                  <label className="space-y-2 text-sm font-medium text-slate-800">
                    Candidate next steps
                    <textarea
                      value={nextSteps}
                      onChange={(event) => setNextSteps(event.target.value)}
                      maxLength={4000}
                      rows={4}
                      placeholder="Optional instructions included in the decision email."
                      className="w-full resize-y rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-sm font-normal text-slate-950 outline-none transition focus:border-blue-500 focus:ring-2 focus:ring-blue-100"
                    />
                  </label>
                </div>

                <DialogFooter className="mt-5 gap-2 sm:space-x-0">
                  <Button
                    type="button"
                    variant="outline"
                    onClick={() => submitDecision('no-hire')}
                    disabled={decisionLoading}
                    className="border-red-200 text-red-700 hover:bg-red-50 hover:text-red-800"
                  >
                    {decisionLoading ? <LoaderCircle className="mr-2 h-4 w-4 animate-spin" /> : <X className="mr-2 h-4 w-4" />}
                    No hire
                  </Button>
                  <Button
                    type="button"
                    onClick={() => submitDecision('hire')}
                    disabled={decisionLoading}
                  >
                    {decisionLoading ? <LoaderCircle className="mr-2 h-4 w-4 animate-spin" /> : <Check className="mr-2 h-4 w-4" />}
                    Hire candidate
                  </Button>
                </DialogFooter>
              </section>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
};

export default CandidateDetailsModal;

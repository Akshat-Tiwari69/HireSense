import { BriefcaseBusiness, Loader2 } from 'lucide-react';

import { ANY_ROLE } from '../../lib/application';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../ui/select';

const Notice = ({ children }) => (
  <p className="mb-4 rounded-lg border bg-muted/40 p-4 text-sm text-muted-foreground">{children}</p>
);

const Option = ({ value, selected, onSelect, title, note, children }) => (
  <label className={`flex cursor-pointer items-start gap-3 rounded-xl border p-4 transition-colors has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring ${selected ? 'border-primary bg-accent' : 'hover:bg-muted/40'}`}>
    <input
      type="radio"
      name="role"
      value={value}
      checked={selected}
      onChange={() => onSelect(value)}
      className="mt-1 h-4 w-4 shrink-0 accent-primary focus-visible:outline-none"
    />
    <span className="min-w-0 text-sm">
      <span className="font-semibold">{title}</span>
      {note && <span className="ml-2 text-muted-foreground">{note}</span>}
      {children}
    </span>
  </label>
);

/**
 * The roles an applicant can pick: the one their link names, up to three that
 * fit their resume, any other open role, or leaving it to the hiring team.
 */
const RoleChoice = ({ jobs, jobsState, linkedJob, suggestions, resumeRead, value, onChange, error }) => {
  if (jobsState === 'loading') {
    return <div className="flex h-10 items-center gap-2 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />Loading open positions…</div>;
  }
  if (jobsState === 'error') {
    return <div role="alert" className="rounded-lg border border-destructive/25 bg-destructive/5 p-3 text-sm text-destructive">Open positions could not be loaded. Refresh before submitting.</div>;
  }
  if (jobs.length === 0) return <Notice>No roles are open.</Notice>;

  // A role that closed since it was suggested cannot be picked.
  const openIds = new Set(jobs.map((job) => String(job.id)));
  const suggested = suggestions.filter((item) => openIds.has(String(item.job_id)));
  const linkedFit = linkedJob && suggested.find((item) => String(item.job_id) === String(linkedJob.id));
  const others = suggested.filter((item) => item !== linkedFit);
  const offered = new Set([linkedJob?.id, ...others.map((item) => item.job_id)].map(String));
  const rest = jobs.filter((job) => !offered.has(String(job.id)));
  const reasons = (item) => item?.reasons.map((reason) => (
    <span key={reason} className="mt-1 block leading-6 text-muted-foreground">{reason}</span>
  ));

  return (
    <fieldset aria-describedby={error ? 'job-error' : undefined}>
      <legend className="sr-only">Role to apply for</legend>
      {suggested.length === 0 && resumeRead && !linkedJob && (
        <Notice>No open role is a clear match for your resume. Pick one below, or let the team choose.</Notice>
      )}
      <div className="space-y-3">
        {linkedJob && (
          <Option value={String(linkedJob.id)} selected={value === String(linkedJob.id)} onSelect={onChange} title={linkedJob.title} note="The role you opened">
            {reasons(linkedFit)}
          </Option>
        )}
        {others.map((item) => (
          <Option key={item.job_id} value={String(item.job_id)} selected={value === String(item.job_id)} onSelect={onChange} title={item.title} note="Matches your resume">
            {reasons(item)}
          </Option>
        ))}
        <Option value={ANY_ROLE} selected={value === ANY_ROLE} onSelect={onChange} title="Let the team choose">
          <span className="mt-1 block leading-6 text-muted-foreground">The hiring team reads your resume and picks a role for you.</span>
        </Option>
      </div>
      {rest.length > 0 && (
        <div className="mt-4">
          <Select value={rest.some((job) => String(job.id) === value) ? value : ''} onValueChange={(next) => next && onChange(next)}>
            <SelectTrigger aria-label="Another open role">
              <span className="flex min-w-0 items-center gap-2">
                <BriefcaseBusiness className="h-4 w-4 shrink-0 text-muted-foreground" />
                <SelectValue placeholder="Or choose another open role" />
              </span>
            </SelectTrigger>
            <SelectContent>
              {rest.map((job) => (
                <SelectItem key={job.id} value={String(job.id)}>{job.title}{job.work_mode ? ` · ${job.work_mode}` : ''}</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      )}
      {error && <p id="job-error" className="mt-2 text-sm text-destructive">{error}</p>}
    </fieldset>
  );
};

export default RoleChoice;

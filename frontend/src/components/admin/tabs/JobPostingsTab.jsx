import { Fragment, useEffect, useRef } from 'react';
import { Badge } from '../../ui/badge';
import { Button } from '../../ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '../../ui/card';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '../../ui/table';
import { TabsContent } from '../../ui/tabs';
import ListFilter from '../../workspace/ListFilter';
import ListSearch from '../../workspace/ListSearch';
import Pager from '../../workspace/Pager';
import { formatLocalDateTime } from '../../../lib/datetime';
import StatusBadge from '../../workspace/StatusBadge';
import {
  Briefcase,
  Building2,
  ChevronDown,
  ChevronUp,
  Edit,
  Eye,
  IndianRupee,
  MapPin,
  Plus,
  Trash2,
} from 'lucide-react';

const scoreClassName = (score) => {
  if (score >= 75) return 'text-emerald-700';
  if (score >= 50) return 'text-amber-700';
  return 'text-red-700';
};

// Screening an application gives one overall score; only role matching scores the
// parts, and both stay 0 until then.
const partScore = (candidate, score) => (
  !candidate.skill_match_score && !candidate.experience_match_score && candidate.match_score > 0
    ? <span className="text-muted-foreground">Not scored</span>
    : `${score}%`
);

const STATUS_OPTIONS = [
  ['all', 'All statuses'],
  ['active', 'Active'],
  ['paused', 'Paused'],
  ['closed', 'Closed'],
  ['draft', 'Draft'],
];

// How a matched person relates to the role whose matches are listed.
const describeApplication = (candidate, jobId) => {
  const appliedJobId = candidate.applied_job_id;
  if (appliedJobId !== null && appliedJobId !== undefined && Number(appliedJobId) === Number(jobId)) {
    return { applied: 'Applied for this role', inPipeline: false };
  }
  let applied = 'Role not recorded';
  if (candidate.applied_job_title) applied = `Applied for ${candidate.applied_job_title}`;
  else if (appliedJobId !== null && appliedJobId !== undefined) applied = 'Applied for another role';
  return { applied, inPipeline: Boolean(candidate.job_application_id) };
};

// The roles list with their matched candidates. Admins see every sector and
// can add sectors; recruiters and sector admins get `sectorName`, the one
// sector the server limits them to.
const JobPostingsTab = ({
  list,
  sectors = [],
  sectorName = null,
  expandedJob,
  setExpandedJob,
  deletingJob,
  selectedJobForCandidates,
  selectedJobTitle = null,
  jobCandidates,
  openSector,
  openCreateJob,
  openEditJob,
  handleDeleteJob,
  fetchJobCandidates,
  handleReviewCandidateMatch,
  reviewingMatch,
}) => {
  const canManageSectors = typeof openSector === 'function';
  const matchesRef = useRef(null);

  // The matches open below the list, so bring them into view.
  useEffect(() => {
    if (selectedJobForCandidates) matchesRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
  }, [selectedJobForCandidates]);

  return (
    <TabsContent value="job-postings">
      <Card>
        <CardHeader className="gap-4 border-b lg:flex-row lg:items-start lg:justify-between">
          <div className="space-y-1.5">
            <CardTitle>{sectorName ? `Roles in ${sectorName}` : 'Open roles'}</CardTitle>
            <CardDescription>
              {sectorName
                ? 'Create, edit, pause and close your sector\'s roles, and review the candidates matched to each.'
                : 'Maintain role requirements and inspect the candidates matched to each opening.'}
            </CardDescription>
          </div>
          <div className="flex flex-col gap-2 sm:flex-row">
            {canManageSectors ? (
              <Button type="button" variant="outline" onClick={() => openSector()}>
                <Plus />
                Add sector
              </Button>
            ) : null}
            <Button type="button" onClick={openCreateJob}>
              <Plus />
              Create role
            </Button>
          </div>
        </CardHeader>

        <CardContent className="pt-5">
          {canManageSectors && sectors.length > 0 ? (
            <div className="mb-5 rounded-lg border bg-slate-50/60 p-4">
              <p className="mb-3 text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground">Sectors</p>
              <div className="flex flex-wrap gap-2">
                {sectors.map((sector) => (
                  <button
                    key={sector.id}
                    type="button"
                    onClick={() => openSector(sector)}
                    className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-card px-2.5 py-1 text-xs font-medium text-slate-700 transition-colors hover:border-slate-300 hover:bg-slate-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    <span className="sr-only">Edit sector </span>
                    {sector.name}
                    {sector.email_alias ? <span className="text-muted-foreground">· {sector.email_alias}</span> : null}
                    <Edit className="h-3 w-3 text-muted-foreground" aria-hidden="true" />
                  </button>
                ))}
              </div>
            </div>
          ) : null}

          <div className="mb-5 grid gap-3 md:grid-cols-[minmax(0,1fr)_220px]">
            <ListSearch list={list} id="role-search" label="Search roles" placeholder="Search by title, department or skill" />
            <ListFilter list={list} name="status" label="Filter by role status" options={STATUS_OPTIONS} />
          </div>

          {list.loading && list.rows.length === 0 ? (
            <p className="flex min-h-56 items-center justify-center text-sm text-muted-foreground" role="status">
              Loading roles
            </p>
          ) : list.rows.length === 0 ? (
            <div className="flex min-h-56 flex-col items-center justify-center rounded-lg border border-dashed px-6 text-center">
              <span className="mb-3 flex h-10 w-10 items-center justify-center rounded-lg bg-muted text-muted-foreground">
                <Briefcase className="h-5 w-5" />
              </span>
              <p className="font-medium text-foreground">{list.filtered ? 'No roles match' : 'No roles have been created'}</p>
              <p className="mt-1 max-w-md text-sm text-muted-foreground">
                {list.filtered
                  ? 'Try a different search or status.'
                  : 'Create a role with required skills to begin matching candidates.'}
              </p>
            </div>
          ) : (
            <Table className="min-w-[1040px]" aria-label="Job postings">
              <TableHeader>
                <TableRow>
                  <TableHead className="w-12"><span className="sr-only">Expand</span></TableHead>
                  <TableHead>Role</TableHead>
                  <TableHead>Work arrangement</TableHead>
                  <TableHead>Level</TableHead>
                  <TableHead>Compensation</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Candidates</TableHead>
                  <TableHead className="text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {list.rows.map((job) => {
                  const isExpanded = expandedJob === job.id;
                  const employmentType = (job.employment_type || 'full-time').replace('-', ' ');
                  const experienceLevel = job.experience_level || 'mid';

                  return (
                    <Fragment key={job.id}>
                      <TableRow>
                        <TableCell>
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon"
                            onClick={() => setExpandedJob(isExpanded ? null : job.id)}
                            aria-expanded={isExpanded}
                            aria-label={`${isExpanded ? 'Collapse' : 'Expand'} ${job.title}`}
                            title={isExpanded ? 'Collapse role details' : 'Expand role details'}
                          >
                            {isExpanded ? <ChevronUp /> : <ChevronDown />}
                          </Button>
                        </TableCell>
                        <TableCell>
                          <p className="font-medium text-foreground">{job.title}</p>
                          <p className="mt-1 text-xs text-muted-foreground">
                            {[job.department, job.sector_name].filter(Boolean).join(' · ') || 'Unassigned'}
                          </p>
                        </TableCell>
                        <TableCell>
                          <p className="flex items-center gap-1.5 text-sm text-foreground">
                            <MapPin className="h-3.5 w-3.5 text-muted-foreground" />
                            {job.work_mode || 'On-Site'}
                          </p>
                          <p className="mt-1 text-xs capitalize text-muted-foreground">{employmentType}</p>
                        </TableCell>
                        <TableCell>
                          <p className="text-sm capitalize text-foreground">{experienceLevel}</p>
                          <p className="mt-1 text-xs text-muted-foreground">
                            {job.min_experience || 0}{job.max_experience ? `–${job.max_experience}` : '+'} years
                          </p>
                        </TableCell>
                        <TableCell>
                          {job.salary_range ? (
                            <span className="flex items-center gap-1 text-sm text-foreground">
                              <IndianRupee className="h-3.5 w-3.5 text-muted-foreground" />
                              {job.salary_range}
                            </span>
                          ) : <span className="text-sm text-muted-foreground">Not specified</span>}
                        </TableCell>
                        <TableCell><StatusBadge status={job.status || 'active'} /></TableCell>
                        <TableCell>
                          <Button
                            type="button"
                            variant="ghost"
                            onClick={() => fetchJobCandidates(job.id)}
                            aria-label={`View matches for ${job.title}`}
                          >
                            <Eye />
                            View matches
                          </Button>
                        </TableCell>
                        <TableCell>
                          <div className="flex justify-end gap-1.5">
                            <Button
                              type="button"
                              variant="outline"
                              size="icon"
                              onClick={() => openEditJob(job)}
                              aria-label={`Edit ${job.title}`}
                              title="Edit role"
                            >
                              <Edit />
                            </Button>
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon"
                              onClick={() => handleDeleteJob(job.id)}
                              disabled={deletingJob === job.id}
                              className="text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                              aria-label={`Remove ${job.title}`}
                              title="Close or remove role"
                            >
                              <Trash2 />
                            </Button>
                          </div>
                        </TableCell>
                      </TableRow>

                      {isExpanded ? (
                        <TableRow className="bg-slate-50/50 hover:bg-slate-50/50">
                          <TableCell colSpan={8} className="p-5">
                            <div className="grid gap-6 lg:grid-cols-2">
                              <section>
                                <h4 className="text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground">Description</h4>
                                <p className="mt-2 whitespace-pre-line text-sm leading-6 text-slate-700">
                                  {job.description || 'No description provided.'}
                                </p>
                              </section>
                              <section className="space-y-4">
                                <div>
                                  <h4 className="text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground">Required skills</h4>
                                  <div className="mt-2 flex flex-wrap gap-2">
                                    {(job.required_skills_list || []).length > 0
                                      ? job.required_skills_list.map((skill, index) => (
                                        <Badge key={`${skill}-${index}`} variant="outline" className="border-blue-200 bg-blue-50 text-blue-700">
                                          {skill}
                                        </Badge>
                                      ))
                                      : <span className="text-sm text-muted-foreground">None specified</span>}
                                  </div>
                                </div>
                                {job.preferred_skills_list?.length > 0 ? (
                                  <div>
                                    <h4 className="text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground">Preferred skills</h4>
                                    <div className="mt-2 flex flex-wrap gap-2">
                                      {job.preferred_skills_list.map((skill, index) => (
                                        <Badge key={`${skill}-${index}`} variant="outline" className="border-slate-200 bg-card text-slate-700">
                                          {skill}
                                        </Badge>
                                      ))}
                                    </div>
                                  </div>
                                ) : null}
                                <div className="flex items-center gap-2 border-t pt-4 text-sm text-muted-foreground">
                                  <Building2 className="h-4 w-4" />
                                  {job.department || 'No department'} · {job.sector_name || 'No sector'}
                                </div>
                              </section>
                            </div>
                          </TableCell>
                        </TableRow>
                      ) : null}
                    </Fragment>
                  );
                })}
              </TableBody>
            </Table>
          )}

          <Pager list={list} label="Role" />

          {selectedJobForCandidates ? (
            <section
              ref={matchesRef}
              className="mt-6 scroll-mt-24 rounded-xl border border-blue-200 bg-blue-50/40 p-4 sm:p-5"
              aria-live="polite"
              aria-labelledby="matched-candidates-heading"
            >
              <div className="mb-4">
                <h3 id="matched-candidates-heading" className="font-semibold text-foreground">Matched candidates</h3>
                <p className="mt-1 text-sm text-muted-foreground">
                  {selectedJobTitle ? `Results for ${selectedJobTitle}.` : `Results for role ID ${selectedJobForCandidates}.`}
                  {' '}Confirming someone who applied for another role adds a separate application for this role.
                </p>
              </div>
              {jobCandidates.length === 0 ? (
                <p className="rounded-lg border border-dashed bg-card px-4 py-8 text-center text-sm text-muted-foreground">
                  No matched candidates were returned for this role.
                </p>
              ) : (
                <Table className="min-w-[1040px]" aria-label="Matched candidates for selected role">
                  <TableHeader>
                    <TableRow>
                      <TableHead>Candidate</TableHead>
                      <TableHead>Match score</TableHead>
                      <TableHead>Skill match</TableHead>
                      <TableHead>Experience match</TableHead>
                      <TableHead>Reasoning</TableHead>
                      <TableHead>Review state</TableHead>
                      <TableHead className="text-right">Decision</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {jobCandidates.map((candidate) => {
                      const application = describeApplication(candidate, selectedJobForCandidates);
                      return (
                        <TableRow key={candidate.id}>
                          <TableCell>
                            <p className="font-medium text-foreground">{candidate.name}</p>
                            <p className="mt-0.5 text-xs text-muted-foreground">{candidate.email}</p>
                            <p className="mt-1 text-xs text-foreground">{application.applied}</p>
                            {application.inPipeline ? (
                              <p className="mt-0.5 text-xs font-medium text-emerald-700">In this role&apos;s pipeline</p>
                            ) : null}
                          </TableCell>
                          <TableCell className={`font-semibold tabular-nums ${scoreClassName(candidate.match_score)}`}>
                            {candidate.match_score}%
                          </TableCell>
                          <TableCell className="tabular-nums text-foreground">{partScore(candidate, candidate.skill_match_score)}</TableCell>
                          <TableCell className="tabular-nums text-foreground">{partScore(candidate, candidate.experience_match_score)}</TableCell>
                          <TableCell className="max-w-[280px] truncate text-xs text-muted-foreground" title={candidate.ai_reasoning}>
                            {candidate.ai_reasoning || 'Not available'}
                          </TableCell>
                          <TableCell>
                            <StatusBadge status={candidate.status || 'auto_matched'} />
                            <p className="mt-1 text-xs text-muted-foreground">
                              {candidate.reviewed_at
                                ? `Reviewed ${formatLocalDateTime(candidate.reviewed_at, { withYear: true })}`
                                : 'Awaiting review'}
                            </p>
                          </TableCell>
                          <TableCell>
                            <div className="flex justify-end gap-2">
                              <Button
                                type="button"
                                size="sm"
                                variant="outline"
                                disabled={reviewingMatch === `${candidate.candidate_id}:${selectedJobForCandidates}` || candidate.status === 'confirmed'}
                                onClick={() => handleReviewCandidateMatch(candidate.candidate_id, selectedJobForCandidates, 'confirmed')}
                                aria-label={`Confirm ${candidate.name} match`}
                              >
                                Confirm
                              </Button>
                              <Button
                                type="button"
                                size="sm"
                                variant="outline"
                                disabled={reviewingMatch === `${candidate.candidate_id}:${selectedJobForCandidates}` || candidate.status === 'rejected'}
                                onClick={() => handleReviewCandidateMatch(candidate.candidate_id, selectedJobForCandidates, 'rejected')}
                                aria-label={`Reject ${candidate.name} match`}
                                className="text-red-700 hover:bg-red-50 hover:text-red-800"
                              >
                                Reject
                              </Button>
                            </div>
                          </TableCell>
                        </TableRow>
                      );
                    })}
                  </TableBody>
                </Table>
              )}
            </section>
          ) : null}
        </CardContent>
      </Card>
    </TabsContent>
  );
};

export default JobPostingsTab;

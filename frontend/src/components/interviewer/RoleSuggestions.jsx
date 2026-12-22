import { useCallback, useEffect, useState } from 'react';
import { LoaderCircle, Sparkles } from 'lucide-react';

import { runTask } from '../../lib/tasks';
import { api } from '../../services/api';
import { Button } from '../ui/button';
import StatusBadge from '../workspace/StatusBadge';

const MATCH_STATES = {
  auto_matched: 'Suggested',
  confirmed: 'Confirmed',
  rejected: 'Rejected',
};

const roleNote = (match, appliedJobIds) => {
  if (appliedJobIds.has(Number(match.job_id))) return 'Already applied for this role';
  return [match.department, match.work_mode].filter(Boolean).join(' · ');
};

/**
 * Other roles in the reviewer's sector that this person may fit, for
 * recruiters and sector admins. Matching reads the resume and asks the AI
 * provider, so it runs as a background task. Suggestions are confirmed per
 * role under Jobs, where each role's matches are compared side by side.
 */
const RoleSuggestions = ({ candidateId, appliedJobIds = [] }) => {
  const [matches, setMatches] = useState([]);
  const [loading, setLoading] = useState(true);
  const [matching, setMatching] = useState(false);
  const [matched, setMatched] = useState(false);
  const [error, setError] = useState(null);
  const applied = new Set(appliedJobIds.filter((id) => id !== null && id !== undefined).map(Number));

  const load = useCallback(async (signal) => {
    try {
      const res = await api.get(`/api/jobs/matches/${candidateId}`, { signal });
      setMatches(res?.data?.data || []);
      setError(null);
    } catch (err) {
      if (signal?.aborted) return;
      setError(err?.response?.data?.message || 'Role suggestions could not be loaded.');
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [candidateId]);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setMatches([]);
    load(controller.signal);
    return () => controller.abort();
  }, [load]);

  const findRoles = async () => {
    setMatching(true);
    setError(null);
    try {
      await runTask(() => api.post('/api/jobs/match-candidate', { candidate_id: candidateId }));
      await load();
      setMatched(true);
    } catch (err) {
      setError(
        err?.response?.data?.message
        || (err?.name === 'TaskError' ? err.message : 'Matching could not be started.'),
      );
    } finally {
      setMatching(false);
    }
  };

  return (
    <section aria-labelledby="role-suggestions-heading">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <Sparkles className="h-4 w-4 text-slate-600" aria-hidden="true" />
          <h3 id="role-suggestions-heading" className="text-sm font-semibold text-slate-950">
            Role suggestions
          </h3>
        </div>
        <Button type="button" size="sm" variant="outline" onClick={findRoles} disabled={matching || loading}>
          {matching ? <LoaderCircle className="animate-spin" aria-hidden="true" /> : null}
          {matching ? 'Matching roles' : 'Find matching roles'}
        </Button>
      </div>

      {loading ? (
        <p className="text-sm text-slate-600" role="status">Loading suggestions</p>
      ) : matches.length === 0 ? (
        <p className="rounded-xl border border-dashed border-slate-200 px-5 py-4 text-sm text-slate-600">
          {matched
            ? 'No open role in your sector is a close match.'
            : 'No roles in your sector have been suggested yet.'}
        </p>
      ) : (
        <ul className="divide-y divide-slate-200 rounded-xl border border-slate-200 bg-white" aria-label="Suggested roles">
          {matches.map((match) => (
            <li key={match.job_id} className="flex flex-wrap items-center justify-between gap-3 px-5 py-3.5">
              <div className="min-w-0">
                <p className="truncate text-sm font-medium text-slate-950">{match.job_title || 'Untitled role'}</p>
                <p className="mt-0.5 text-xs text-slate-600">{roleNote(match, applied)}</p>
              </div>
              <div className="flex items-center gap-3">
                <span className="text-sm font-semibold tabular-nums text-slate-950">
                  {Math.round(Number(match.match_score) || 0)}%
                </span>
                <StatusBadge status={MATCH_STATES[match.status] || match.status} />
              </div>
            </li>
          ))}
        </ul>
      )}

      {error ? (
        <p className="mt-2 text-sm text-red-700" role="alert">{error}</p>
      ) : null}
      <p className="mt-2 text-xs leading-5 text-slate-600">
        To add this person to a suggested role&apos;s pipeline, confirm the match under Jobs.
      </p>
    </section>
  );
};

export default RoleSuggestions;

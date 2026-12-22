import { useCallback, useEffect, useRef } from 'react';

import { getCodeLanguages, getStarterCode } from '../lib/assessment';
import { MAX_CODE_LENGTH } from '../lib/codeDrafts';
import { API_BASE_URL, api } from '../services/api';

export const DRAFT_SEND_MS = 45_000;
const SEND_TIMEOUT_MS = 10_000;

/**
 * Sends unsaved code to the server while the candidate works, so that they can
 * go on from another device. Every 45 seconds it sends the languages whose code
 * the server does not have yet, and once more when the page is left.
 *
 * `serverCodes` holds the drafts the server returned; empty it when a solution
 * is saved, because saving makes every earlier draft out of date. Returns a
 * function that waits for a draft on its way: one that arrived after a saved
 * solution would look newer than it.
 */
const useCodeDraftSync = ({ active, assessmentId, problem, codes, savedSolution, serverCodes }) => {
  const latest = useRef(codes);
  latest.current = codes;
  const known = useRef({});
  const sending = useRef(null);

  useEffect(() => {
    known.current = {
      ...Object.fromEntries(getCodeLanguages(problem).map((language) => [language, getStarterCode(problem, language)])),
      ...(savedSolution ? { [savedSolution.language]: savedSolution.code } : {}),
      ...serverCodes,
    };
  }, [problem, savedSolution, serverCodes]);

  useEffect(() => {
    if (!active) return undefined;
    const path = `/api/interviewee/assessment/${assessmentId}/code-draft`;
    const unsent = () => Object.entries(latest.current)
      .filter(([language, code]) => code !== known.current[language] && code.length <= MAX_CODE_LENGTH)
      .map(([language, code]) => ({ language, code, problem_id: problem.id }));

    const send = async () => {
      for (const draft of unsent()) {
        const knownThen = known.current;
        try {
          await api.put(path, draft, { timeout: SEND_TIMEOUT_MS });
          knownThen[draft.language] = draft.code;
        } catch {
          // Best effort: the device keeps its own copy, and the next round tries again.
          return;
        }
      }
    };
    const timer = window.setInterval(() => {
      if (!sending.current) sending.current = send().finally(() => { sending.current = null; });
    }, DRAFT_SEND_MS);

    // Ordinary requests are cancelled when the page goes away.
    const sendLast = () => unsent().forEach((draft) => {
      fetch(`${API_BASE_URL}${path}`, {
        method: 'PUT',
        keepalive: true,
        headers: {
          'Content-Type': 'application/json',
          'X-Assessment-Token': window.sessionStorage.getItem('assessmentToken') || '',
        },
        body: JSON.stringify(draft),
      }).catch(() => {});
    });
    window.addEventListener('pagehide', sendLast);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener('pagehide', sendLast);
    };
  }, [active, assessmentId, problem]);

  return useCallback(async () => { await sending.current; }, []);
};

export default useCodeDraftSync;

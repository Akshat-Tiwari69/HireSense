import { lazy, Suspense, useState } from 'react';
import { Check, ListChecks, LoaderCircle, Minus, X } from 'lucide-react';

import InlineCode from '../common/InlineCode';
import { Button } from '../ui/button';
import { CODE_LANGUAGE_OPTIONS } from '../../lib/assessment';
import { formatLocalDateTime } from '../../lib/datetime';
import { cn } from '../../lib/utils';
import { api } from '../../services/api';

const LETTERS = ['A', 'B', 'C', 'D'];
const LANGUAGE_NAMES = Object.fromEntries(CODE_LANGUAGE_OPTIONS);

// The submitted code as plain text: shown while the highlighted viewer loads,
// and instead of it if it cannot load.
const PlainCode = ({ code, label }) => (
  <pre
    aria-label={label}
    className="max-h-[28rem] overflow-auto rounded-lg border border-slate-800 bg-slate-950 p-4 font-mono text-[13px] leading-6 text-slate-100 [contain:inline-size]"
  >
    {code}
  </pre>
);

const CodeViewer = lazy(() => import('./CodeViewer').catch(() => ({ default: PlainCode })));

const OUTCOMES = {
  correct: { label: 'Correct', icon: Check, className: 'bg-emerald-50 text-emerald-800 ring-emerald-200' },
  passed: { label: 'Passed', icon: Check, className: 'bg-emerald-50 text-emerald-800 ring-emerald-200' },
  incorrect: { label: 'Incorrect', icon: X, className: 'bg-red-50 text-red-800 ring-red-200' },
  best: { label: 'Best choice', icon: Check, className: 'bg-emerald-50 text-emerald-800 ring-emerald-200' },
  'not-best': { label: 'Not the best choice', icon: Minus, className: 'bg-amber-50 text-amber-900 ring-amber-200' },
  failed: { label: 'Failed', icon: X, className: 'bg-red-50 text-red-800 ring-red-200' },
  unanswered: { label: 'Not answered', icon: Minus, className: 'bg-slate-100 text-slate-700 ring-slate-200' },
  unknown: { label: 'Result not recorded', icon: Minus, className: 'bg-slate-100 text-slate-700 ring-slate-200' },
  'not-run': { label: 'Not run', icon: Minus, className: 'bg-slate-100 text-slate-700 ring-slate-200' },
};

const Outcome = ({ kind }) => {
  const { label, icon: Icon, className } = OUTCOMES[kind];
  return (
    <span className={cn('inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset', className)}>
      <Icon className="h-3.5 w-3.5" aria-hidden="true" />
      {label}
    </span>
  );
};

const optionNote = (chosen, correct) => {
  if (chosen && correct) return "Candidate's answer, correct";
  if (chosen) return "Candidate's answer";
  if (correct) return 'Correct answer';
  return null;
};

const McqReview = ({ items, sections }) => (
  <div>
    <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
      <h4 className="text-sm font-semibold text-slate-950">Multiple choice</h4>
      <p className="text-xs text-slate-600">
        {sections.mcq_correct} of {sections.mcq_total} correct
        {sections.mcq_total > sections.mcq_answered
          ? `, ${sections.mcq_total - sections.mcq_answered} not answered`
          : ''}
      </p>
    </div>
    {items.length ? (
      <ol className="space-y-3">
        {items.map((item) => (
          <li key={item.number} className="rounded-lg border border-slate-200 p-4">
            <div className="flex items-center justify-between gap-3">
              <p className="text-xs font-medium uppercase tracking-[0.12em] text-slate-600">Question {item.number}</p>
              <Outcome kind={!item.answered ? 'unanswered' : item.is_correct ? 'correct' : 'incorrect'} />
            </div>
            <p className="mt-1 text-sm font-medium leading-6 text-slate-950"><InlineCode text={item.question} /></p>
            <ul className="mt-3 space-y-1.5">
              {item.options.map((option, index) => {
                const chosen = index === item.selected_option;
                const correct = index === item.correct_option;
                const note = optionNote(chosen, correct);
                return (
                  <li
                    key={LETTERS[index]}
                    className={cn(
                      'flex items-start gap-2 rounded-md px-2.5 py-1.5 text-sm',
                      correct && 'bg-emerald-50 text-emerald-950',
                      chosen && !correct && 'bg-red-50 text-red-950',
                      !chosen && !correct && 'text-slate-600',
                    )}
                  >
                    <span className="font-semibold">{LETTERS[index]}.</span>
                    {/* On a phone the note goes under the option, so a long option keeps the full width. */}
                    <span className="flex min-w-0 flex-1 flex-col gap-0.5 sm:flex-row sm:items-start sm:justify-between sm:gap-3">
                      <span className="min-w-0 break-words">{option}</span>
                      {note ? <span className="shrink-0 text-xs font-medium sm:pt-0.5">{note}</span> : null}
                    </span>
                  </li>
                );
              })}
            </ul>
          </li>
        ))}
      </ol>
    ) : (
      <p className="text-sm text-slate-600">This assessment had no multiple-choice questions.</p>
    )}
  </div>
);

const ScenarioReview = ({ items }) => {
  const matched = items.filter((item) => item.answered && item.selected_option === item.best_option).length;
  return (
    <div>
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <h4 className="text-sm font-semibold text-slate-950">Scenarios</h4>
        <p className="text-xs text-slate-600">
          {matched} of {items.length} matched the best response
        </p>
      </div>
      {items.length ? (
        <ol className="space-y-3">
          {items.map((item) => {
            const choice = item.answered ? item.options[item.selected_option] : null;
            const best = item.options[item.best_option];
            const matchedBest = item.answered && item.selected_option === item.best_option;
            return (
              <li key={item.number} className="rounded-lg border border-slate-200 p-4">
                <div className="flex items-center justify-between gap-3">
                  <p className="text-xs font-medium uppercase tracking-[0.12em] text-slate-600">
                    {item.trait.replace(/_/g, ' ')}
                  </p>
                  <Outcome kind={!item.answered ? 'unanswered' : matchedBest ? 'best' : 'not-best'} />
                </div>
                <p className="mt-1 text-sm leading-6 text-slate-950">{item.scenario}</p>
                <dl className="mt-3 grid gap-2 text-sm sm:grid-cols-2">
                  <div>
                    <dt className="text-xs text-slate-600">Candidate chose</dt>
                    <dd className="mt-0.5 text-slate-800">{choice ?? 'Nothing'}</dd>
                  </div>
                  <div>
                    <dt className="text-xs text-slate-600">Best response</dt>
                    <dd className="mt-0.5 text-slate-800">{best ?? 'Not recorded'}</dd>
                  </div>
                </dl>
              </li>
            );
          })}
        </ol>
      ) : (
        <p className="text-sm text-slate-600">This assessment had no scenarios.</p>
      )}
    </div>
  );
};

const Output = ({ label, children }) => (
  <div>
    <dt className="text-xs text-slate-600">{label}</dt>
    <dd>
      <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-md bg-slate-50 px-3 py-2 font-mono text-xs leading-5 text-slate-800">
        {children}
      </pre>
    </dd>
  </div>
);

const testOutcome = (test, coding) => {
  if (!coding.submitted) return 'not-run';
  if (!coding.results_recorded) return 'unknown';
  return test.passed ? 'passed' : 'failed';
};

const TestResult = ({ test, coding }) => {
  const name = test.hidden ? `Hidden test ${test.number}` : `Example ${test.number}`;
  const outcome = testOutcome(test, coding);
  return (
    <li className="rounded-lg border border-slate-200">
      <details open={outcome === 'failed'}>
        <summary className="flex cursor-pointer list-none items-center justify-between gap-3 px-4 py-2.5 text-sm font-medium text-slate-950">
          {name}
          <Outcome kind={outcome} />
        </summary>
        <dl className="space-y-3 border-t border-slate-200 px-4 py-3">
          <Output label="Input">{test.input}</Output>
          <Output label="Expected">{test.expected}</Output>
          {coding.results_recorded ? (
            <>
              <Output label="Returned">{test.output ?? 'Nothing: the function did not return'}</Output>
              {test.stdout ? <Output label="Printed">{test.stdout}</Output> : null}
              {test.stderr ? <Output label="Errors">{test.stderr}</Output> : null}
              {test.message ? (
                <div>
                  <dt className="text-xs text-slate-600">Runner</dt>
                  <dd className="mt-0.5 text-sm text-slate-800">{test.message}</dd>
                </div>
              ) : null}
            </>
          ) : null}
        </dl>
      </details>
    </li>
  );
};

const tally = ({ passed, total }, coding) => {
  if (!coding.submitted) return `${total} not run`;
  if (passed == null) return `${total} (results not recorded)`;
  return `${passed} of ${total} passed`;
};

const CodingReview = ({ coding, sections }) => {
  const languageName = LANGUAGE_NAMES[coding.language] || coding.language;
  const codeLabel = `Submitted ${languageName || ''} code`.replace(/\s+/g, ' ');
  return (
    <div>
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <h4 className="text-sm font-semibold text-slate-950">Coding: {coding.problem.title}</h4>
        <p className="text-xs text-slate-600">
          {sections.coding_tests_passed ?? 0} of {sections.coding_tests_total ?? 0} tests passed
        </p>
      </div>
      {coding.submitted ? (
        <div className="space-y-3">
          <dl className="grid gap-3 text-sm sm:grid-cols-4">
            <div>
              <dt className="text-xs text-slate-600">Language</dt>
              <dd className="mt-0.5 text-slate-950">{languageName}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-600">Submitted</dt>
              <dd className="mt-0.5 text-slate-950">{formatLocalDateTime(coding.submitted_at) || 'Not recorded'}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-600">Examples</dt>
              <dd className="mt-0.5 text-slate-950">{tally(coding.examples, coding)}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-600">Hidden tests</dt>
              <dd className="mt-0.5 text-slate-950">{tally(coding.hidden_tests, coding)}</dd>
            </div>
          </dl>
          <Suspense fallback={<PlainCode code={coding.code} label={codeLabel} />}>
            <CodeViewer code={coding.code} language={coding.language} label={codeLabel} />
          </Suspense>
          {!coding.results_recorded ? (
            <p className="text-xs leading-5 text-slate-600">
              This solution was saved before each test&apos;s result was kept, so only the totals are known.
            </p>
          ) : null}
        </div>
      ) : (
        <p className="rounded-lg border border-dashed border-slate-300 px-4 py-3 text-sm text-slate-600">
          No code was submitted, so the coding section scores 0.
        </p>
      )}
      {coding.tests.length ? (
        <ol className="mt-3 space-y-2" aria-label="Test results">
          {coding.tests.map((test) => <TestResult key={test.number} test={test} coding={coding} />)}
        </ol>
      ) : null}
    </div>
  );
};

// Every answer and the submitted code of a finished assessment, loaded when
// the reviewer asks for it.
const AssessmentReview = ({ assessmentId }) => {
  const [state, setState] = useState({ status: 'idle', review: null, error: null });

  const load = async () => {
    setState({ status: 'loading', review: null, error: null });
    try {
      const res = await api.get(`/api/interviewer/assessments/${assessmentId}/review`);
      setState({ status: 'loaded', review: res.data.data, error: null });
    } catch (err) {
      setState({
        status: 'failed',
        review: null,
        error: err?.response?.data?.message || 'The answers could not be loaded.',
      });
    }
  };

  const { status, review, error } = state;
  return (
    <section aria-labelledby="answer-review-heading">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <ListChecks className="h-4 w-4 text-slate-600" aria-hidden="true" />
          <h3 id="answer-review-heading" className="text-sm font-semibold text-slate-950">
            Answers and code
          </h3>
        </div>
        {status === 'idle' || status === 'loading' ? (
          <Button type="button" size="sm" variant="outline" onClick={load} disabled={status === 'loading'}>
            {status === 'loading' ? <LoaderCircle className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" /> : null}
            {status === 'loading' ? 'Loading answers' : 'Show answers and code'}
          </Button>
        ) : null}
      </div>

      {status === 'idle' || status === 'loading' ? (
        <p className="text-sm text-slate-600">
          See each question with the candidate&apos;s answer, their scenario choices, and the code they submitted with
          every test&apos;s result.
        </p>
      ) : null}

      {status === 'failed' ? (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800">
          {error}
          <Button type="button" size="sm" variant="outline" onClick={load}>
            Try again
          </Button>
        </div>
      ) : null}

      {review ? (
        <div className="space-y-7">
          <McqReview items={review.mcq} sections={review.sections} />
          <ScenarioReview items={review.psychometric} />
          {review.coding ? <CodingReview coding={review.coding} sections={review.sections} /> : null}
        </div>
      ) : null}
    </section>
  );
};

export default AssessmentReview;

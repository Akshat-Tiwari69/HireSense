import { memo, useCallback, useEffect, useRef, useState } from 'react';
import { Loader2, Plus, Trash2 } from 'lucide-react';

import { useToast } from '../../../hooks/use-toast';
import { questionProblem, questionsForm, questionsPayload, newQuestion } from '../../../lib/questionBank';
import { api } from '../../../services/api';
import { Button } from '../../ui/button';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '../../ui/dialog';
import { Input } from '../../ui/input';
import { Label } from '../../ui/label';

const FIELD = 'w-full rounded-lg border border-input bg-background px-3 py-2 text-sm text-foreground shadow-sm outline-none transition-colors placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2';

const describeStatistics = ({ served, answered, correct_percent: correct, average_seconds: seconds }) => [
  `Given to ${served} ${served === 1 ? 'candidate' : 'candidates'}`,
  answered ? `${correct}% of ${answered} ${answered === 1 ? 'answer' : 'answers'} correct` : 'no answers yet',
  seconds ? `${seconds} seconds on average` : null,
].filter(Boolean).join(', ');

// Memoized: a bank holds up to 200 questions, and typing changes only one.
const QuestionFields = memo(({ question, number, onChange, onRemove }) => {
  const id = `bank-question-${question.id}`;
  const problem = questionProblem(question);
  const set = (changes) => onChange(question.id, changes);

  return (
    <fieldset className={`space-y-3 rounded-lg border p-4 ${problem ? 'border-amber-300 bg-amber-50/50' : 'bg-slate-50/60'}`}>
      <legend className="sr-only">Question {number}</legend>
      <div className="flex items-center justify-between gap-3">
        <Label htmlFor={id}>Question {number}</Label>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="text-red-600 hover:bg-red-50 hover:text-red-700"
          aria-label={`Delete question ${number}`}
          title="Delete question"
          onClick={() => onRemove(question.id)}
        >
          <Trash2 />
        </Button>
      </div>
      <textarea
        id={id}
        rows={2}
        maxLength={2000}
        className={FIELD}
        value={question.question}
        aria-describedby={problem ? `${id}-problem` : undefined}
        onChange={(event) => set({ question: event.target.value })}
      />
      <div className="grid gap-2 sm:grid-cols-2">
        {question.options.map((option, index) => {
          const letter = String.fromCharCode(65 + index);
          return (
            <div key={letter} className="flex items-center gap-2">
              <input
                type="radio"
                name={`${id}-answer`}
                className="h-4 w-4 shrink-0 accent-primary"
                checked={question.correct_index === index}
                aria-label={`Option ${letter} is the correct answer to question ${number}`}
                onChange={() => set({ correct_index: index })}
              />
              <Input
                value={option}
                maxLength={500}
                aria-label={`Question ${number}, option ${letter}`}
                onChange={(event) => set({
                  options: question.options.map((text, position) => (position === index ? event.target.value : text)),
                })}
              />
            </div>
          );
        })}
      </div>
      {problem ? <p id={`${id}-problem`} className="text-xs font-medium text-amber-900">{problem}</p> : null}
      {question.statistics ? <p className="text-xs text-muted-foreground">{describeStatistics(question.statistics)}</p> : null}
    </fieldset>
  );
});
QuestionFields.displayName = 'QuestionFields';

const Choices = ({ legend, empty, items, chosen, onChange }) => (
  <fieldset className="rounded-lg border p-4">
    <legend className="px-1 text-sm font-medium text-foreground">{legend}</legend>
    {items.length ? (
      <div className="max-h-40 space-y-2 overflow-y-auto">
        {items.map(({ id, name }) => (
          <label key={id} className="flex items-start gap-2 text-sm">
            <input
              type="checkbox"
              className="mt-0.5 h-4 w-4 shrink-0 accent-primary"
              checked={chosen.includes(id)}
              onChange={(event) => onChange(
                event.target.checked ? [...chosen, id] : chosen.filter((item) => item !== id),
              )}
            />
            {name}
          </label>
        ))}
      </div>
    ) : <p className="text-sm text-muted-foreground">{empty}</p>}
  </fieldset>
);

/** Items to choose from, including an attached one that the page has not loaded. */
const withAttached = (items, attached) => [
  ...items, ...attached.filter(({ id }) => !items.some((item) => item.id === id)),
];

/** Review a question bank: correct it, attach it to roles and sectors, and activate it (#87). */
const QuestionBankDialog = ({ bankId, jobs, sectors, onClose, onSaved }) => {
  const { toast } = useToast();
  const [bank, setBank] = useState(null);
  const [questions, setQuestions] = useState([]);
  const [jobIds, setJobIds] = useState([]);
  const [sectorIds, setSectorIds] = useState([]);
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const addButtonRef = useRef(null);

  useEffect(() => {
    let current = true;
    api.get(`/api/admin/question-bank/${bankId}`).then(({ data: { data } }) => {
      if (!current) return;
      setBank(data);
      setQuestions(questionsForm(data.parsed_questions));
      setJobIds(data.jobs.map(({ id }) => id));
      setSectorIds(data.sectors.map(({ id }) => id));
    }).catch(() => {
      if (current) setError('The question bank could not be loaded.');
    });
    return () => { current = false; };
  }, [bankId]);

  const changeQuestion = useCallback((id, changes) => {
    setDirty(true);
    setQuestions((current) => current.map((item) => (item.id === id ? { ...item, ...changes, statistics: null } : item)));
  }, []);
  const removeQuestion = useCallback((id) => {
    setDirty(true);
    setQuestions((current) => current.filter((item) => item.id !== id));
    // The pressed button is gone; without this the focus would be lost.
    addButtonRef.current?.focus();
  }, []);
  const choose = (setter) => (ids) => {
    setDirty(true);
    setter(ids);
  };

  const close = () => {
    if (saving || (dirty && !window.confirm('Close without saving your changes?'))) return;
    onClose();
  };

  const save = async (isActive) => {
    setSaving(true);
    setError('');
    try {
      await api.put(`/api/admin/question-bank/${bankId}`, {
        questions: questionsPayload(questions),
        job_ids: jobIds,
        sector_ids: sectorIds,
        is_active: isActive,
      });
      toast({ title: isActive ? 'Question bank saved and active' : 'Question bank saved' });
      onSaved();
      onClose();
    } catch (failure) {
      setError(failure.response?.data?.message || 'The question bank could not be saved.');
      setSaving(false);
    }
  };

  const unfinished = questions.filter(questionProblem).length;
  const ready = questions.length > 0 && !unfinished;

  return (
    <Dialog open onOpenChange={(open) => { if (!open) close(); }}>
      <DialogContent className="max-w-3xl">
        <DialogHeader>
          <DialogTitle className="break-all pr-6">{bank?.filename || 'Question bank'}</DialogTitle>
          <DialogDescription>
            Check each question and its marked answer, then choose the roles that use this bank. Assessments already
            prepared keep the questions they have.
          </DialogDescription>
        </DialogHeader>

        {!bank && !error ? (
          <div className="flex min-h-40 items-center justify-center text-muted-foreground" role="status">
            <Loader2 className="mr-2 h-5 w-5 animate-spin" />
            Loading questions
          </div>
        ) : null}

        {bank ? (
          <div className="space-y-5">
            <div className="grid gap-4 sm:grid-cols-2">
              <Choices
                legend="Use for these roles"
                empty="There are no open roles."
                items={withAttached(jobs, bank.jobs)}
                chosen={jobIds}
                onChange={choose(setJobIds)}
              />
              <Choices
                legend="Use for every role in these sectors"
                empty="There are no sectors."
                items={withAttached(sectors, bank.sectors)}
                chosen={sectorIds}
                onChange={choose(setSectorIds)}
              />
            </div>
            {!jobIds.length && !sectorIds.length ? (
              <p className="text-sm text-muted-foreground">Until you choose a role or a sector, no assessment uses this bank.</p>
            ) : null}

            <section className="space-y-3" aria-label="Questions">
              {questions.map((question, index) => (
                <QuestionFields
                  key={question.id}
                  question={question}
                  number={index + 1}
                  onChange={changeQuestion}
                  onRemove={removeQuestion}
                />
              ))}
              <Button
                ref={addButtonRef}
                type="button"
                variant="outline"
                disabled={questions.length >= 200}
                onClick={() => {
                  setDirty(true);
                  setQuestions((current) => [...current, newQuestion()]);
                }}
              >
                <Plus />
                Add question
              </Button>
            </section>

            {bank.raw_text_preview ? (
              <details className="rounded-lg border bg-card p-3 text-xs text-muted-foreground">
                <summary className="cursor-pointer font-medium text-foreground">Start of the document&apos;s text</summary>
                <pre className="mt-3 max-h-48 overflow-auto whitespace-pre-wrap rounded-md bg-slate-50 p-3 font-mono text-xs" tabIndex={0}>{bank.raw_text_preview}</pre>
              </details>
            ) : null}
          </div>
        ) : null}

        {error ? <p role="alert" className="text-sm font-medium text-red-700">{error}</p> : null}
        <DialogFooter className="items-center border-t pt-5">
          {bank ? (
            <p className="mr-auto text-sm text-muted-foreground" role="status">
              {unfinished
                ? `${unfinished} of ${questions.length} ${unfinished === 1 ? 'needs' : 'need'} a fix`
                : `${questions.length} ${questions.length === 1 ? 'question' : 'questions'} ready`}
            </p>
          ) : null}
          <Button type="button" variant="outline" onClick={close} disabled={saving}>Cancel</Button>
          {bank && !bank.is_active ? (
            <Button type="button" variant="outline" onClick={() => save(false)} disabled={saving}>Save for later</Button>
          ) : null}
          {bank ? (
            <Button type="button" onClick={() => save(true)} disabled={saving || !ready}>
              {saving ? <Loader2 className="animate-spin" /> : null}
              {bank.is_active ? 'Save changes' : 'Approve and activate'}
            </Button>
          ) : null}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};

export default QuestionBankDialog;

import { useId, useState } from 'react';
import { Loader2 } from 'lucide-react';

import { Button } from '../ui/button';
import { Label } from '../ui/label';
import { RadioGroup, RadioGroupItem } from '../ui/radio-group';
import { formatLocalDateTime } from '../../lib/datetime';
import { MAX_VERDICT_NOTES, NOTES_REQUIRED, VERDICTS, VERDICT_OPTIONS } from '../../lib/integrity';
import { cn } from '../../lib/utils';
import { api } from '../../services/api';

const RecordedVerdict = ({ verdict }) => {
  const known = verdict && VERDICTS[verdict.verdict];
  if (!known) return <p className="text-sm text-slate-500">No verdict was recorded.</p>;
  return (
    <div className="space-y-1.5 text-sm">
      <p className="font-medium text-slate-950">{known.label}</p>
      {verdict.notes ? <p className="whitespace-pre-line break-words leading-6 text-slate-600">{verdict.notes}</p> : null}
    </div>
  );
};

// The proctor's conclusion about a session, which the hiring reviewer sees
// next to its integrity events (#66). It can change until the decision.
const SessionVerdictForm = ({ assessmentId, verdict, assessmentStatus, decisionRecorded, onSaved }) => {
  const id = useId();
  const [choice, setChoice] = useState(verdict?.verdict || '');
  const [notes, setNotes] = useState(verdict?.notes || '');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [current, setCurrent] = useState(verdict || null);
  const [savedAt, setSavedAt] = useState(null);

  const heading = (
    <div>
      <h3 id={`${id}-heading`} className="text-sm font-semibold text-slate-950">Session verdict</h3>
      <p className="mt-1 text-xs leading-5 text-slate-500">
        The hiring reviewer sees your verdict and notes next to these events before deciding.
      </p>
    </div>
  );

  if (assessmentStatus !== 'completed') {
    return (
      <section aria-labelledby={`${id}-heading`} className="space-y-3">
        {heading}
        <p className="text-sm text-slate-600">You can record a verdict once the session has ended.</p>
      </section>
    );
  }

  if (decisionRecorded) {
    return (
      <section aria-labelledby={`${id}-heading`} className="space-y-3">
        {heading}
        <RecordedVerdict verdict={current} />
        <p className="text-xs leading-5 text-slate-500">
          The hiring decision has been recorded, so the verdict can no longer change.
        </p>
      </section>
    );
  }

  const notesRequired = NOTES_REQUIRED.has(choice);
  const unchanged = current
    && current.verdict === choice
    && (current.notes || '') === notes.trim();

  const submit = async (event) => {
    event.preventDefault();
    if (!choice) {
      setError('Choose a verdict.');
      return;
    }
    if (notesRequired && !notes.trim()) {
      setError('Say what the hiring reviewer should look at.');
      return;
    }
    setSaving(true);
    setError('');
    try {
      const response = await api.put(`/api/proctor/assessments/${assessmentId}/verdict`, {
        verdict: choice,
        notes,
      });
      const saved = response.data?.data || null;
      setCurrent(saved);
      setNotes(saved?.notes || '');
      setSavedAt(saved?.recorded_at || new Date().toISOString());
      onSaved?.(saved);
    } catch (requestError) {
      setError(requestError?.response?.data?.message || 'The verdict could not be saved. Try again.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <form aria-labelledby={`${id}-heading`} className="space-y-4" onSubmit={submit} noValidate>
      {heading}
      <RadioGroup
        value={choice}
        onValueChange={(value) => {
          setChoice(value);
          setError('');
          setSavedAt(null);
        }}
        aria-label="Verdict"
        className="gap-2 sm:grid-cols-3"
      >
        {VERDICT_OPTIONS.map((value) => {
          const optionId = `${id}-${value}`;
          return (
            <Label
              key={value}
              htmlFor={optionId}
              className={cn(
                'flex cursor-pointer items-start gap-3 rounded-lg border p-3 text-sm font-normal leading-5 transition-colors',
                choice === value
                  ? 'border-blue-500 bg-blue-50/70 text-slate-950'
                  : 'border-slate-200 bg-white text-slate-700 hover:border-slate-300 hover:bg-slate-50',
              )}
            >
              <RadioGroupItem id={optionId} value={value} className="mt-0.5" />
              <span>
                <span className="block font-medium text-slate-950">{VERDICTS[value].label}</span>
                <span className="mt-0.5 block text-xs text-slate-500">{VERDICTS[value].description}</span>
              </span>
            </Label>
          );
        })}
      </RadioGroup>
      <div className="space-y-2">
        <Label htmlFor={`${id}-notes`} className="text-sm font-medium text-slate-800">
          Notes for the hiring reviewer {notesRequired ? '(required)' : '(optional)'}
        </Label>
        <textarea
          id={`${id}-notes`}
          value={notes}
          onChange={(event) => {
            setNotes(event.target.value);
            setSavedAt(null);
          }}
          maxLength={MAX_VERDICT_NOTES}
          rows={3}
          aria-required={notesRequired}
          placeholder="For example: the second face was a poster on the wall behind the candidate."
          className="w-full resize-y rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-sm text-slate-950 outline-none transition focus:border-blue-500 focus:ring-2 focus:ring-blue-100"
        />
      </div>
      {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
      <div className="flex flex-wrap items-center gap-3">
        <Button type="submit" disabled={saving || unchanged}>
          {saving ? <Loader2 className="animate-spin motion-reduce:animate-none" aria-hidden="true" /> : null}
          {current ? 'Update verdict' : 'Save verdict'}
        </Button>
        <p role="status" className="text-xs text-slate-500">
          {savedAt ? `Saved ${formatLocalDateTime(savedAt)}. The hiring reviewer can see it now.` : ''}
        </p>
      </div>
    </form>
  );
};

export default SessionVerdictForm;

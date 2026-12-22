import { useState } from 'react';

import { SETTING_LIMITS, assessmentSettings, describeAssessment } from '../../../lib/assessmentSettings';
import { Input } from '../../ui/input';
import { Label } from '../../ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../../ui/select';

const fieldId = (name) => `job-assessment-${name.replaceAll('_', '-')}`;

const NumberField = ({ name, label, hint, settings, set }) => {
  const [min, max] = SETTING_LIMITS[name];
  return (
    <div className="space-y-2">
      <Label htmlFor={fieldId(name)}>{label}</Label>
      <Input
        id={fieldId(name)}
        type="number"
        min={min}
        max={max}
        step="1"
        required
        value={settings[name]}
        onChange={(event) => set(name, event.target.value)}
        aria-describedby={hint ? `${fieldId(name)}-hint` : undefined}
      />
      {hint ? <p id={`${fieldId(name)}-hint`} className="text-xs text-muted-foreground">{hint}</p> : null}
    </div>
  );
};

const ChoiceField = ({ name, label, options, settings, set }) => (
  <div className="space-y-2">
    <Label htmlFor={fieldId(name)}>{label}</Label>
    <Select value={settings[name]} onValueChange={(value) => set(name, value)}>
      <SelectTrigger id={fieldId(name)}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent position="popper" sideOffset={4}>
        {options.map(([value, text]) => <SelectItem key={value} value={value}>{text}</SelectItem>)}
      </SelectContent>
    </Select>
  </div>
);

const DIFFICULTIES = [['easy', 'Easy'], ['medium', 'Medium'], ['hard', 'Hard']];

const bankCount = ({ mcq_count: count, bank_share: share }) => (
  Math.floor(((parseInt(count, 10) || 0) * (parseInt(share, 10) || 0) + 50) / 100)
);

const rest = (share) => Math.min(100, Math.max(0, 100 - (parseInt(share, 10) || 0)));

/** The part of the role form that sets how its assessments are run and scored (#88). */
const JobAssessmentSettings = ({ settings: value, onChange }) => {
  const [open, setOpen] = useState(false);
  const settings = assessmentSettings(value);
  const set = (name, next) => onChange({ ...settings, [name]: next });
  const field = { settings, set };

  return (
    <details
      className="rounded-xl border bg-slate-50/60 p-4 sm:p-5"
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
      // The browser can only point at a wrong value the person can see.
      onInvalidCapture={() => setOpen(true)}
    >
      <summary className="cursor-pointer rounded font-semibold text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
        Assessment
        <span className="mt-1 block text-sm font-normal text-muted-foreground">{describeAssessment(settings)}</span>
      </summary>

      <div className="mt-5 space-y-5">
        <p className="text-sm text-muted-foreground">
          Changes apply to assessments scheduled from now on. Ones already scheduled or taken keep the settings they had.
        </p>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <NumberField {...field} name="duration_minutes" label="Time limit (minutes)" />
          <NumberField {...field} name="mcq_count" label="Multiple-choice questions" />
          <NumberField {...field} name="scenario_count" label="Work style scenarios" hint="0 leaves the section out." />
          <ChoiceField {...field} name="mcq_difficulty" label="Question difficulty" options={[['mixed', 'Mixed'], ...DIFFICULTIES]} />
          <ChoiceField
            {...field}
            name="coding"
            label="Coding exercise"
            options={[['optional', 'Interviewer decides'], ['always', 'Always'], ['never', 'Never']]}
          />
          <ChoiceField {...field} name="coding_difficulty" label="Coding difficulty" options={DIFFICULTIES} />
        </div>
        <NumberField
          {...field}
          name="bank_share"
          label="Questions from question banks (%)"
          hint={`${bankCount(settings)} of ${parseInt(settings.mcq_count, 10) || 0} come from the banks attached to this role or its sector, and the rest are written for each candidate. Attach banks in the Questions tab.`}
        />
        <div className="grid gap-4 sm:grid-cols-2">
          <NumberField
            {...field}
            name="technical_weight"
            label="Technical share of the overall score (%)"
            hint={`Work style counts for the other ${rest(settings.technical_weight)}%.`}
          />
          <NumberField
            {...field}
            name="mcq_weight"
            label="Multiple-choice share of the technical score (%)"
            hint={`Coding counts for the other ${rest(settings.mcq_weight)}%, when there is an exercise.`}
          />
          <NumberField {...field} name="hire_threshold" label="Recommend hiring from (%)" />
          <NumberField {...field} name="review_threshold" label="Recommend an interview from (%)" hint="Must be lower than the hiring score." />
        </div>
        <label htmlFor={fieldId('proctoring')} className="flex items-start gap-3 text-sm">
          <input
            id={fieldId('proctoring')}
            type="checkbox"
            className="mt-0.5 h-4 w-4 shrink-0 accent-primary"
            checked={settings.proctoring}
            onChange={(event) => set('proctoring', event.target.checked)}
          />
          <span>
            <span className="block font-medium text-foreground">Proctor the assessment</span>
            <span className="block text-muted-foreground">Camera, face and tab checks, with a proctor watching when one is assigned.</span>
          </span>
        </label>
      </div>
    </details>
  );
};

export default JobAssessmentSettings;

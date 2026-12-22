const list = (skills) => (Array.isArray(skills) && skills.length ? skills.join(', ') : 'None');
const years = (value) => `${value} ${Number(value) === 1 ? 'year' : 'years'}`;

/** What a match score is made of, so a person can check it before relying on it. */
const ScoreBreakdown = ({ breakdown, score }) => {
  const {
    rule_score: ruleScore, ai_reason: aiReason, matched_skills: matched, missing_skills: missing,
    experience, min_experience: minimum, experience_gap: gap, blind,
  } = breakdown;

  return (
    <div className="mt-4 rounded-xl border border-slate-200 bg-white p-5 text-sm leading-6">
      <h4 className="font-semibold text-slate-950">How the score was made</h4>
      <dl className="mt-3 grid gap-x-6 gap-y-3 sm:grid-cols-[10rem_1fr]">
        <dt className="text-slate-600">Required skills found</dt>
        <dd className="text-slate-950">{list(matched)}</dd>
        <dt className="text-slate-600">Required skills missing</dt>
        <dd className="text-slate-950">{list(missing)}</dd>
        <dt className="text-slate-600">Experience</dt>
        <dd className="text-slate-950">
          {`${years(experience)} found, ${years(minimum)} required`}
          {gap > 0 ? ` (${years(gap)} short)` : ''}
        </dd>
        <dt className="text-slate-600">Skills and experience</dt>
        <dd className="font-medium tabular-nums text-slate-950">{Math.round(ruleScore)}%</dd>
        <dt className="text-slate-600">AI review</dt>
        <dd className="text-slate-950">
          {aiReason
            ? `Final score ${Math.round(score)}%. ${aiReason}`
            : 'Not used. The score comes from skills and experience alone.'}
        </dd>
      </dl>
      <p className="mt-4 border-t border-slate-200 pt-3 text-xs leading-5 text-slate-600">
        {blind && aiReason ? 'The AI did not see the name, contact details, age or gender. ' : ''}
        A low score never rejects anyone. Check the resume before you decide.
      </p>
    </div>
  );
};

export default ScoreBreakdown;

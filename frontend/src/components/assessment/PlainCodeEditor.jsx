import { MAX_CODE_LENGTH } from '../../lib/codeDrafts';

// Shown only if the code editor cannot be downloaded, so the candidate can
// still write and save a solution.
const PlainCodeEditor = ({ value, onChange, label }) => (
  <textarea
    data-code-editor="true"
    value={value}
    onChange={(event) => onChange(event.target.value)}
    spellCheck="false"
    maxLength={MAX_CODE_LENGTH}
    aria-label={label}
    className="block h-full w-full resize-none border-0 bg-slate-950 px-4 py-4 font-mono text-[13px] leading-6 text-slate-100 outline-none focus:ring-2 focus:ring-inset focus:ring-blue-500"
  />
);

export default PlainCodeEditor;

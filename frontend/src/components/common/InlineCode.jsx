/** Text whose `backticked` parts are code, as question writers type them. */
const InlineCode = ({ text }) => String(text ?? '').split(/(`[^`\n]+`)/).map((part, index) => (
  part.length > 2 && part.startsWith('`') && part.endsWith('`')
    ? <code key={index} className="rounded bg-slate-100 px-1 py-0.5 font-mono text-[0.92em] text-slate-900">{part.slice(1, -1)}</code>
    : part
));

export default InlineCode;

// Prints Vitest's coverage-summary.json as a Markdown table for the run's summary page.
import { readFileSync } from 'node:fs';
import path from 'node:path';

const { total, ...files } = JSON.parse(readFileSync(process.argv[2], 'utf8'));
const KINDS = ['lines', 'branches', 'functions', 'statements'];
const row = (name, summary) => `| ${name} | ${KINDS.map((kind) => `${summary[kind].pct}%`).join(' | ')} |`;

console.log([
  '## Frontend coverage',
  '',
  '| File | Lines | Branches | Functions | Statements |',
  '|---|---:|---:|---:|---:|',
  ...Object.entries(files).map(([file, summary]) => row(path.relative(process.cwd(), file), summary)),
  row('**Total**', total),
].join('\n'));

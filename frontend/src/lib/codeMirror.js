// What the candidate's code editor and the reviewer's code viewer share. Only
// lazily loaded modules import this file, so CodeMirror downloads only when
// code is on screen.

// Each language's grammar is its own download, fetched for the language in
// use. It brings highlighting, indentation and bracket rules (no autocomplete).
export const LANGUAGES = {
  python: () => import('@codemirror/lang-python').then((module) => module.pythonLanguage),
  javascript: () => import('@codemirror/lang-javascript').then((module) => module.javascriptLanguage),
};

// The dark code theme, as an EditorView.theme() spec.
export const CODE_THEME = {
  '&': { height: '100%', fontSize: '13px', backgroundColor: '#020617' },
  '.cm-scroller': {
    fontFamily: '"Cascadia Code", "SFMono-Regular", Consolas, monospace',
    lineHeight: '1.5rem',
  },
  '.cm-gutters': { backgroundColor: '#020617', borderRight: '1px solid #1e293b' },
  '.cm-content': { padding: '12px 0' },
  '&.cm-focused': { outline: '2px solid #3b82f6', outlineOffset: '-2px' },
};

// The coding exercise editor (CodeMirror 6). CodingSection loads this module
// lazily, so its code only downloads when a candidate opens the coding section.
import { useEffect, useId, useRef } from 'react';
import { closeBrackets, closeBracketsKeymap } from '@codemirror/autocomplete';
import { defaultKeymap, history, historyKeymap, indentWithTab } from '@codemirror/commands';
import { bracketMatching, indentOnInput, indentUnit } from '@codemirror/language';
import { Annotation, Compartment, EditorState, Prec, Transaction } from '@codemirror/state';
import { oneDark } from '@codemirror/theme-one-dark';
import {
  EditorView,
  drawSelection,
  highlightActiveLine,
  highlightActiveLineGutter,
  keymap,
  lineNumbers,
} from '@codemirror/view';

import { MAX_CODE_LENGTH } from '../../lib/codeDrafts';

// Each language's grammar is its own download, fetched for the language in
// use. It brings highlighting, indentation and bracket rules (no autocomplete).
const LANGUAGES = {
  python: () => import('@codemirror/lang-python').then((module) => module.pythonLanguage),
  javascript: () => import('@codemirror/lang-javascript').then((module) => module.javascriptLanguage),
};

// Holds the grammar, which arrives after the editor is created.
const languageSlot = new Compartment();

// Marks the editor's own copy of a value set from outside, such as a restored
// draft, so it is neither reported back nor undoable.
const externalValue = Annotation.define();

const editorTheme = Prec.highest(EditorView.theme({
  '&': { height: '100%', fontSize: '13px', backgroundColor: '#020617' },
  '.cm-scroller': {
    fontFamily: '"Cascadia Code", "SFMono-Regular", Consolas, monospace',
    lineHeight: '1.5rem',
  },
  '.cm-gutters': { backgroundColor: '#020617', borderRight: '1px solid #1e293b' },
  '.cm-content': { padding: '12px 0' },
  '&.cm-focused': { outline: '2px solid #3b82f6', outlineOffset: '-2px' },
}, { dark: true }));

const CodeEditor = ({ value, onChange, language, label }) => {
  const hintId = useId();
  const hostRef = useRef(null);
  const viewRef = useRef(null);
  const onChangeRef = useRef(onChange);

  useEffect(() => {
    onChangeRef.current = onChange;
  }, [onChange]);

  useEffect(() => {
    const view = new EditorView({
      parent: hostRef.current,
      state: EditorState.create({
        doc: value,
        extensions: [
          lineNumbers(),
          highlightActiveLineGutter(),
          history(),
          drawSelection(),
          indentOnInput(),
          bracketMatching(),
          closeBrackets(),
          highlightActiveLine(),
          indentUnit.of('    '),
          EditorState.tabSize.of(4),
          // Tab indents and Shift-Tab outdents. Keyboard users leave the
          // editor with Escape then Tab (CodeMirror's tab focus mode), or
          // toggle that mode with Ctrl-M (Shift-Alt-M on macOS).
          keymap.of([...closeBracketsKeymap, ...defaultKeymap, ...historyKeymap, indentWithTab]),
          languageSlot.of([]),
          EditorState.changeFilter.of((transaction) => transaction.newDoc.length <= MAX_CODE_LENGTH),
          EditorView.updateListener.of((update) => {
            if (!update.docChanged) return;
            if (update.transactions.some((transaction) => transaction.annotation(externalValue))) return;
            onChangeRef.current?.(update.state.doc.toString());
          }),
          EditorView.contentAttributes.of({
            'aria-label': label,
            'aria-describedby': hintId,
            'data-code-editor': 'true',
            autocapitalize: 'off',
            autocorrect: 'off',
            spellcheck: 'false',
          }),
          oneDark,
          editorTheme,
        ],
      }),
    });
    viewRef.current = view;
    let active = true;
    LANGUAGES[language]?.()
      .then((support) => {
        if (active) view.dispatch({ effects: languageSlot.reconfigure(support) });
      })
      // Without its grammar the editor still works, as plain text.
      .catch(() => {});
    return () => {
      active = false;
      view.destroy();
      viewRef.current = null;
    };
    // The editor is created once per mount; CodingSection remounts it when the
    // language changes, and the effect below applies outside value changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const view = viewRef.current;
    if (!view) return;
    const current = view.state.doc.toString();
    if (value === current) return;
    view.dispatch({
      changes: { from: 0, to: current.length, insert: value },
      annotations: [externalValue.of(true), Transaction.addToHistory.of(false)],
      filter: false,
    });
  }, [value]);

  return (
    <div className="flex h-full flex-col">
      <div ref={hostRef} className="min-h-0 flex-1" />
      <p id={hintId} className="shrink-0 border-t border-slate-800 px-4 py-2 text-xs text-slate-400">
        Tab indents. To leave the editor with the keyboard, press Esc, then Tab.
      </p>
    </div>
  );
};

export default CodeEditor;

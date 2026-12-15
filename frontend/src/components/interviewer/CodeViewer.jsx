// Read-only, highlighted code for reviewers (CodeMirror 6). AssessmentReview
// loads this module lazily, so CodeMirror downloads only when code is shown.
import { useEffect, useRef } from 'react';
import { Compartment, EditorState, Prec } from '@codemirror/state';
import { oneDark } from '@codemirror/theme-one-dark';
import { EditorView, lineNumbers } from '@codemirror/view';

import { CODE_THEME, LANGUAGES } from '../../lib/codeMirror';

// Holds the grammar, which arrives after the viewer is created.
const languageSlot = new Compartment();

const viewerTheme = Prec.highest(EditorView.theme({
  ...CODE_THEME,
  '&': { ...CODE_THEME['&'], height: 'auto', maxHeight: '28rem' },
}, { dark: true }));

const CodeViewer = ({ code, language, label }) => {
  const hostRef = useRef(null);

  useEffect(() => {
    // Read-only but focusable, so keyboard users can move through the code
    // and select it; Tab moves on to the next control.
    const view = new EditorView({
      parent: hostRef.current,
      state: EditorState.create({
        doc: code,
        extensions: [
          lineNumbers(),
          EditorState.readOnly.of(true),
          languageSlot.of([]),
          EditorView.contentAttributes.of({ 'aria-label': label }),
          oneDark,
          viewerTheme,
        ],
      }),
    });
    let active = true;
    LANGUAGES[language]?.()
      .then((support) => {
        if (active) view.dispatch({ effects: languageSlot.reconfigure(support) });
      })
      // Without its grammar the code still shows, as plain text.
      .catch(() => {});
    return () => {
      active = false;
      view.destroy();
    };
  }, [code, language, label]);

  // inline-size containment keeps long lines from widening the page: they
  // scroll inside the viewer.
  return <div ref={hostRef} className="overflow-hidden rounded-lg border border-slate-800 [contain:inline-size]" />;
};

export default CodeViewer;

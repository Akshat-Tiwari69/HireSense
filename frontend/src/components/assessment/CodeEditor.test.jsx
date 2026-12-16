import { fireEvent, render, screen } from '@testing-library/react';
import { EditorView } from '@codemirror/view';
import { describe, expect, it, vi } from 'vitest';

import CodeEditor from './CodeEditor';
import { MAX_CODE_LENGTH } from '../../lib/codeDrafts';

const renderEditor = (props = {}) => {
  const onChange = vi.fn();
  const utils = render(
    <CodeEditor value="def solve():" onChange={onChange} language="python" label="Code solution" {...props} />,
  );
  const content = screen.getByRole('textbox', { name: 'Code solution' });
  return { ...utils, onChange, content, view: EditorView.findFromDOM(content) };
};

const pressKey = (element, key, keyCode) => fireEvent.keyDown(element, { key, keyCode, code: key });

describe('CodeEditor', () => {
  it('is a labelled text box that explains how to leave it', () => {
    const { content } = renderEditor();

    expect(content).toHaveAttribute('aria-describedby');
    const hint = document.getElementById(content.getAttribute('aria-describedby'));
    expect(hint).toHaveTextContent('Tab indents. To leave the editor with the keyboard, press Esc, then Tab.');
    expect(content).toHaveTextContent('def solve():');
  });

  it('reports what the candidate types', () => {
    const { onChange, view } = renderEditor();

    view.dispatch({ changes: { from: view.state.doc.length, insert: '\n    return 42' } });

    expect(onChange).toHaveBeenLastCalledWith('def solve():\n    return 42');
  });

  it('indents with Tab, and lets keyboard users leave with Escape then Tab', () => {
    const { content, onChange, view } = renderEditor({ value: 'return 1' });
    view.dispatch({ selection: { anchor: 0 } });

    // A handled key is cancelled: fireEvent returns false.
    expect(pressKey(content, 'Tab', 9)).toBe(false);
    expect(view.state.doc.toString()).toBe('    return 1');
    expect(onChange).toHaveBeenLastCalledWith('    return 1');

    expect(pressKey(content, 'Tab', 9)).toBe(false);
    expect(view.state.doc.toString()).toBe('        return 1');

    // After Escape the editor leaves Tab to the browser, which moves focus on.
    pressKey(content, 'Escape', 27);
    expect(pressKey(content, 'Tab', 9)).toBe(true);
    expect(view.state.doc.toString()).toBe('        return 1');
  });

  it('shows outside changes, such as a restored draft, without reporting them back', () => {
    const { onChange, rerender, view } = renderEditor();

    rerender(<CodeEditor value="restored = True" onChange={onChange} language="python" label="Code solution" />);

    expect(view.state.doc.toString()).toBe('restored = True');
    expect(onChange).not.toHaveBeenCalled();
  });

  it('refuses edits past the size limit', () => {
    const { onChange, view } = renderEditor({ value: '' });

    view.dispatch({ changes: { from: 0, insert: 'x'.repeat(MAX_CODE_LENGTH + 1) } });

    expect(view.state.doc.length).toBe(0);
    expect(onChange).not.toHaveBeenCalled();
  });
});

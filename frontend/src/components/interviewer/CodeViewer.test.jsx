import { render, screen } from '@testing-library/react';
import { EditorView } from '@codemirror/view';
import { describe, expect, it } from 'vitest';

import CodeViewer from './CodeViewer';

describe('CodeViewer', () => {
  it('shows the code read-only, labelled for assistive technology', () => {
    render(<CodeViewer code={'def double(value):\n    return value * 2'} language="python" label="Submitted Python code" />);

    const content = screen.getByRole('textbox', { name: 'Submitted Python code' });
    expect(content).toHaveAttribute('aria-readonly', 'true');
    expect(content).toHaveTextContent('return value * 2');

    const view = EditorView.findFromDOM(content);
    expect(view.state.readOnly).toBe(true);
  });
});

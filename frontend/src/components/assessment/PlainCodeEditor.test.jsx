import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { MAX_CODE_LENGTH } from '../../lib/codeDrafts';
import PlainCodeEditor from './PlainCodeEditor';

describe('PlainCodeEditor', () => {
  it('lets the candidate write code when the full editor cannot load', () => {
    const onChange = vi.fn();
    render(<PlainCodeEditor value={'print(1)\n'} onChange={onChange} label="Code solution" />);

    const editor = screen.getByRole('textbox', { name: 'Code solution' });
    expect(editor).toHaveValue('print(1)\n');
    // The stylesheet finds the editor by this marker, whichever editor loaded.
    expect(editor).toHaveAttribute('data-code-editor', 'true');
    expect(editor).toHaveAttribute('maxLength', String(MAX_CODE_LENGTH));
    expect(editor).toHaveAttribute('spellcheck', 'false');

    fireEvent.change(editor, { target: { value: 'print(2)\n' } });
    expect(onChange).toHaveBeenCalledWith('print(2)\n');
  });
});

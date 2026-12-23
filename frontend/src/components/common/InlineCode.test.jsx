import { render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';

import InlineCode from './InlineCode';

it('shows backticked text as code and leaves the rest as it is', () => {
  const { container } = render(<p><InlineCode text={'What does `len([1, 2])` return? A lone ` stays.'} /></p>);
  expect(screen.getByText('len([1, 2])').tagName).toBe('CODE');
  expect(container).toHaveTextContent('What does len([1, 2]) return? A lone ` stays.');
});

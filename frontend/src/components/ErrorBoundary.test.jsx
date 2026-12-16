import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ErrorBoundary from './ErrorBoundary';
import { reportError } from '../lib/errorReporting';

vi.mock('../lib/errorReporting', () => ({ reportError: vi.fn() }));

function Broken() {
  throw new TypeError('Cannot read properties of undefined');
}

// React's development build rethrows a caught render error as a window error
// event; marking it handled keeps jsdom from printing it as uncaught.
const markHandled = (event) => event.preventDefault();

describe('ErrorBoundary', () => {
  beforeEach(() => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    window.addEventListener('error', markHandled);
  });

  afterEach(() => {
    window.removeEventListener('error', markHandled);
    vi.restoreAllMocks();
    reportError.mockClear();
  });

  it('reports a render error with its component stack and shows the recovery page', () => {
    render(
      <ErrorBoundary>
        <Broken />
      </ErrorBoundary>,
    );

    expect(screen.getByRole('heading', { name: 'Something went wrong' })).toBeInTheDocument();
    expect(reportError).toHaveBeenCalledTimes(1);
    const [error, options] = reportError.mock.calls[0];
    expect(error).toBeInstanceOf(TypeError);
    expect(options.kind).toBe('render');
    expect(options.componentStack).toContain('Broken');
  });
});

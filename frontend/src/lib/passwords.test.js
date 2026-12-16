import { describe, expect, it } from 'vitest';

import { newPasswordErrors, resetTokenFromHash } from './passwords';

describe('newPasswordErrors', () => {
  it('needs 8 to 128 characters, typed the same twice', () => {
    expect(newPasswordErrors('1234567', '1234567')).toEqual({ password: 'Use 8 to 128 characters.' });
    expect(newPasswordErrors('x'.repeat(129), 'x'.repeat(129))).toEqual({ password: 'Use 8 to 128 characters.' });
    expect(newPasswordErrors('12345678', '1234567')).toEqual({ confirmation: 'The two passwords are different.' });
    expect(newPasswordErrors('12345678', '12345678')).toEqual({});
  });
});

describe('resetTokenFromHash', () => {
  const token = 'eyJ1c2VyIjo3fQ.Z1xYzA.abcdefghij-_0123456789';

  it('reads the token of a reset link', () => {
    expect(resetTokenFromHash(`#token=${token}`)).toBe(token);
    expect(resetTokenFromHash(`token=${token}&x=1`)).toBe(token);
  });

  it('ignores anything that is not one', () => {
    expect(resetTokenFromHash('')).toBe('');
    expect(resetTokenFromHash(undefined)).toBe('');
    expect(resetTokenFromHash('#token=short')).toBe('');
    expect(resetTokenFromHash('#token=<script>alert(1)</script>xxxxxxxxxx')).toBe('');
  });
});

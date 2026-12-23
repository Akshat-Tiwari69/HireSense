import { describe, expect, it } from 'vitest';

import { fillContact } from './application';

const none = { name: '', email: '', phone: '' };

describe('fillContact', () => {
  it('fills empty fields and keeps what the applicant typed', () => {
    expect(fillContact(
      { name: 'Meera I.', email: '', phone: ' ' }, none,
      { name: 'Meera Iyer', email: 'meera@example.com', phone: null },
    )).toEqual({ name: 'Meera I.', email: 'meera@example.com', phone: '' });
  });

  it('replaces what an earlier resume filled in', () => {
    const first = { name: 'Meera Iyer', email: 'meera@example.com', phone: '1' };
    expect(fillContact({ ...first, phone: '2' }, first, { name: 'Asha Rao', email: '', phone: '3' }))
      .toEqual({ name: 'Asha Rao', email: '', phone: '2' });
  });
});

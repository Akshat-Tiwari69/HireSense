// The backend's rule for a new staff password (backend/password_reset.py).
const PASSWORD_MIN_LENGTH = 8;
const PASSWORD_MAX_LENGTH = 128;

/** Why the new password and its confirmation cannot be used, by field, or {} when they can. */
export const newPasswordErrors = (password, confirmation) => {
  const errors = {};
  if (password.length < PASSWORD_MIN_LENGTH || password.length > PASSWORD_MAX_LENGTH) {
    errors.password = `Use ${PASSWORD_MIN_LENGTH} to ${PASSWORD_MAX_LENGTH} characters.`;
  }
  if (!errors.password && confirmation !== password) {
    errors.confirmation = 'The two passwords are different.';
  }
  return errors;
};

/** The reset token in a /reset-password#token=… link, or ''. */
export const resetTokenFromHash = (hash) => {
  const token = new URLSearchParams(String(hash || '').replace(/^#/, '')).get('token') || '';
  return /^[A-Za-z0-9_.-]{20,512}$/.test(token) ? token : '';
};

// The job_id an applicant sends to leave the role to the hiring team (ANY_ROLE
// in backend/resume_routes.py).
export const ANY_ROLE = 'any';

// Contact details after a resume was read. What the applicant typed stays; a
// field that is empty, or still holds what an earlier resume filled in, takes
// the new resume's value.
export const fillContact = (contact, previous, details) => Object.fromEntries(
  Object.entries(contact).map(([field, value]) => (
    [field, !value.trim() || value === previous[field] ? (details[field] || '') : value]
  )),
);

// schema.org JobPosting data for an open role, read by Google for Jobs.
// https://developers.google.com/search/docs/appearance/structured-data/job-posting
const ORGANIZATION = import.meta.env.VITE_HIRING_ORGANIZATION || 'HireSense';
// Where on-site roles are and remote employees may live, as an ISO country code.
const COUNTRY = import.meta.env.VITE_HIRING_COUNTRY || 'IN';
const CITY = import.meta.env.VITE_HIRING_CITY || '';

const EMPLOYMENT_TYPES = {
  'full-time': 'FULL_TIME',
  'part-time': 'PART_TIME',
  contract: 'CONTRACTOR',
  internship: 'INTERN',
};

const escapeHtml = (text) => text.replace(/[&<>]/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' })[character]);

/** The JobPosting object, or null when a required part (the description) is missing. */
export const jobPostingData = (job, origin) => {
  const description = job.description?.trim();
  if (!description || !job.created_at) return null;
  const skills = (job.required_skills_list || []).filter(Boolean);
  const paragraphs = description.split(/\n\s*\n/).map((text) => `<p>${escapeHtml(text.trim()).replace(/\n/g, '<br>')}</p>`);
  const months = Number(job.min_experience) * 12;

  return {
    '@context': 'https://schema.org/',
    '@type': 'JobPosting',
    title: job.title,
    description: paragraphs.join(''),
    identifier: { '@type': 'PropertyValue', name: ORGANIZATION, value: String(job.id) },
    datePosted: job.created_at,
    ...(job.closes_at && { validThrough: job.closes_at }),
    ...(EMPLOYMENT_TYPES[job.employment_type] && { employmentType: EMPLOYMENT_TYPES[job.employment_type] }),
    hiringOrganization: { '@type': 'Organization', name: ORGANIZATION, sameAs: origin },
    ...(job.work_mode === 'Remote'
      ? {
        jobLocationType: 'TELECOMMUTE',
        applicantLocationRequirements: { '@type': 'Country', name: COUNTRY },
      }
      : {
        jobLocation: {
          '@type': 'Place',
          address: { '@type': 'PostalAddress', ...(CITY && { addressLocality: CITY }), addressCountry: COUNTRY },
        },
      }),
    ...(skills.length > 0 && { skills: skills.join(', ') }),
    ...(months > 0 && {
      experienceRequirements: { '@type': 'OccupationalExperienceRequirements', monthsOfExperience: months },
    }),
    directApply: true,
  };
};

/** JSON for a script element: "<" is escaped so no text can close the element. */
export const jobPostingJson = (job, origin) => {
  const data = jobPostingData(job, origin);
  return data && JSON.stringify(data).replace(/</g, '\\u003c');
};

// Titles, descriptions and search-engine tags. The app is one HTML file, so
// each page sets its own after it loads; index.html holds the defaults that
// link previews show, since most of them do not run JavaScript.
const SITE_NAME = 'HireSense';

const PAGES = [
  ['/', {
    description: 'HireSense brings applications, assessments, evidence and final decisions into one secure hiring workspace.',
  }],
  ['/jobs', {
    title: 'Open roles',
    description: 'Browse current openings, review the requirements and apply directly to the role that matches your experience.',
  }],
  ['/apply', {
    title: 'Apply for a role',
    description: 'Choose an open role, add your contact details and attach your resume.',
  }],
  ['/privacy', {
    title: 'Candidate privacy notice',
    description: 'What HireSense processes when you apply, why, who can see it, how long it is kept, and how to have it erased.',
  }],
  ['/terms', {
    title: 'Platform terms',
    description: 'The terms for candidates using HireSense: accurate information, assessment integrity and how hiring decisions are made.',
  }],
  ['/login', { title: 'Staff sign-in', description: 'Sign in to the HireSense hiring workspace.' }],
  ['/forgot-password', { title: 'Reset your password', index: false }],
  ['/reset-password', { title: 'Choose a new password', index: false }],
  ['/assessment', { title: 'Assessment', index: false }],
  ['/dashboard', { title: 'Candidate pipeline', index: false }],
  ['/admin', { title: 'Hiring operations', index: false }],
  ['/proctor', { title: 'Proctoring', index: false }],
];

const pages = new Map(PAGES);
const NOT_FOUND = { title: 'Page not found', index: false };

/** The tags of a path. `/apply/12` uses /apply's until its role has loaded. */
export const metaForPath = (pathname) => {
  const path = pathname.replace(/\/+$/, '') || '/';
  if (/^\/apply\/[^/]+$/.test(path)) return { ...pages.get('/apply'), path };
  return { ...(pages.get(path) || NOT_FOUND), path };
};

const shorten = (text, limit) => {
  const line = String(text || '').replace(/\s+/g, ' ').trim();
  return line.length <= limit ? line : `${line.slice(0, limit - 1).replace(/\s+\S*$/, '')}…`;
};

/** The tags of an open role's page. A demo's roles are made up, so they stay out of search. */
export const metaForJob = (job, { searchable }) => {
  const facts = [job.work_mode, job.employment_type?.replace('-', ' '), job.department].filter(Boolean).join(', ');
  return {
    title: `${job.title}${job.work_mode ? ` (${job.work_mode})` : ''}`,
    description: shorten([facts && `${facts}.`, job.description].filter(Boolean).join(' '), 160)
      || pages.get('/apply').description,
    path: `/apply/${job.id}`,
    index: searchable,
  };
};

const setTag = (selector, create, attribute, value) => {
  let tag = document.head.querySelector(selector);
  if (!value) {
    tag?.remove();
    return;
  }
  if (!tag) {
    tag = document.createElement(create.name);
    Object.entries(create.attributes).forEach(([name, text]) => tag.setAttribute(name, text));
    document.head.append(tag);
  }
  tag.setAttribute(attribute, value);
};

const setMeta = (key, name, value) => setTag(
  `meta[${key}="${name}"]`, { name: 'meta', attributes: { [key]: name } }, 'content', value,
);

export const applyPageMeta = ({ title, description, path, index = true }) => {
  const fullTitle = title ? `${title} | ${SITE_NAME}` : `${SITE_NAME}: a calmer way to make consequential hires`;
  const url = new URL(path, window.location.origin).href;
  document.title = fullTitle;
  setMeta('name', 'description', description || pages.get('/').description);
  setMeta('name', 'robots', index ? '' : 'noindex');
  setMeta('property', 'og:title', fullTitle);
  setMeta('property', 'og:description', description || pages.get('/').description);
  setMeta('property', 'og:url', url);
  setTag('link[rel="canonical"]', { name: 'link', attributes: { rel: 'canonical' } }, 'href', index ? url : '');
};

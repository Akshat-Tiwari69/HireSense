import { afterEach, describe, expect, it } from 'vitest';

import { jobPostingData, jobPostingJson } from './jobPosting';
import { applyPageMeta, metaForJob, metaForPath } from './pageMeta';

const job = {
  id: 12,
  title: 'Data Analyst',
  description: 'Turn data into decisions.\nWork with <teams> & leads.\n\nReport weekly.',
  department: 'Analytics',
  work_mode: 'Hybrid',
  employment_type: 'full-time',
  min_experience: 2,
  required_skills_list: ['SQL', 'Python'],
  created_at: '2026-12-01T09:00:00+00:00',
  closes_at: '2027-01-31T18:30:00+00:00',
};
const head = (selector, attribute = 'content') => document.head.querySelector(selector)?.getAttribute(attribute);

afterEach(() => { document.head.innerHTML = ''; });

describe('page titles and descriptions', () => {
  it('gives every public page its own title and description', () => {
    const publicPages = ['/', '/jobs', '/apply', '/privacy', '/terms', '/login'].map(metaForPath);
    expect(new Set(publicPages.map(({ title }) => title)).size).toBe(publicPages.length);
    expect(new Set(publicPages.map(({ description }) => description)).size).toBe(publicPages.length);
    expect(publicPages.every(({ description, index }) => description && index !== false)).toBe(true);
  });

  it('keeps private and unknown pages out of search', () => {
    for (const path of ['/assessment', '/admin/', '/dashboard', '/proctor', '/reset-password', '/nope']) {
      expect(metaForPath(path).index, path).toBe(false);
    }
  });

  it('replaces the previous page\'s tags', () => {
    applyPageMeta(metaForPath('/assessment'));
    expect(head('meta[name="robots"]')).toBe('noindex');
    expect(head('link[rel="canonical"]', 'href')).toBeUndefined();

    applyPageMeta(metaForPath('/jobs/'));
    expect(document.title).toBe('Open roles | HireSense');
    expect(head('meta[name="robots"]')).toBeUndefined();
    expect(head('link[rel="canonical"]', 'href')).toBe(`${window.location.origin}/jobs`);
    expect(document.head.querySelectorAll('meta[name="description"]')).toHaveLength(1);
  });

  it('describes a role in one short line, and keeps a demo role out of search', () => {
    const meta = metaForJob({ ...job, description: 'word '.repeat(100) }, { searchable: true });
    expect(meta.title).toBe('Data Analyst (Hybrid)');
    expect(meta.description).toMatch(/^Hybrid, full time, Analytics\. word .*word…$/);
    expect(meta.description.length).toBeLessThanOrEqual(160);
    expect(meta.index).toBe(true);
    expect(metaForJob(job, { searchable: false }).index).toBe(false);
  });
});

describe('job posting data', () => {
  it('has the fields Google requires for an on-site role', () => {
    expect(jobPostingData(job, 'https://hire.example')).toMatchObject({
      '@type': 'JobPosting',
      title: 'Data Analyst',
      description: '<p>Turn data into decisions.<br>Work with &lt;teams&gt; &amp; leads.</p><p>Report weekly.</p>',
      datePosted: job.created_at,
      validThrough: job.closes_at,
      employmentType: 'FULL_TIME',
      hiringOrganization: { name: 'HireSense' },
      jobLocation: { address: { addressCountry: 'IN' } },
      experienceRequirements: { monthsOfExperience: 24 },
    });
  });

  it('marks a remote role as such instead of giving it a place', () => {
    const data = jobPostingData({ ...job, work_mode: 'Remote', closes_at: null }, 'https://hire.example');
    expect(data).toMatchObject({ jobLocationType: 'TELECOMMUTE', applicantLocationRequirements: { name: 'IN' } });
    expect(data).not.toHaveProperty('jobLocation');
    expect(data).not.toHaveProperty('validThrough');
  });

  it('leaves out a role without a description, and cannot close its script element', () => {
    expect(jobPostingJson({ ...job, description: ' ' }, 'https://hire.example')).toBeNull();
    const json = jobPostingJson({ ...job, title: '</script><script>alert(1)' }, 'https://hire.example');
    expect(json).not.toContain('<');
    expect(JSON.parse(json).title).toBe('</script><script>alert(1)');
  });
});

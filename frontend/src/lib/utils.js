import { twMerge } from 'tailwind-merge';

// A file's size in the unit people expect: small resumes are KB, never "0.00 MB".
export const formatFileSize = (bytes) => {
  const size = Math.max(0, Number(bytes) || 0);
  if (size < 1024) return `${size} bytes`;
  if (size < 1024 * 1024) return `${Math.max(1, Math.round(size / 1024))} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
};

// Later classes win on Tailwind conflicts, so callers can override component defaults.
export function cn(...classes) {
  return twMerge(classes.flat().filter(Boolean).join(' '));
}

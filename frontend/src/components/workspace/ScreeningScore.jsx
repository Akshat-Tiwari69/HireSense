import { AlertTriangle, Loader2 } from 'lucide-react';

// An application's resume is screened in the background after it arrives. Until
// that finishes (or when it failed) there is no score to show.
const ScreeningScore = ({ status, error, children }) => {
  if (status === 'pending') {
    return (
      <span className="inline-flex items-center gap-1.5 whitespace-nowrap text-sm font-medium text-blue-700" role="status">
        <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
        Screening
      </span>
    );
  }
  if (status === 'failed') {
    return (
      <span
        className="inline-flex items-center gap-1.5 whitespace-nowrap text-sm font-medium text-red-700"
        title={error || 'The resume could not be screened.'}
      >
        <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />
        Not scored
        <span className="sr-only">{`: ${error || 'The resume could not be screened.'}`}</span>
      </span>
    );
  }
  return children;
};

export default ScreeningScore;

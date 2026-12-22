import { ChevronLeft, ChevronRight } from 'lucide-react';

import { PAGE_SIZE } from '../../hooks/usePagedList';
import { Button } from '../ui/button';

/** Which rows of a `usePagedList` are shown, and the way to the others. */
const Pager = ({ list, label, className = '' }) => {
  const { page, setPage, total } = list;
  if (total <= PAGE_SIZE) return null;
  const first = (page - 1) * PAGE_SIZE + 1;
  const last = Math.min(page * PAGE_SIZE, total);
  return (
    <nav aria-label={`${label} pages`} className={`flex flex-wrap items-center justify-between gap-3 pt-5 ${className}`}>
      <p className="text-sm tabular-nums text-muted-foreground" aria-live="polite">
        {`${first.toLocaleString()}–${last.toLocaleString()} of ${total.toLocaleString()}`}
      </p>
      <div className="flex gap-2">
        <Button type="button" size="sm" variant="outline" disabled={page === 1} onClick={() => setPage(page - 1)}>
          <ChevronLeft aria-hidden="true" />
          Previous
        </Button>
        <Button type="button" size="sm" variant="outline" disabled={last === total} onClick={() => setPage(page + 1)}>
          Next
          <ChevronRight aria-hidden="true" />
        </Button>
      </div>
    </nav>
  );
};

export default Pager;

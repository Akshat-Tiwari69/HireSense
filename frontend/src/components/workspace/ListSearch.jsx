import { Search } from 'lucide-react';

import { Input } from '../ui/input';

/** The search box of a `usePagedList`. */
const ListSearch = ({ list, id, label, placeholder, className = '' }) => (
  <div className={`relative ${className}`}>
    <label htmlFor={id} className="sr-only">{label}</label>
    <Search
      className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"
      aria-hidden="true"
    />
    <Input
      id={id}
      type="search"
      maxLength={200}
      placeholder={placeholder}
      value={list.search}
      onChange={(event) => list.setSearch(event.target.value)}
      className="pl-9"
    />
  </div>
);

export default ListSearch;

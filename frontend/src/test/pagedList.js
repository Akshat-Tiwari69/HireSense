import { vi } from 'vitest';

/** What `usePagedList` hands to a tab, holding these rows. */
export const pagedList = (rows, overrides = {}) => ({
  rows,
  setRows: vi.fn(),
  body: {},
  total: rows.length,
  page: 1,
  setPage: vi.fn(),
  loading: false,
  failed: false,
  search: '',
  setSearch: vi.fn(),
  filters: { status: 'all' },
  setFilter: vi.fn(),
  clearFilters: vi.fn(),
  filtered: false,
  reload: vi.fn(),
  ...overrides,
});

/** The API's answer for a list, with what a paged request (`url`) asks of `rows`. */
export const listAnswer = (rows, url = '', extra = {}) => {
  const query = new URLSearchParams(url.split('?')[1]);
  const page = Number(query.get('page') || 1);
  const pageSize = Number(query.get('page_size') || 25);
  return {
    data: {
      status: 'success',
      data: rows.slice((page - 1) * pageSize, page * pageSize),
      total: rows.length,
      page,
      page_size: pageSize,
      next_cursor: page * pageSize < rows.length ? page + 1 : null,
      ...extra,
    },
  };
};

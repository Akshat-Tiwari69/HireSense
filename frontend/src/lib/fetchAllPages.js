import { api } from '../services/api';

/** Every row of a paged list, for a select that has to offer all of them. */
export const fetchAllPages = async (url, params = {}) => {
  const rows = [];
  let page = 1;
  while (page) {
    const query = new URLSearchParams({ ...params, page, page_size: 100 });
    const { data } = await api.get(`${url}?${query}`);
    rows.push(...(data.data || []));
    page = data.next_cursor;
  }
  return rows;
};

import { useCallback, useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';

import { api } from '../services/api';

export const PAGE_SIZE = 25;
const SEARCH_DELAY_MS = 300;

const isPageKey = (key) => key === 'page' || key.endsWith('_page');

/**
 * The tab a page shows, kept in the address so that reloading and the back
 * button keep it. Another tab starts with its own search, filters and page
 * unless `keepOthers` says that the tabs share them.
 */
export const useUrlTab = (key, tabs, { keepOthers = false } = {}) => {
  const [searchParams, setSearchParams] = useSearchParams();
  const asked = searchParams.get(key);
  const tab = tabs.includes(asked) ? asked : tabs[0];
  const setTab = useCallback((next) => {
    setSearchParams((current) => {
      const params = new URLSearchParams(keepOthers ? current : undefined);
      if (next === tabs[0]) params.delete(key);
      else params.set(key, next);
      return params;
    });
  }, [keepOthers, key, setSearchParams, tabs]);
  return [tab, setTab];
};

/**
 * One page of a list from the server (backend/listing.py), with its search,
 * filters and page in the address.
 *
 * `filters` names the filters with their defaults. Lists that share an address
 * share `q` and need a `pageKey` each. While `enabled` is false the address
 * belongs to another list: nothing is loaded, or the plain first page when the
 * list is still needed in the `background`. `reload({ silent: true })` replaces the rows without a
 * spinner or an error message.
 */
const usePagedList = (url, {
  filters: defaults = {}, enabled = true, background = false, pageKey = 'page', onError,
} = {}) => {
  const [searchParams, setSearchParams] = useSearchParams();
  const read = (key, fallback) => (enabled && searchParams.get(key)) || fallback;
  const q = read('q', '');
  const page = Math.max(1, Number.parseInt(read(pageKey, '1'), 10) || 1);
  const filters = Object.fromEntries(
    Object.entries(defaults).map(([name, fallback]) => [name, read(name, fallback)]),
  );
  const loads = enabled || background;
  const requestUrl = `${url}?${new URLSearchParams({
    ...filters, ...(q ? { q } : {}), page, page_size: PAGE_SIZE,
  })}`;

  const [rows, setRows] = useState([]);
  const [body, setBody] = useState({});
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  // Only the newest request may change the list.
  const newest = useRef(0);
  const waiting = useRef(false);
  const onErrorRef = useRef(onError);
  onErrorRef.current = onError;
  // Read at the time of the request, so that a reload after a slow change never
  // brings back the page that was open when the change began.
  const shown = useRef();
  shown.current = { loads, page, requestUrl };

  // Changes the address; anything but a page change goes back to the first page.
  const update = useCallback((changes, options) => {
    setSearchParams((current) => {
      const params = new URLSearchParams(current);
      if (!Object.keys(changes).every(isPageKey)) {
        [...params.keys()].filter(isPageKey).forEach((key) => params.delete(key));
      }
      Object.entries(changes).forEach(([key, value]) => {
        if (value) params.set(key, value);
        else params.delete(key);
      });
      return params;
    }, options);
  }, [setSearchParams]);
  const updateRef = useRef(update);
  updateRef.current = update;

  const reload = useCallback(async ({ silent = false } = {}) => {
    if (!shown.current.loads) return;
    newest.current += 1;
    const request = newest.current;
    // A silent refresh that overtakes a visible load finishes it.
    const quiet = silent && !waiting.current;
    if (!quiet) {
      waiting.current = true;
      setLoading(true);
    }
    try {
      const { data } = await api.get(shown.current.requestUrl);
      if (request !== newest.current) return;
      const lastPage = Math.max(1, Math.ceil((data.total || 0) / PAGE_SIZE));
      if (shown.current.page > lastPage) {
        // The page emptied, for example after its last row was deleted.
        updateRef.current({ [pageKey]: lastPage > 1 ? lastPage : '' }, { replace: true });
        return;
      }
      setRows(data.data || []);
      setBody(data);
      setFailed(false);
    } catch (error) {
      if (request !== newest.current) return;
      if (!quiet) {
        setRows([]);
        setBody({});
        setFailed(true);
        onErrorRef.current?.(error);
      }
    }
    waiting.current = false;
    setLoading(false);
  }, [pageKey]);

  useEffect(() => {
    if (!loads) return undefined;
    reload();
    return () => { newest.current += 1; };
  }, [loads, reload, requestUrl]);

  // The search box answers at once; the address and the list follow a moment later.
  const [search, setSearchText] = useState(q);
  const applied = useRef(q);
  const timer = useRef(null);
  useEffect(() => {
    if (q === applied.current) return;
    // Changed from outside the box: the back button, another tab, "Clear filters".
    applied.current = q;
    window.clearTimeout(timer.current);
    setSearchText(q);
  }, [q]);
  useEffect(() => () => {
    // Left for another tab: drop what was typed but not searched yet.
    window.clearTimeout(timer.current);
    setSearchText(applied.current);
  }, [enabled]);

  const setSearch = useCallback((text) => {
    setSearchText(text);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      const next = text.trim();
      if (next === applied.current) return;
      applied.current = next;
      updateRef.current({ q: next }, { replace: true });
    }, SEARCH_DELAY_MS);
  }, []);

  const setFilter = (name, value) => update({ [name]: value === defaults[name] ? '' : value });
  const clearFilters = () => {
    window.clearTimeout(timer.current);
    applied.current = '';
    setSearchText('');
    update({ q: '', ...Object.fromEntries(Object.keys(defaults).map((name) => [name, ''])) });
  };

  return {
    rows,
    setRows,
    body,
    total: body.total || 0,
    page,
    setPage: (next) => update({ [pageKey]: next > 1 ? next : '' }),
    loading,
    failed,
    search,
    setSearch,
    filters,
    setFilter,
    clearFilters,
    filtered: Boolean(q) || Object.keys(defaults).some((name) => filters[name] !== defaults[name]),
    reload,
  };
};

export default usePagedList;

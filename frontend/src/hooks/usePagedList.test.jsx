import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import ListFilter from '../components/workspace/ListFilter';
import ListSearch from '../components/workspace/ListSearch';
import Pager from '../components/workspace/Pager';
import { fetchAllPages } from '../lib/fetchAllPages';
import { api } from '../services/api';
import { listAnswer } from '../test/pagedList';
import usePagedList, { useUrlTab } from './usePagedList';

vi.mock('../services/api', () => ({ api: { get: vi.fn() } }));

const people = (count) => Array.from({ length: count }, (_, index) => ({ id: index + 1, name: `Person ${index + 1}` }));
const FILTERS = { status: 'all' };
const TABS = ['people', 'other'];
let list;
let onError;
let router;

const Page = () => {
  const [tab, setTab] = useUrlTab('tab', TABS);
  list = usePagedList('/api/people', { enabled: tab === 'people', filters: FILTERS, onError });
  return (
    <>
      <button type="button" onClick={() => setTab('other')}>Other tab</button>
      <button type="button" onClick={() => setTab('people')}>People tab</button>
      <ListSearch list={list} id="search" label="Search people" placeholder="Search" />
      <ListFilter list={list} name="status" label="Status" options={[['all', 'All'], ['hired', 'Hired']]} />
      <ul>{list.rows.map((row) => <li key={row.id}>{row.name}</li>)}</ul>
      <Pager list={list} label="People" />
    </>
  );
};

const open = (address = '/') => {
  router = createMemoryRouter([{ path: '*', element: <Page /> }], { initialEntries: [address] });
  render(<RouterProvider router={router} />);
};
const lastRequest = () => new URLSearchParams(api.get.mock.calls.at(-1)[0].split('?')[1]);
const address = () => router.state.location.search;

describe('usePagedList', () => {
  let rows;

  beforeEach(() => {
    rows = people(60);
    onError = vi.fn();
    api.get.mockReset();
    api.get.mockImplementation((url) => Promise.resolve(listAnswer(rows, url)));
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('turns pages in the address, so the back button returns to them', async () => {
    open();
    expect(await screen.findByText('Person 25')).toBeInTheDocument();
    expect(screen.queryByText('Person 26')).not.toBeInTheDocument();
    expect(screen.getByText('1–25 of 60')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    await screen.findByText('Person 26');
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    await screen.findByText('Person 60');
    expect(address()).toBe('?page=3');
    expect(screen.getByText('51–60 of 60')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();

    await act(() => router.navigate(-1));
    await screen.findByText('Person 26');
    expect(address()).toBe('?page=2');
  });

  it('starts from the search, filter and page of the address', async () => {
    open('/?q=per&status=hired&page=2');
    await screen.findByText('Person 26');

    expect(Object.fromEntries(lastRequest())).toEqual({ q: 'per', status: 'hired', page: '2', page_size: '25' });
    expect(screen.getByLabelText('Search people')).toHaveValue('per');

    act(() => list.clearFilters());
    await screen.findByText('Person 1');
    expect(address()).toBe('');
    expect(screen.getByLabelText('Search people')).toHaveValue('');
    expect(lastRequest().get('status')).toBe('all');
  });

  it('searches once the typing pauses, from the first page', async () => {
    open('/?page=2');
    await screen.findByText('Person 26');
    const before = api.get.mock.calls.length;

    const box = screen.getByLabelText('Search people');
    ['a', 'as', 'asha '].forEach((value) => fireEvent.change(box, { target: { value } }));
    expect(api.get).toHaveBeenCalledTimes(before);

    await waitFor(() => expect(address()).toBe('?q=asha'));
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(before + 1));
    expect([lastRequest().get('q'), lastRequest().get('page')]).toEqual(['asha', '1']);
    // The space being typed is not taken away.
    expect(box).toHaveValue('asha ');
  });

  it('shows only the newest answer', async () => {
    const answers = [];
    api.get.mockImplementation(() => new Promise((resolve) => { answers.push(resolve); }));
    open();
    act(() => list.setFilter('status', 'hired'));
    await waitFor(() => expect(answers).toHaveLength(2));

    await act(async () => answers[1](listAnswer([{ id: 2, name: 'New answer' }])));
    await act(async () => answers[0](listAnswer([{ id: 1, name: 'Old answer' }])));

    expect(screen.getByText('New answer')).toBeInTheDocument();
    expect(screen.queryByText('Old answer')).not.toBeInTheDocument();
    expect(list.loading).toBe(false);
  });

  it('goes to the last page when the one shown has emptied', async () => {
    rows = people(26);
    open('/?page=2');
    await screen.findByText('Person 26');

    rows = people(25);
    await act(() => list.reload({ silent: true }));

    expect(await screen.findByText('Person 25')).toBeInTheDocument();
    expect(address()).toBe('');
  });

  it('reloads the page that is open now, not the one a change began on', async () => {
    open();
    await screen.findByText('Person 1');
    const { reload } = list;
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    await screen.findByText('Person 26');

    await act(() => reload({ silent: true }));

    expect(lastRequest().get('page')).toBe('2');
    expect(screen.getByText('Person 26')).toBeInTheDocument();
  });

  it('keeps the rows when a silent refresh fails, and says so when a visible load does', async () => {
    open();
    await screen.findByText('Person 1');
    api.get.mockRejectedValue(new Error('offline'));

    await act(() => list.reload({ silent: true }));
    expect(screen.getByText('Person 1')).toBeInTheDocument();
    expect(onError).not.toHaveBeenCalled();

    await act(() => list.reload());
    expect(screen.queryByText('Person 1')).not.toBeInTheDocument();
    expect(onError).toHaveBeenCalledTimes(1);
    expect([list.failed, list.loading]).toEqual([true, false]);
  });

  it('gives each tab its own search, and drops one still being typed', async () => {
    open('/?status=hired');
    await screen.findByText('Person 1');
    const before = api.get.mock.calls.length;
    vi.useFakeTimers();
    fireEvent.change(screen.getByLabelText('Search people'), { target: { value: 'late' } });
    fireEvent.click(screen.getByRole('button', { name: 'Other tab' }));
    await act(() => vi.advanceTimersByTimeAsync(1000));

    expect(address()).toBe('?tab=other');
    expect(api.get).toHaveBeenCalledTimes(before);

    fireEvent.click(screen.getByRole('button', { name: 'People tab' }));
    await act(() => vi.advanceTimersByTimeAsync(10));
    expect(address()).toBe('');
    expect(screen.getByLabelText('Search people')).toHaveValue('');
  });

  it('collects every page for a select', async () => {
    rows = people(230);

    expect(await fetchAllPages('/api/people', { status: 'active' })).toHaveLength(230);
    expect(api.get).toHaveBeenCalledTimes(3);
    expect(lastRequest().get('status')).toBe('active');
  });
});

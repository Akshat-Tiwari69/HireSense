import { useCallback, useEffect, useRef, useState } from 'react';
import { Badge } from '../../ui/badge';
import { Button } from '../../ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '../../ui/card';
import { Input } from '../../ui/input';
import { Label } from '../../ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../../ui/select';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '../../ui/table';
import { TabsContent } from '../../ui/tabs';
import { Loader2, RefreshCw, ShieldCheck } from 'lucide-react';
import { api } from '../../../services/api';
import { useToast } from '../../../hooks/use-toast';
import { formatLocalDateTime, localDayBoundsToIso } from '../../../lib/datetime';

const PAGE_SIZE = 50;
const ANY = 'any';
const NO_FILTERS = { actor: '', action: ANY, entityType: ANY, entityId: '', from: '', to: '' };

const words = (value) => String(value || 'unknown').replace(/_/g, ' ');

// Entries without a staff user come from the system, or from a candidate when they say so.
// Entries without a staff member: a candidate's own actions, a signed-out visitor
// asking for a password reset link, or the system.
const ACTORS = { candidate: 'Candidate', visitor: 'Signed-out visitor' };
const formatActor = (entry) => entry.user_email || ACTORS[entry.details?.actor] || 'System';

// A long email breaks after its @ rather than anywhere.
const Actor = ({ entry }) => {
  const actor = formatActor(entry);
  const at = actor.indexOf('@');
  if (at < 0) return actor;
  return <>{actor.slice(0, at + 1)}<wbr />{actor.slice(at + 1)}</>;
};

const ISO_INSTANT = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})$/;

const formatEntity = (entry) => {
  if (!entry.entity_type) return '—';
  return entry.entity_id ? `${words(entry.entity_type)} #${entry.entity_id}` : words(entry.entity_type);
};

const formatValue = (value) => {
  if (value === null || value === undefined || value === '') return 'none';
  if (typeof value === 'boolean') return value ? 'yes' : 'no';
  if (Array.isArray(value)) return value.length ? value.map(formatValue).join(', ') : 'none';
  if (typeof value === 'object') return JSON.stringify(value);
  if (typeof value === 'string' && ISO_INSTANT.test(value)) {
    return formatLocalDateTime(value, { withYear: true }) || value;
  }
  return String(value);
};

const filterProblem = (filters) => {
  if (filters.entityId.trim() && !/^[1-9]\d*$/.test(filters.entityId.trim())) {
    return 'The record number must be a whole number, such as 42.';
  }
  if (filters.from && filters.to && filters.from > filters.to) {
    return 'The start date must be on or before the end date.';
  }
  return null;
};

// The API's query for the filters: dates are whole days in the admin's time zone.
const filterParams = (filters) => {
  const params = {};
  const actor = filters.actor.trim();
  if (actor) params.actor = actor;
  if (filters.action !== ANY) params.action = filters.action;
  if (filters.entityType !== ANY) params.entity_type = filters.entityType;
  if (filters.entityId.trim()) params.entity_id = filters.entityId.trim();
  const since = localDayBoundsToIso(filters.from)?.start;
  const until = localDayBoundsToIso(filters.to)?.end;
  if (since) params.since = since;
  if (until) params.until = until;
  return params;
};

const sameFilters = (a, b) => Object.keys(NO_FILTERS).every((key) => a[key] === b[key]);

// A field the server hides (contact details, passwords, long text) comes as
// "changed" instead of its old and new values.
const ChangeList = ({ changes }) => (
  <ul className="space-y-0.5">
    {Object.entries(changes).map(([field, change]) => (
      <li key={field}>
        <span className="font-medium text-foreground">{words(field)}</span>{' '}
        {change && typeof change === 'object' ? (
          <>
            <span className="sr-only">from </span>
            <span>{formatValue(change.from)}</span>
            <span aria-hidden="true"> → </span>
            <span className="sr-only"> to </span>
            <span>{formatValue(change.to)}</span>
          </>
        ) : 'changed'}
      </li>
    ))}
  </ul>
);

const EntryDetails = ({ details }) => {
  const changes = details?.changes && typeof details.changes === 'object' ? details.changes : null;
  const context = Object.entries(details || {}).filter(([key]) => key !== 'changes' && key !== 'actor');
  if (!changes && context.length === 0) return '—';
  return (
    <div className="space-y-1.5">
      {changes ? <ChangeList changes={changes} /> : null}
      {context.length > 0 ? (
        <ul className="space-y-0.5">
          {context.map(([key, value]) => (
            <li key={key} className="break-words">
              <span className="text-muted-foreground">{words(key)}:</span> {formatValue(value)}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
};

const FilterSelect = ({ id, label, anyLabel, value, options, onChange }) => (
  <div className="space-y-1.5">
    <Label htmlFor={id}>{label}</Label>
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger id={id} className="h-10">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ANY}>{anyLabel}</SelectItem>
        {options.map((option) => (
          <SelectItem key={option} value={option} className="capitalize">{words(option)}</SelectItem>
        ))}
      </SelectContent>
    </Select>
  </div>
);

const AuditPanel = () => {
  const { toast } = useToast();
  // The form holds what the admin is choosing; filters are the ones applied.
  const [form, setForm] = useState(NO_FILTERS);
  const [filters, setFilters] = useState(NO_FILTERS);
  const [problem, setProblem] = useState(null);
  const [entries, setEntries] = useState([]);
  const [actions, setActions] = useState([]);
  const [entityTypes, setEntityTypes] = useState([]);
  const [nextBefore, setNextBefore] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  // A reply for older filters, or for a page a refresh replaced, is dropped.
  const latest = useRef(0);

  const load = useCallback(async ({ before = null } = {}) => {
    const request = before ? latest.current : latest.current + 1;
    latest.current = request;
    if (before) {
      setLoadingMore(true);
    } else {
      setLoading(true);
      setLoadingMore(false);
    }
    try {
      const params = { limit: PAGE_SIZE, ...filterParams(filters) };
      if (before) params.before = before;
      const response = await api.get('/api/admin/audit-log', { params });
      if (request !== latest.current) return;
      const data = response.data.data;
      setEntries((current) => (before ? [...current, ...data.entries] : data.entries));
      setNextBefore(data.next_before);
      setActions(data.actions || []);
      setEntityTypes(data.entity_types || []);
    } catch (error) {
      if (request !== latest.current) return;
      toast({
        variant: 'destructive',
        title: 'Could not load the audit trail',
        description: error.response?.data?.message || error.message,
      });
    } finally {
      if (request === latest.current) (before ? setLoadingMore : setLoading)(false);
    }
  }, [filters, toast]);

  useEffect(() => {
    load();
  }, [load]);

  const update = (key) => (value) => {
    setProblem(null);
    setForm((current) => ({ ...current, [key]: value }));
  };

  const apply = (event) => {
    event.preventDefault();
    const found = filterProblem(form);
    setProblem(found);
    if (found) return;
    if (sameFilters(form, filters)) load();
    else setFilters(form);
  };

  const clear = () => {
    setProblem(null);
    setForm(NO_FILTERS);
    setFilters(NO_FILTERS);
  };

  const filtered = !sameFilters(filters, NO_FILTERS);

  return (
    <Card>
      <CardHeader className="border-b">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="space-y-1.5">
            <CardTitle>Audit trail</CardTitle>
            <CardDescription>
              Every staff action that changes accounts, candidates, jobs, assessments or decisions, newest
              first. Each entry is written with its change and cannot be edited or deleted here.
            </CardDescription>
          </div>
          <Button type="button" variant="outline" onClick={() => load()} disabled={loading}>
            <RefreshCw className={loading ? 'animate-spin' : ''} aria-hidden="true" />
            Refresh
          </Button>
        </div>
      </CardHeader>
      <CardContent className="space-y-5 pt-5">
        <form className="space-y-3" onSubmit={apply} aria-label="Filter the audit trail" noValidate>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
            <div className="space-y-1.5">
              <Label htmlFor="audit-actor">Staff email</Label>
              <Input
                id="audit-actor"
                type="search"
                placeholder="Any part of an email"
                value={form.actor}
                onChange={(event) => update('actor')(event.target.value)}
              />
            </div>
            <FilterSelect
              id="audit-action"
              label="Action"
              anyLabel="Any action"
              value={form.action}
              options={actions}
              onChange={update('action')}
            />
            <FilterSelect
              id="audit-entity-type"
              label="Record type"
              anyLabel="Any record"
              value={form.entityType}
              options={entityTypes}
              onChange={update('entityType')}
            />
            <div className="space-y-1.5">
              <Label htmlFor="audit-entity-id">Record number</Label>
              <Input
                id="audit-entity-id"
                inputMode="numeric"
                placeholder="Such as 42"
                value={form.entityId}
                onChange={(event) => update('entityId')(event.target.value)}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="audit-from">From</Label>
              <Input
                id="audit-from"
                type="date"
                max={form.to || undefined}
                value={form.from}
                onChange={(event) => update('from')(event.target.value)}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="audit-to">To</Label>
              <Input
                id="audit-to"
                type="date"
                min={form.from || undefined}
                value={form.to}
                onChange={(event) => update('to')(event.target.value)}
              />
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button type="submit" disabled={loading}>Apply filters</Button>
            <Button type="button" variant="outline" onClick={clear} disabled={!filtered && sameFilters(form, NO_FILTERS)}>
              Clear filters
            </Button>
            {problem ? <p role="alert" className="text-sm text-destructive">{problem}</p> : null}
          </div>
        </form>

        {!loading && entries.length === 0 ? (
          <div className="flex min-h-56 flex-col items-center justify-center rounded-lg border border-dashed px-6 text-center">
            <span className="mb-3 flex h-10 w-10 items-center justify-center rounded-lg bg-muted text-muted-foreground">
              <ShieldCheck className="h-5 w-5" />
            </span>
            <p className="font-medium text-foreground">
              {filtered ? 'No audit entries match these filters' : 'No audit entries yet'}
            </p>
            <p className="mt-1 text-sm text-muted-foreground">
              {filtered ? 'Try a wider date range or clear the filters.' : 'Staff actions and assessment events will appear here.'}
            </p>
          </div>
        ) : (
          <Table className="min-w-[1080px] table-fixed" aria-label="Administrative audit trail" aria-busy={loading}>
            <TableHeader>
              <TableRow>
                <TableHead className="w-[150px]">Time</TableHead>
                <TableHead className="w-[190px]">Actor</TableHead>
                <TableHead className="w-[160px]">Action</TableHead>
                <TableHead className="w-[130px]">Record</TableHead>
                <TableHead>What changed</TableHead>
                <TableHead className="w-[180px]">IP address and browser</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {entries.map((entry) => (
                <TableRow key={entry.id} className="align-top">
                  <TableCell className="text-xs text-muted-foreground">
                    {formatLocalDateTime(entry.created_at, { withYear: true }) || '—'}
                  </TableCell>
                  <TableCell className="break-words text-sm text-foreground"><Actor entry={entry} /></TableCell>
                  <TableCell>
                    <Badge variant="outline" className="border-slate-200 bg-slate-50 text-left text-slate-700 capitalize">
                      {words(entry.action)}
                    </Badge>
                  </TableCell>
                  <TableCell className="break-words text-sm capitalize text-foreground">{formatEntity(entry)}</TableCell>
                  <TableCell className="break-words text-xs text-muted-foreground">
                    <EntryDetails details={entry.details} />
                  </TableCell>
                  <TableCell className="text-xs text-muted-foreground">
                    <p className="font-mono">{entry.ip_address || '—'}</p>
                    {entry.user_agent ? (
                      <p className="truncate" title={entry.user_agent}>{entry.user_agent}</p>
                    ) : null}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}

        {nextBefore ? (
          <div className="flex justify-center">
            <Button type="button" variant="outline" onClick={() => load({ before: nextBefore })} disabled={loadingMore || loading}>
              {loadingMore ? <Loader2 className="animate-spin" /> : null}
              Show older entries
            </Button>
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
};

// The panel mounts only while its tab is open, so it loads only then.
const AuditLogTab = () => (
  <TabsContent value="audit-log">
    <AuditPanel />
  </TabsContent>
);

export default AuditLogTab;

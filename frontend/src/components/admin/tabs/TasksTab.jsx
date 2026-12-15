import { useCallback, useEffect, useState } from 'react';
import { Badge } from '../../ui/badge';
import { Button } from '../../ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '../../ui/card';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '../../ui/table';
import { TabsContent } from '../../ui/tabs';
import { ListChecks, Loader2, RefreshCw, RotateCcw } from 'lucide-react';
import { api } from '../../../services/api';
import { useToast } from '../../../hooks/use-toast';
import { formatLocalDateTime } from '../../../lib/datetime';
import { retryTask, taskLabel } from '../../../lib/tasks';

// While tasks are queued or running, the list refreshes this often.
const ACTIVE_REFRESH_MS = 10000;
const PAGE_SIZE = 50;

const FILTERS = [
  { value: 'all', label: 'All', count: (counts) => Object.values(counts).reduce((sum, value) => sum + value, 0) },
  { value: 'active', label: 'In progress', count: (counts) => (counts.queued || 0) + (counts.running || 0) },
  { value: 'failed', label: 'Failed', count: (counts) => counts.failed || 0 },
  { value: 'succeeded', label: 'Done', count: (counts) => counts.succeeded || 0 },
  { value: 'cancelled', label: 'Cancelled', count: (counts) => counts.cancelled || 0 },
];

const STATE_STYLES = {
  queued: 'border-slate-200 bg-slate-50 text-slate-700',
  running: 'border-blue-200 bg-blue-50 text-blue-700',
  succeeded: 'border-emerald-200 bg-emerald-50 text-emerald-700',
  failed: 'border-red-200 bg-red-50 text-red-700',
  cancelled: 'border-slate-200 bg-slate-50 text-slate-500',
};

const stateText = (task) => {
  if (task.state === 'queued' && task.retry_at) return 'Retrying';
  if (task.state === 'succeeded') return 'Done';
  return task.state;
};

const TaskState = ({ task }) => (
  <Badge variant="outline" className={`${STATE_STYLES[task.state] || STATE_STYLES.queued} capitalize`}>
    {task.state === 'running' ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
    {stateText(task)}
  </Badge>
);

const taskNote = (task) => {
  if (task.state === 'queued' && task.retry_at) {
    return `${task.message || 'It failed and will run again.'} Next try ${formatLocalDateTime(task.retry_at) || 'shortly'}.`;
  }
  return task.message || '';
};

const TasksPanel = () => {
  const { toast } = useToast();
  const [filter, setFilter] = useState('all');
  const [tasks, setTasks] = useState([]);
  const [counts, setCounts] = useState({});
  const [nextBefore, setNextBefore] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [retrying, setRetrying] = useState(null);

  const load = useCallback(async ({ before = null, silent = false } = {}) => {
    const params = { limit: PAGE_SIZE };
    if (filter !== 'all') params.state = filter;
    if (before) params.before = before;
    if (!silent) (before ? setLoadingMore : setLoading)(true);
    try {
      const response = await api.get('/api/admin/tasks', { params });
      const data = response.data.data;
      setTasks((current) => (before ? [...current, ...data.tasks] : data.tasks));
      setCounts(data.counts || {});
      setNextBefore(data.next_before);
    } catch (error) {
      if (!silent) {
        toast({ variant: 'destructive', title: 'Could not load tasks', description: error.response?.data?.message || error.message });
      }
    } finally {
      if (!silent) (before ? setLoadingMore : setLoading)(false);
    }
  }, [filter, toast]);

  useEffect(() => {
    load();
  }, [load]);

  const busy = (counts.queued || 0) + (counts.running || 0) > 0;
  useEffect(() => {
    if (!busy) return undefined;
    // Refresh the first page only; a long list the admin paged through stays put.
    const timer = window.setInterval(() => {
      if (!nextBefore || tasks.length <= PAGE_SIZE) load({ silent: true });
    }, ACTIVE_REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [busy, load, nextBefore, tasks.length]);

  const retry = async (task) => {
    setRetrying(task.id);
    try {
      const updated = await retryTask(task.id);
      setTasks((current) => current.map((entry) => (entry.id === task.id ? { ...entry, ...updated } : entry)));
      toast({ title: 'Queued again', description: `${taskLabel(task.kind)} will run again shortly.` });
      load({ silent: true });
    } catch (error) {
      toast({ variant: 'destructive', title: 'Could not retry', description: error.response?.data?.message || error.message });
    } finally {
      setRetrying(null);
    }
  };

  return (
    <Card>
      <CardHeader className="border-b">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="space-y-1.5">
            <CardTitle>Background tasks</CardTitle>
            <CardDescription>
              Resume screening, imports, question banks and AI help run here. Failed work is retried
              automatically with growing pauses; retry it yourself once the cause is fixed.
            </CardDescription>
          </div>
          <Button type="button" variant="outline" onClick={() => load()} disabled={loading}>
            <RefreshCw className={loading ? 'animate-spin' : ''} aria-hidden="true" />
            Refresh
          </Button>
        </div>
      </CardHeader>
      <CardContent className="space-y-5 pt-5">
        <div className="flex flex-wrap gap-2" role="group" aria-label="Filter tasks by state">
          {FILTERS.map((option) => (
            <Button
              key={option.value}
              type="button"
              size="sm"
              variant={filter === option.value ? 'default' : 'outline'}
              aria-pressed={filter === option.value}
              onClick={() => setFilter(option.value)}
            >
              {option.label}
              <span className="tabular-nums opacity-80">{option.count(counts)}</span>
            </Button>
          ))}
        </div>

        {!loading && tasks.length === 0 ? (
          <div className="flex min-h-56 flex-col items-center justify-center rounded-lg border border-dashed px-6 text-center">
            <span className="mb-3 flex h-10 w-10 items-center justify-center rounded-lg bg-muted text-muted-foreground">
              <ListChecks className="h-5 w-5" />
            </span>
            <p className="font-medium text-foreground">No tasks here</p>
            <p className="mt-1 text-sm text-muted-foreground">Finished tasks are kept for 30 days.</p>
          </div>
        ) : (
          <Table className="min-w-[980px]" aria-label="Background tasks">
            <TableHeader>
              <TableRow>
                <TableHead>Task</TableHead>
                <TableHead>State</TableHead>
                <TableHead>Attempts</TableHead>
                <TableHead>Details</TableHead>
                <TableHead>Started by</TableHead>
                <TableHead>Created</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {tasks.map((task) => {
                const note = taskNote(task);
                return (
                  <TableRow key={task.id}>
                    <TableCell className="max-w-[260px]">
                      <p className="font-medium text-foreground">{taskLabel(task.kind)}</p>
                      <p className="truncate text-xs text-muted-foreground" title={task.label || ''}>
                        {task.label || `Task ${task.id}`}
                      </p>
                    </TableCell>
                    <TableCell><TaskState task={task} /></TableCell>
                    <TableCell className="tabular-nums text-sm text-muted-foreground">
                      {task.attempts}/{task.max_attempts}
                    </TableCell>
                    <TableCell className="max-w-[320px] text-xs text-muted-foreground">
                      <span className="block truncate" title={note}>{note || '—'}</span>
                    </TableCell>
                    <TableCell className="text-sm text-foreground">{task.created_by?.name || 'Candidate or system'}</TableCell>
                    <TableCell className="whitespace-nowrap text-xs text-muted-foreground">
                      {formatLocalDateTime(task.created_at) || '—'}
                    </TableCell>
                    <TableCell className="text-right">
                      {task.can_retry ? (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          onClick={() => retry(task)}
                          disabled={retrying === task.id}
                          aria-label={`Retry ${taskLabel(task.kind)} ${task.label || task.id}`}
                        >
                          {retrying === task.id ? <Loader2 className="animate-spin" /> : <RotateCcw />}
                          Retry
                        </Button>
                      ) : null}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        )}

        {nextBefore ? (
          <div className="flex justify-center">
            <Button type="button" variant="outline" onClick={() => load({ before: nextBefore })} disabled={loadingMore}>
              {loadingMore ? <Loader2 className="animate-spin" /> : null}
              Show older tasks
            </Button>
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
};

// The panel mounts only while its tab is open, so it polls only then.
const TasksTab = () => (
  <TabsContent value="tasks">
    <TasksPanel />
  </TabsContent>
);

export default TasksTab;

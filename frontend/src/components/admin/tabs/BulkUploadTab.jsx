import { useCallback, useEffect, useRef, useState } from 'react';
import { Badge } from '../../ui/badge';
import { Button } from '../../ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '../../ui/card';
import { Label } from '../../ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../../ui/select';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '../../ui/table';
import { TabsContent } from '../../ui/tabs';
import {
  AlertTriangle, CheckCircle2, Clock, FileArchive, Loader2, RotateCcw, Upload, X, XCircle,
} from 'lucide-react';
import { api } from '../../../services/api';
import { useToast } from '../../../hooks/use-toast';
import { isAbortError, retryTask, waitForTask } from '../../../lib/tasks';

// The server screens an archive as background tasks: one for the archive, one
// per resume. The page polls the archive's task, which reports every file.
export const BULK_TASK_KEY = 'hiresense.bulkUploadTask';

const uploadFinished = (task) => Boolean(task?.progress?.finished) || ['failed', 'cancelled'].includes(task?.state);

const readStoredTaskId = () => {
  const value = Number(window.sessionStorage.getItem(BULK_TASK_KEY));
  return Number.isInteger(value) && value > 0 ? value : null;
};

const needsDetails = (item) => item.state === 'succeeded'
  && item.result?.status === 'success'
  && item.result?.missing?.length > 0;

const summaryItems = (task) => {
  const progress = task.progress || {};
  const items = task.items || [];
  return [
    { label: 'Resumes', value: progress.total ?? task.summary?.total ?? 0, className: 'text-slate-900' },
    { label: 'Added', value: progress.success || 0, className: 'text-emerald-700' },
    { label: 'Needs details', value: items.filter(needsDetails).length, className: 'text-amber-700' },
    { label: 'Duplicates', value: progress.duplicates || 0, className: 'text-amber-700' },
    { label: 'Failed', value: progress.errors || 0, className: 'text-red-700' },
  ];
};

const ItemStatus = ({ item }) => {
  if (item.state === 'queued') {
    return <Badge variant="outline" className="border-slate-200 bg-slate-50 text-slate-600"><Clock /> {item.attempts > 0 ? 'Retrying soon' : 'Waiting'}</Badge>;
  }
  if (item.state === 'running') {
    return <Badge variant="outline" className="border-blue-200 bg-blue-50 text-blue-700"><Loader2 className="animate-spin" /> Screening</Badge>;
  }
  if (needsDetails(item)) {
    return <Badge variant="outline" className="border-amber-200 bg-amber-50 text-amber-700"><AlertTriangle /> Needs details</Badge>;
  }
  if (item.state === 'succeeded' && item.result?.status === 'success') {
    return <Badge variant="outline" className="border-emerald-200 bg-emerald-50 text-emerald-700"><CheckCircle2 /> Added</Badge>;
  }
  if (item.state === 'succeeded' && item.result?.status === 'duplicate') {
    return <Badge variant="outline" className="border-amber-200 bg-amber-50 text-amber-700"><AlertTriangle /> Duplicate</Badge>;
  }
  return <Badge variant="outline" className="border-red-200 bg-red-50 text-red-700"><XCircle /> Failed</Badge>;
};

const itemDetails = (item) => {
  const result = item.result || {};
  if (item.state === 'failed' || item.state === 'cancelled') return item.message || 'The resume could not be imported.';
  if (item.state === 'queued' && item.attempts > 0) return item.message || 'Trying again shortly.';
  const missing = result.missing?.length > 0 ? `Missing: ${result.missing.join(', ')}. ` : '';
  return `${missing}${result.note || (result.candidate_id ? `Candidate ID ${result.candidate_id}` : '—')}`;
};

const UploadProgress = ({ task }) => {
  const progress = task.progress || {};
  if (task.state === 'failed') {
    return (
      <div className="flex items-start gap-3 rounded-lg border border-red-200 bg-red-50 p-4 text-red-800" role="alert">
        <XCircle className="mt-0.5 h-5 w-5 shrink-0" />
        <div>
          <p className="font-medium">The archive could not be processed.</p>
          <p className="mt-1 text-sm text-red-700">{task.message || 'Upload it again.'}</p>
        </div>
      </div>
    );
  }
  if (progress.total == null) {
    return (
      <div className="flex items-start gap-3 rounded-lg border border-blue-200 bg-blue-50 p-4 text-blue-800" role="status" aria-live="polite">
        <Loader2 className="mt-0.5 h-5 w-5 shrink-0 animate-spin" />
        <div>
          <p className="font-medium">{task.attempts > 1 ? 'Unpacking the archive again' : 'Unpacking the archive'}</p>
          <p className="mt-1 text-sm text-blue-700">You can leave this page. The import continues on the server.</p>
        </div>
      </div>
    );
  }
  const percent = progress.total ? Math.round((progress.done / progress.total) * 100) : 100;
  return (
    <div className="space-y-2 rounded-lg border p-4" role="status" aria-live="polite">
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <p className="font-medium text-foreground">
          {progress.finished
            ? `Screened all ${progress.total} ${progress.total === 1 ? 'resume' : 'resumes'}`
            : `Screened ${progress.done} of ${progress.total} resumes`}
        </p>
        {!progress.finished ? (
          <p className="text-muted-foreground">You can leave this page. The import continues on the server.</p>
        ) : null}
      </div>
      <div
        className="h-2 overflow-hidden rounded-full bg-slate-100"
        role="progressbar"
        aria-label="Resume import progress"
        aria-valuemin={0}
        aria-valuemax={progress.total}
        aria-valuenow={progress.done}
      >
        <div className="h-full rounded-full bg-blue-600 transition-[width]" style={{ width: `${percent}%` }} />
      </div>
    </div>
  );
};

const BulkUploadTab = ({
  jobPostings,
  bulkFile,
  setBulkFile,
  bulkJobId,
  setBulkJobId,
  bulkUploading,
  setBulkUploading,
  bulkTask,
  setBulkTask,
}) => {
  const { toast } = useToast();
  const fileInputRef = useRef(null);
  const [watchError, setWatchError] = useState(null);
  const [watchKey, setWatchKey] = useState(0);
  const [retrying, setRetrying] = useState(null);

  const taskId = bulkTask?.id;
  const finished = uploadFinished(bulkTask);

  // Pick up an import that was running before the page reloaded.
  useEffect(() => {
    if (taskId) return;
    const storedId = readStoredTaskId();
    if (storedId) setBulkTask({ id: storedId, state: 'queued' });
  }, [taskId, setBulkTask]);

  useEffect(() => {
    if (!taskId || finished) return undefined;
    const controller = new AbortController();
    let sawWork = false; // an import that had finished before the page opened needs no toast
    setWatchError(null);
    waitForTask(taskId, {
      signal: controller.signal,
      done: uploadFinished,
      timeoutMs: Number.POSITIVE_INFINITY,
      maxDelay: 2000,
      onUpdate: (task) => {
        if (!uploadFinished(task)) sawWork = true;
        setBulkTask((current) => ({ ...current, ...task }));
      },
    })
      .then((task) => {
        if (!sawWork) return;
        if (task.state === 'failed') {
          toast({ title: 'Resume import failed', description: task.message, variant: 'destructive' });
          return;
        }
        const progress = task.progress || {};
        toast({
          title: 'Resume import complete',
          description: `${progress.success || 0} added, ${progress.duplicates || 0} duplicates, ${progress.errors || 0} failed.`,
          duration: 5000,
        });
      })
      .catch((error) => {
        if (isAbortError(error)) return;
        if (error.gone) {
          // Deleted after the retention period, or started by another account.
          window.sessionStorage.removeItem(BULK_TASK_KEY);
          setBulkTask(null);
          return;
        }
        setWatchError(error.message);
      });
    return () => controller.abort();
  }, [taskId, finished, watchKey, setBulkTask, toast]);

  const selectArchive = (file) => {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.zip')) {
      toast({ title: 'Invalid file', description: 'Choose a ZIP archive containing PDF or DOCX resumes.', variant: 'destructive' });
      return;
    }
    setBulkFile(file);
  };

  const startOver = () => {
    window.sessionStorage.removeItem(BULK_TASK_KEY);
    setBulkTask(null);
    setWatchError(null);
    setBulkFile(null);
    if (fileInputRef.current) fileInputRef.current.value = '';
  };

  const uploadArchive = async () => {
    setBulkUploading(true);
    try {
      const formData = new FormData();
      formData.append('file', bulkFile);
      formData.append('job_id', bulkJobId);
      const response = await api.post('/api/admin/bulk-upload', formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
        timeout: 600000,
      });
      const { task, summary } = response.data.data;
      window.sessionStorage.setItem(BULK_TASK_KEY, String(task.id));
      setBulkTask({ ...task, label: bulkFile.name, summary, progress: null, items: [] });
      setBulkFile(null);
      if (fileInputRef.current) fileInputRef.current.value = '';
      toast({ title: 'Archive uploaded', description: response.data.message, duration: 4000 });
    } catch (error) {
      const message = error.response?.data?.message || error.message;
      toast({ title: 'Resume import failed', description: message, variant: 'destructive' });
    } finally {
      setBulkUploading(false);
    }
  };

  const retryItem = useCallback(async (item) => {
    setRetrying(item.task_id);
    try {
      await retryTask(item.task_id);
      setBulkTask((current) => ({
        ...current,
        // Mark it waiting at once; the next status check fills in the rest.
        progress: current.progress ? { ...current.progress, finished: false } : current.progress,
        items: (current.items || []).map((entry) => (
          entry.task_id === item.task_id ? { ...entry, state: 'queued', attempts: 0, can_retry: false, message: null } : entry
        )),
      }));
      setWatchKey((key) => key + 1);
    } catch (error) {
      toast({ title: 'Could not retry', description: error.response?.data?.message || error.message, variant: 'destructive' });
    } finally {
      setRetrying(null);
    }
  }, [setBulkTask, toast]);

  const items = bulkTask?.items || [];
  const job = bulkTask?.result?.job || bulkTask?.summary?.job;

  return (
    <TabsContent value="bulk-upload">
      <Card>
        <CardHeader className="border-b">
          <div className="flex items-start gap-3">
            <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-blue-50 text-blue-700">
              <FileArchive className="h-4 w-4" />
            </span>
            <div className="space-y-1.5">
              <CardTitle>Resume import</CardTitle>
              <CardDescription>
                Upload one ZIP archive of PDF or DOCX resumes and score every candidate against a selected role.
              </CardDescription>
            </div>
          </div>
        </CardHeader>

        <CardContent className="space-y-6 pt-6">
          {bulkTask ? (
            <section className="space-y-5" aria-label="Current resume import">
              <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                <div className="min-w-0 text-sm text-muted-foreground">
                  <p className="truncate font-medium text-foreground">{bulkTask.label || 'Resume archive'}</p>
                  <p className="mt-0.5">
                    Role: <span className="font-medium text-foreground">{job?.title || 'Loading…'}</span>
                    {job?.department ? ` · ${job.department}` : ''}
                  </p>
                </div>
                <Button type="button" variant="outline" onClick={startOver}>
                  <Upload />
                  {finished ? 'Import another archive' : 'Start another import'}
                </Button>
              </div>

              <UploadProgress task={bulkTask} />

              {watchError ? (
                <div className="flex flex-col gap-3 rounded-lg border border-amber-200 bg-amber-50 p-4 text-amber-800 sm:flex-row sm:items-center sm:justify-between" role="alert">
                  <p className="text-sm">{watchError}</p>
                  <Button type="button" variant="outline" size="sm" onClick={() => setWatchKey((key) => key + 1)}>
                    <RotateCcw />
                    Check again
                  </Button>
                </div>
              ) : null}

              {bulkTask.progress ? (
                <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
                  {summaryItems(bulkTask).map((item) => (
                    <div key={item.label} className="rounded-lg border bg-card p-4">
                      <p className={`text-2xl font-semibold tabular-nums ${item.className}`}>{item.value || 0}</p>
                      <p className="mt-1 text-xs text-muted-foreground">{item.label}</p>
                    </div>
                  ))}
                </div>
              ) : null}

              {items.length > 0 ? (
                <Table className="min-w-[1040px]" aria-label="Resume import results">
                  <TableHeader>
                    <TableRow>
                      <TableHead>Status</TableHead>
                      <TableHead>File</TableHead>
                      <TableHead>Candidate</TableHead>
                      <TableHead>Email</TableHead>
                      <TableHead>Match score</TableHead>
                      <TableHead>Recommendation</TableHead>
                      <TableHead>Details</TableHead>
                      <TableHead className="text-right">Actions</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {items.map((item) => {
                      const result = item.result || {};
                      const details = itemDetails(item);
                      return (
                        <TableRow key={item.task_id}>
                          <TableCell><ItemStatus item={item} /></TableCell>
                          <TableCell className="max-w-[180px] truncate text-sm" title={item.filename}>{item.filename}</TableCell>
                          <TableCell className="font-medium text-foreground">{result.name || '—'}</TableCell>
                          <TableCell className="text-muted-foreground">{result.email || '—'}</TableCell>
                          <TableCell>
                            {result.match_score > 0 ? (
                              <span className="font-semibold tabular-nums text-foreground">{result.match_score}%</span>
                            ) : '—'}
                          </TableCell>
                          <TableCell className="text-muted-foreground">{result.recommendation || '—'}</TableCell>
                          <TableCell className="max-w-[260px] text-xs text-muted-foreground">
                            <span className="block truncate" title={details}>{details}</span>
                          </TableCell>
                          <TableCell className="text-right">
                            {item.can_retry ? (
                              <Button
                                type="button"
                                size="sm"
                                variant="outline"
                                onClick={() => retryItem(item)}
                                disabled={retrying === item.task_id}
                                aria-label={`Retry ${item.filename}`}
                              >
                                {retrying === item.task_id ? <Loader2 className="animate-spin" /> : <RotateCcw />}
                                Retry
                              </Button>
                            ) : null}
                          </TableCell>
                        </TableRow>
                      );
                    })}
                  </TableBody>
                </Table>
              ) : null}
            </section>
          ) : (
            <>
              <div className="grid gap-5 lg:grid-cols-2">
                <section className="rounded-xl border p-5">
                  <p className="text-xs font-semibold uppercase tracking-[0.08em] text-blue-700">Step 1</p>
                  <Label htmlFor="bulk-role" className="mt-2 block text-base">Select the target role</Label>
                  <p className="mb-4 mt-1 text-sm text-muted-foreground">All resumes in the archive are scored against this role.</p>
                  <Select value={bulkJobId} onValueChange={setBulkJobId}>
                    <SelectTrigger id="bulk-role">
                      <SelectValue placeholder="Choose an active role" />
                    </SelectTrigger>
                    <SelectContent position="popper">
                      {jobPostings.filter((job) => job.status === 'active').map((job) => (
                        <SelectItem key={job.id} value={String(job.id)}>
                          {job.title} — {job.department || 'General'}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </section>

                <section
                  className="rounded-xl border border-dashed p-5"
                  onDragOver={(event) => event.preventDefault()}
                  onDrop={(event) => {
                    event.preventDefault();
                    selectArchive(event.dataTransfer.files[0]);
                  }}
                >
                  <p className="text-xs font-semibold uppercase tracking-[0.08em] text-blue-700">Step 2</p>
                  <Label className="mt-2 block text-base">Choose a resume archive</Label>
                  <p className="mb-4 mt-1 text-sm text-muted-foreground">ZIP only; the archive may contain PDF and DOCX files.</p>
                  <input
                    ref={fileInputRef}
                    id="bulk-zip-input"
                    aria-label="ZIP archive of resumes"
                    type="file"
                    accept=".zip,application/zip"
                    className="sr-only"
                    onChange={(event) => selectArchive(event.target.files[0])}
                  />
                  {bulkFile ? (
                    <div className="flex flex-col gap-3 rounded-lg border bg-slate-50 p-4 sm:flex-row sm:items-center sm:justify-between">
                      <div className="min-w-0">
                        <p className="truncate font-medium text-foreground">{bulkFile.name}</p>
                        <p className="mt-1 text-xs text-muted-foreground">{(bulkFile.size / (1024 * 1024)).toFixed(2)} MB</p>
                      </div>
                      <Button
                        type="button"
                        variant="ghost"
                        onClick={() => {
                          setBulkFile(null);
                          if (fileInputRef.current) fileInputRef.current.value = '';
                        }}
                      >
                        <X />
                        Remove
                      </Button>
                    </div>
                  ) : (
                    <Button type="button" variant="outline" onClick={() => fileInputRef.current?.click()}>
                      <Upload />
                      Choose ZIP archive
                    </Button>
                  )}
                </section>
              </div>

              <div className="flex flex-col gap-3 border-t pt-5 sm:flex-row sm:items-center sm:justify-between">
                <p className="max-w-xl text-sm text-muted-foreground">
                  Resumes are screened in the background, a few at a time. Progress and results appear here as each one finishes.
                </p>
                <Button type="button" disabled={!bulkFile || !bulkJobId || bulkUploading} onClick={uploadArchive}>
                  {bulkUploading ? <Loader2 className="animate-spin" /> : <Upload />}
                  {bulkUploading ? 'Uploading archive' : 'Upload and process'}
                </Button>
              </div>
            </>
          )}
        </CardContent>
      </Card>
    </TabsContent>
  );
};

export default BulkUploadTab;

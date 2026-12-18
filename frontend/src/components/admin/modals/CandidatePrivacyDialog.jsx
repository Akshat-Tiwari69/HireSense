import { useEffect, useState } from 'react';
import { AlertTriangle, Download, Loader2, Trash2 } from 'lucide-react';

import { Button } from '../../ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '../../ui/dialog';
import { Input } from '../../ui/input';
import { Label } from '../../ui/label';
import { useToast } from '../../../hooks/use-toast';
import { formatLocalDate } from '../../../lib/datetime';
import { api } from '../../../services/api';

const words = (value) => String(value || '').replace(/_/g, ' ');
const plural = (count, one, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;

const saveBlob = (blob, filename) => {
  const url = window.URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.setAttribute('download', filename);
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.URL.revokeObjectURL(url);
};

// A candidate's data request (#81): what is stored about the person (every
// application from their email address), a ZIP copy, and a permanent erase
// that needs the email typed back.
const CandidatePrivacyDialog = ({ candidate, onClose, onErased }) => {
  const { toast } = useToast();
  const [summary, setSummary] = useState(null);
  const [loadError, setLoadError] = useState('');
  const [exporting, setExporting] = useState(false);
  const [confirmation, setConfirmation] = useState('');
  const [erasing, setErasing] = useState(false);
  const candidateId = candidate?.id;

  useEffect(() => {
    setSummary(null);
    setLoadError('');
    setConfirmation('');
    if (!candidateId) return undefined;
    let current = true;
    api.get(`/api/admin/candidates/${candidateId}/privacy`)
      .then((response) => { if (current) setSummary(response.data.data); })
      .catch((error) => {
        if (current) setLoadError(error.response?.data?.message || 'The candidate’s data could not be loaded.');
      });
    return () => { current = false; };
  }, [candidateId]);

  const exportData = async () => {
    setExporting(true);
    try {
      const response = await api.get(`/api/admin/candidates/${candidateId}/export`, { responseType: 'blob' });
      saveBlob(response.data, `hiresense-candidate-${candidateId}-export.zip`);
      toast({ title: 'Export ready', description: 'The ZIP holds data.json, the resumes and the screenshots.' });
    } catch {
      toast({ variant: 'destructive', title: 'Could not export', description: 'Try again in a moment.' });
    } finally {
      setExporting(false);
    }
  };

  const confirmed = Boolean(summary) && confirmation.trim().toLowerCase() === summary.email;

  const erase = async (event) => {
    event.preventDefault();
    if (!confirmed) return;
    setErasing(true);
    try {
      const response = await api.post(`/api/admin/candidates/${candidateId}/erase`, { confirm_email: confirmation.trim() });
      const erased = response.data.data;
      toast({
        title: 'Candidate data erased',
        description: `${plural(erased.application_ids.length, 'application')} and everything linked to them were deleted.`,
      });
      onErased?.();
      onClose();
    } catch (error) {
      toast({ variant: 'destructive', title: 'Could not erase', description: error.response?.data?.message || error.message });
    } finally {
      setErasing(false);
    }
  };

  return (
    <Dialog open={Boolean(candidate)} onOpenChange={(open) => { if (!open && !erasing) onClose(); }}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>Candidate data</DialogTitle>
          <DialogDescription>
            A copy or an erase covers every application from this person’s email address.
          </DialogDescription>
        </DialogHeader>

        {loadError ? <p role="alert" className="text-sm text-destructive">{loadError}</p> : null}
        {!summary && !loadError ? (
          <p className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />Loading what is stored…
          </p>
        ) : null}

        {summary ? (
          <div className="space-y-5 text-sm">
            <section aria-label="What is stored">
              <p className="font-medium text-foreground">{summary.email}</p>
              <ul className="mt-2 space-y-1 text-muted-foreground">
                {summary.applications.map((application) => (
                  <li key={application.id}>
                    {application.job_title || 'No role recorded'} · <span className="capitalize">{words(application.status)}</span>
                    {' '}· applied {formatLocalDate(application.created_at) || 'on an unknown date'}
                    {application.has_resume ? '' : ' · resume deleted'}
                  </li>
                ))}
              </ul>
              <p className="mt-2 text-muted-foreground">
                {plural(summary.assessments, 'assessment')}, {plural(summary.screenshots, 'screenshot')},
                {' '}{plural(summary.emails, 'email')} sent.{' '}
                {summary.consent.length
                  ? `Agreed to the privacy notice ${summary.consent.map((record) => `version ${record.notice_version}`).join(', ')}.`
                  : 'No agreement to the privacy notice is recorded (for example, a resume imported by staff).'}
              </p>
            </section>

            <section className="rounded-lg border p-4" aria-label="Copy">
              <p className="font-medium text-foreground">Give the candidate a copy</p>
              <p className="mt-1 text-muted-foreground">
                A ZIP with their applications, screening results, answers, scores, integrity events, emails,
                agreement records and history, plus their resumes and screenshots. The download is recorded.
              </p>
              <Button type="button" variant="outline" className="mt-3" onClick={exportData} disabled={exporting}>
                {exporting ? <Loader2 className="animate-spin" /> : <Download />}
                Download a copy
              </Button>
            </section>

            <form className="rounded-lg border border-destructive/30 bg-destructive/5 p-4" onSubmit={erase} aria-label="Erase">
              <p className="flex items-center gap-2 font-medium text-destructive">
                <AlertTriangle className="h-4 w-4" aria-hidden="true" />Erase permanently
              </p>
              <p className="mt-1 text-muted-foreground">
                Deletes these applications with their assessments, answers, schedules, screenshots and resumes, and
                the emails logged to this address. The audit trail keeps what was done to these records, by number
                only, without their name, contact details or IP address. This cannot be undone.
              </p>
              <Label htmlFor="erase-confirmation" className="mt-3 block">Type {summary.email} to confirm</Label>
              <Input
                id="erase-confirmation"
                className="mt-2"
                autoComplete="off"
                value={confirmation}
                onChange={(event) => setConfirmation(event.target.value)}
              />
              <Button type="submit" variant="destructive" className="mt-3" disabled={!confirmed || erasing}>
                {erasing ? <Loader2 className="animate-spin" /> : <Trash2 />}
                Erase all of this person’s data
              </Button>
            </form>
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  );
};

export default CandidatePrivacyDialog;

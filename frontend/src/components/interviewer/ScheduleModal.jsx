import { Calendar, CheckCircle, Clock, Code, Globe, Loader } from 'lucide-react';

import { Button } from '../ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../ui/dialog';
import { Input } from '../ui/input';
import { Label } from '../ui/label';
import { assessmentSettings, describeAssessment } from '../../lib/assessmentSettings';
import { describeTimeZone, formatLocalDateTime } from '../../lib/datetime';

const getLocalDateInputValue = (date) => {
  const localDate = new Date(date.getTime() - (date.getTimezoneOffset() * 60_000));
  return localDate.toISOString().slice(0, 10);
};

const getLocalTimeInputValue = (date) => [date.getHours(), date.getMinutes()]
  .map((value) => String(value).padStart(2, '0'))
  .join(':');

const ScheduleModal = ({
  open,
  onOpenChange,
  selectedCandidate,
  scheduleDate,
  setScheduleDate,
  scheduleTime,
  setScheduleTime,
  schedulingLoading,
  onSchedule,
  codingAvailable = false,
  includeCoding = false,
  setIncludeCoding = () => {},
  mode = 'schedule',
}) => {
  const isReschedule = mode === 'reschedule';
  // The job may decide whether there is a coding exercise; the server applies it.
  const settings = assessmentSettings(selectedCandidate?.assessmentSettings);
  const codingDecided = settings.coding !== 'optional';
  const codingIncluded = codingDecided ? settings.coding === 'always' : codingAvailable && includeCoding;
  const now = new Date();
  const today = getLocalDateInputValue(now);
  const earliestTime = scheduleDate === today ? getLocalTimeInputValue(now) : undefined;
  const scheduledDateTime = scheduleDate && scheduleTime
    ? new Date(`${scheduleDate}T${scheduleTime}`)
    : null;
  const isPastTime = Boolean(earliestTime && scheduleTime && scheduleTime < earliestTime);
  const hasValidSchedule = Boolean(
    scheduleDate
    && scheduleTime
    && scheduleDate >= today
    && !isPastTime,
  );

  let codingNote = 'Adds a role-specific coding problem to the knowledge and workstyle sections.';
  if (codingDecided) {
    codingNote = codingIncluded
      ? 'The role’s settings always include it.'
      : 'The role’s settings leave it out.';
  }
  if (!codingAvailable && settings.coding !== 'never') {
    codingNote = 'Unavailable: this deployment has no code runner configured.';
  }

  const handleOpenChange = (nextOpen) => {
    if (!nextOpen && !schedulingLoading) {
      setScheduleDate('');
      setScheduleTime('');
    }
    onOpenChange(nextOpen);
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader className="pr-8">
          <div className="mb-2 flex h-10 w-10 items-center justify-center rounded-lg bg-accent text-primary">
            <Calendar className="h-5 w-5" aria-hidden="true" />
          </div>
          <DialogTitle className="text-xl">
            {isReschedule ? 'Reschedule assessment' : 'Schedule assessment'}
          </DialogTitle>
          <DialogDescription>
            {isReschedule ? 'Pick a new time for ' : 'Set the assessment window and format for '}
            <span className="font-medium text-foreground">
              {selectedCandidate?.name || 'this candidate'}
            </span>
            {isReschedule ? '. They get a new link by email, and the old link stops working.' : '.'}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-5 py-2">
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-2">
              <Label htmlFor="assessment-date" className="flex items-center gap-2 text-sm font-medium">
                <Calendar className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
                Date
              </Label>
              <Input
                id="assessment-date"
                type="date"
                value={scheduleDate}
                onChange={(event) => setScheduleDate(event.target.value)}
                min={today}
                required
              />
            </div>

            <div className="space-y-2">
              <Label htmlFor="assessment-time" className="flex items-center gap-2 text-sm font-medium">
                <Clock className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
                Time
              </Label>
              <Input
                id="assessment-time"
                type="time"
                value={scheduleTime}
                onChange={(event) => setScheduleTime(event.target.value)}
                min={earliestTime}
                required
              />
              {isPastTime ? (
                <p className="text-xs text-destructive" role="alert">Choose a future time.</p>
              ) : null}
            </div>
          </div>

          <p className="-mt-2 flex items-start gap-2 text-xs text-muted-foreground">
            <Globe className="mt-px h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>
              Times are in your time zone, {describeTimeZone(scheduledDateTime || now)}. The
              invitation names it, and the candidate&apos;s link shows the time in their own zone.
            </span>
          </p>

          {isReschedule ? null : (
            <p className="text-sm text-muted-foreground">
              This role&apos;s assessment: {describeAssessment(settings, codingIncluded)}.
            </p>
          )}

          {isReschedule ? null : (
            <label
              htmlFor="assessment-include-coding"
              className="flex w-full items-center justify-between gap-4 rounded-xl border bg-card p-4 text-left"
            >
              <span className="flex min-w-0 items-center gap-3">
                <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-accent text-primary">
                  <Code className="h-5 w-5" aria-hidden="true" />
                </span>
                <span className="min-w-0">
                  <span className="block text-sm font-semibold text-foreground">
                    Include a coding exercise
                  </span>
                  <span className="mt-0.5 block text-xs text-muted-foreground">{codingNote}</span>
                </span>
              </span>
              <input
                id="assessment-include-coding"
                type="checkbox"
                className="h-5 w-5 shrink-0 accent-primary"
                checked={codingIncluded}
                disabled={codingDecided || !codingAvailable || schedulingLoading}
                onChange={(event) => setIncludeCoding(event.target.checked)}
              />
            </label>
          )}

          {hasValidSchedule && scheduledDateTime ? (
            <div className="flex items-start gap-3 rounded-lg border border-emerald-200 bg-emerald-50 p-4" aria-live="polite">
              <CheckCircle className="mt-0.5 h-5 w-5 shrink-0 text-emerald-700" aria-hidden="true" />
              <div>
                <p className="text-xs font-semibold uppercase tracking-[0.12em] text-emerald-700">Assessment time</p>
                <time
                  dateTime={scheduledDateTime.toISOString()}
                  className="mt-1 block text-sm font-medium text-emerald-950"
                >
                  {formatLocalDateTime(scheduledDateTime)}
                </time>
              </div>
            </div>
          ) : null}
        </div>

        <DialogFooter className="gap-2 border-t pt-5 sm:space-x-0">
          <Button
            variant="outline"
            onClick={() => handleOpenChange(false)}
            disabled={schedulingLoading}
            className="w-full sm:w-auto"
          >
            Cancel
          </Button>
          <Button
            onClick={onSchedule}
            disabled={schedulingLoading || !hasValidSchedule}
            className="w-full min-w-[164px] sm:w-auto"
          >
            {schedulingLoading ? (
              <>
                <Loader className="animate-spin" aria-hidden="true" />
                {isReschedule ? 'Rescheduling' : 'Scheduling'}
              </>
            ) : (
              <>
                <Calendar aria-hidden="true" />
                {isReschedule ? 'Reschedule' : 'Schedule assessment'}
              </>
            )}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};

export default ScheduleModal;

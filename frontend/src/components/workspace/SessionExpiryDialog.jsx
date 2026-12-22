import { Button } from '../ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../ui/dialog';

const clock = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;

const SessionExpiryDialog = ({ secondsLeft, canStay, onStay, onSignOut }) => (
  <Dialog open={secondsLeft !== null} onOpenChange={(open) => { if (!open) onStay(); }}>
    <DialogContent className="max-w-md">
      <DialogHeader>
        <DialogTitle>{canStay ? 'Are you still there?' : 'Your session is about to end'}</DialogTitle>
        <DialogDescription>
          {canStay
            ? 'You will be signed out because there has been no activity.'
            : 'You have been signed in for as long as one session can last. Save your work, then sign in again.'}
        </DialogDescription>
      </DialogHeader>
      <p className="text-sm">
        Signing out in <span className="font-semibold tabular-nums">{clock(secondsLeft ?? 0)}</span>
      </p>
      <DialogFooter className="gap-2 sm:space-x-0">
        <Button type="button" variant="outline" onClick={onSignOut}>
          {canStay ? 'Sign out' : 'Sign in again'}
        </Button>
        <Button type="button" onClick={onStay}>{canStay ? 'Stay signed in' : 'Keep working'}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
);

export default SessionExpiryDialog;

import { useEffect, useState } from 'react';
import { Loader } from 'lucide-react';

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

/** An invitation did not arrive: check the address and send a new link. */
const FixInvitationDialog = ({ candidate, sending, onClose, onSend }) => {
  const [email, setEmail] = useState('');

  useEffect(() => {
    if (candidate) setEmail(candidate.email || '');
  }, [candidate]);

  const submit = (event) => {
    event.preventDefault();
    onSend(candidate, email.trim());
  };

  return (
    <Dialog open={Boolean(candidate)} onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Invitation not delivered</DialogTitle>
          <DialogDescription>
            {`Check the address for ${candidate?.name}, then send a new link. The old link stops working.`}
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="space-y-4">
          <p className="break-words rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
            {candidate?.invitationProblem}
          </p>
          <div className="space-y-2">
            <Label htmlFor="invitation-email">Candidate email</Label>
            <Input
              id="invitation-email"
              type="email"
              required
              maxLength={254}
              autoComplete="off"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>Close</Button>
            <Button type="submit" disabled={sending || !email.trim()}>
              {sending ? <Loader className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" /> : null}
              Send new link
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
};

export default FixInvitationDialog;

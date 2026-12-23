import { Button } from '../../ui/button';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '../../ui/dialog';
import { Input } from '../../ui/input';
import { Label } from '../../ui/label';
import { Loader2, Sparkles } from 'lucide-react';
import { api } from '../../../services/api';
import { useToast } from '../../../hooks/use-toast';
import { runTask } from '../../../lib/tasks';

const SectorModal = ({
  sectorModalOpen,
  setSectorModalOpen,
  sectorForm,
  setSectorForm,
  enhancingSector,
  setEnhancingSector,
  handleSaveSector,
  editing = false,
  handleDeleteSector,
}) => {
  const { toast } = useToast();

  const enhanceSector = async () => {
    setEnhancingSector(true);
    try {
      // The AI call runs as a background task; wait for its result.
      const enhanced = await runTask(() => api.post('/api/admin/ai-enhance', {
        type: 'sector',
        title: sectorForm.name,
        description: sectorForm.description,
      }));
      setSectorForm((current) => ({
        ...current,
        name: enhanced.enhanced_title || current.name,
        description: enhanced.enhanced_description || current.description,
      }));
      toast({ title: 'Sector refined', description: 'The name and description were updated.', duration: 3000 });
    } catch (error) {
      toast({ title: 'Enhancement failed', description: error.response?.data?.message || error.message, variant: 'destructive' });
    } finally {
      setEnhancingSector(false);
    }
  };

  return (
    <Dialog open={sectorModalOpen} onOpenChange={setSectorModalOpen}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{editing ? 'Edit sector' : 'Create sector'}</DialogTitle>
          <DialogDescription>Group related roles and define the email alias used by that hiring team.</DialogDescription>
        </DialogHeader>

        <form
          className="space-y-5"
          onSubmit={(event) => {
            event.preventDefault();
            handleSaveSector();
          }}
        >
          <div className="space-y-2">
            <Label htmlFor="sector-name">Sector name</Label>
            <Input
              id="sector-name"
              value={sectorForm.name}
              onChange={(event) => setSectorForm({ ...sectorForm, name: event.target.value })}
              placeholder="Product Engineering"
              required
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="sector-description">Description</Label>
            <textarea
              id="sector-description"
              value={sectorForm.description}
              onChange={(event) => setSectorForm({ ...sectorForm, description: event.target.value })}
              className="min-h-24 w-full rounded-lg border border-input bg-background px-3 py-2 text-sm text-foreground shadow-sm outline-none transition-colors placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
              placeholder="Describe the roles and responsibilities grouped in this sector."
            />
          </div>
          {sectorForm.name || sectorForm.description ? (
            <Button type="button" variant="outline" disabled={enhancingSector} onClick={enhanceSector}>
              {enhancingSector ? <Loader2 className="animate-spin" /> : <Sparkles className="text-blue-700" />}
              {enhancingSector ? 'Refining copy' : 'Refine with AI'}
            </Button>
          ) : null}
          <div className="space-y-2">
            <Label htmlFor="sector-email-alias">Email alias</Label>
            <Input
              id="sector-email-alias"
              type="email"
              value={sectorForm.email_alias}
              onChange={(event) => setSectorForm({ ...sectorForm, email_alias: event.target.value })}
              placeholder="engineering@example.com"
            />
          </div>

          <DialogFooter className="border-t pt-5">
            {editing ? (
              <Button
                type="button"
                variant="outline"
                onClick={handleDeleteSector}
                className="border-red-200 text-red-700 hover:bg-red-50 hover:text-red-800 sm:mr-auto"
              >
                Delete sector
              </Button>
            ) : null}
            <Button type="button" variant="outline" onClick={() => setSectorModalOpen(false)}>Cancel</Button>
            <Button type="submit" disabled={!sectorForm.name.trim()}>{editing ? 'Save sector' : 'Create sector'}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
};

export default SectorModal;

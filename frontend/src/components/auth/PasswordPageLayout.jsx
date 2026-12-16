import { ArrowLeft } from 'lucide-react';
import { Link } from 'react-router-dom';

import Logo from '../Logo';
import { Button } from '../ui/button';

// The shared frame of the forgotten-password and new-password pages.
const PasswordPageLayout = ({ icon: Icon, title, description, children }) => (
  <main className="flex min-h-screen items-center justify-center bg-background px-5 py-12">
    <div className="page-enter w-full max-w-[430px]">
      <div className="mb-10 flex items-center justify-between">
        <Link to="/"><Logo /></Link>
        <Button asChild variant="ghost" size="sm"><Link to="/"><ArrowLeft />Home</Link></Button>
      </div>
      <div className="mb-7">
        <div className="mb-5 flex h-11 w-11 items-center justify-center rounded-xl bg-accent text-primary"><Icon className="h-5 w-5" aria-hidden="true" /></div>
        <p className="eyebrow">Staff access</p>
        <h1 className="mt-2 text-3xl font-semibold tracking-[-0.035em]">{title}</h1>
        {description && <p className="mt-3 text-muted-foreground">{description}</p>}
      </div>
      {children}
    </div>
  </main>
);

export default PasswordPageLayout;

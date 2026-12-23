'use client';

import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import { useEffect, useState } from 'react';
import { apiUrl, organisationStorageKey } from '@/lib/api';

type SessionView = { user: { id: string; email: string; display_name: string }; organisation: { id: string; name: string } | null; role: string | null; permissions: string[]; organisations: { id: string; name: string; role: string }[] };

const links: [string, string, string][] = [
  ['/workflows', 'Workflows', 'workflows.read'], ['/executions', 'Executions', 'executions.read'],
  ['/approvals', 'Approvals', 'approvals.read'], ['/evaluations', 'Evaluations', 'evaluations.read'],
  ['/observability', 'Observability', 'observability.read'], ['/credentials', 'Credentials', 'credentials.read'],
  ['/integrations', 'Integrations', 'integrations.read'], ['/settings', 'Settings', 'organisation.read'],
];

export default function IdentityHeader() {
  const [session, setSession] = useState<SessionView | null>(null);
  const [loaded, setLoaded] = useState(false);
  const pathname = usePathname();
  const router = useRouter();
  const productionAuth = process.env.NEXT_PUBLIC_AUTH_MODE?.toLowerCase() === 'production';

  useEffect(() => {
    let alive = true;
    fetch(apiUrl('/api/v1/auth/me'), { cache: 'no-store' })
      .then(async (response) => response.ok ? response.json() as Promise<SessionView> : null)
      .then((view) => {
        if (!alive) return;
        setSession(view);
        if (view?.organisations.length === 1 && !window.localStorage.getItem(organisationStorageKey)) {
          window.localStorage.setItem(organisationStorageKey, view.organisations[0].id);
        }
        setLoaded(true);
      })
      .catch(() => { if (alive) setLoaded(true); });
    return () => { alive = false; };
  }, [pathname]);

  useEffect(() => {
    if (loaded && productionAuth && !session && pathname !== '/login' && pathname !== '/register') router.replace('/login');
  }, [loaded, productionAuth, session, pathname, router]);

  async function switchOrganisation(id: string) {
    window.localStorage.setItem(organisationStorageKey, id);
    const response = await fetch(apiUrl('/api/v1/auth/me'), { cache: 'no-store' });
    if (response.ok) setSession(await response.json() as SessionView);
    router.refresh();
  }

  async function logout() {
    await fetch(apiUrl('/api/v1/auth/logout'), { method: 'POST' });
    setSession(null);
    window.localStorage.removeItem(organisationStorageKey);
    router.push('/login');
  }

  return <header className="app-navigation">
    <Link className="app-brand" href="/">AtlasOps</Link>
    {session ? <>
      <nav aria-label="Primary navigation">{links.filter(([, , permission]) => session.permissions.includes(permission)).map(([href, label]) => <Link key={href} href={href}>{label}</Link>)}</nav>
      <div className="identity-controls">
        {session.organisations.length > 1 && <label className="organisation-picker"><span className="sr-only">Current organisation</span><select aria-label="Current organisation" value={session.organisation?.id ?? ''} onChange={(event) => void switchOrganisation(event.target.value)}><option value="" disabled>Select organisation</option>{session.organisations.map((org) => <option key={org.id} value={org.id}>{org.name} · {org.role}</option>)}</select></label>}
        <span className="identity-user">{session.user.display_name} · {session.role ?? 'Choose organisation'}</span>
        <button className="button secondary compact" onClick={() => void logout()}>Sign out</button>
      </div>
    </> : loaded && !productionAuth ? (
      // Local development has no sign-in, so show every page.
      <nav aria-label="Primary navigation">{links.map(([href, label]) => <Link key={href} href={href}>{label}</Link>)}</nav>
    ) : <nav aria-label="Account"><Link href="/login">Sign in</Link><Link href="/register">Create account</Link></nav>}
  </header>;
}

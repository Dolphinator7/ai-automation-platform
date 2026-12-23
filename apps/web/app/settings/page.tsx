'use client';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import { apiUrl, organisationStorageKey } from '@/lib/api';
type Org = { id: string; name: string; role: string };
export default function SettingsPage() {
  const [org, setOrg] = useState<Org | null>(null);
  useEffect(() => { fetch(apiUrl('/api/v1/auth/me')).then(r => r.ok ? r.json() : null).then(v => {
    if (v?.organisation) setOrg({ ...v.organisation, role: v.role });
    else if (v?.organisations?.length) {
      const selected = window.localStorage.getItem(organisationStorageKey);
      const found = v.organisations.find((item: Org) => item.id === selected);
      if (found) setOrg(found);
    }
  }).catch(() => undefined); }, []);
  return <main className="page-shell"><span className="eyebrow">Workspace administration</span><h1>Settings</h1><p>Manage organisation access and workspace details.</p>
    <section className="settings-grid"><Link className="card settings-card" href="/settings/organisation"><h2>Organisation</h2><p>{org?.name ?? 'View organisation details, status, and your current role.'}</p><span>{org?.role ?? 'Workspace settings'}</span></Link>
    <Link className="card settings-card" href="/settings/members"><h2>Members</h2><p>Review team access and role assignments.</p><span>Members and access</span></Link></section>
  </main>;
}

'use client';
import { useEffect, useState } from 'react';
import { apiUrl, organisationStorageKey } from '@/lib/api';
type View = { id: string; name: string; slug: string; role: string; status: string };
export default function OrganisationSettingsPage() {
  const [view, setView] = useState<View | null>(null); const [name, setName] = useState(''); const [message, setMessage] = useState('');
  useEffect(() => { fetch(apiUrl('/api/v1/auth/me')).then(r => r.ok ? r.json() : null).then(async me => {
    const id = me?.organisation?.id ?? window.localStorage.getItem(organisationStorageKey);
    if (!id) return; const response = await fetch(apiUrl('/api/v1/organisations/' + id));
    if (response.ok) { const data = await response.json(); setView(data); setName(data.name); }
  }).catch(() => undefined); }, []);
  const canManage = view?.role === 'OWNER' || view?.role === 'ADMIN';
  async function save() { if (!view) return; const response = await fetch(apiUrl('/api/v1/organisations/' + view.id), { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }) }); setMessage(response.ok ? 'Organisation updated.' : 'You do not have permission to change organisation settings.'); }
  return <main className="page-shell"><span className="eyebrow">Workspace settings</span><h1>Organisation</h1><section className="card settings-panel">
    {view ? <><dl className="identity-details"><dt>Organisation</dt><dd>{view.name}</dd><dt>Slug</dt><dd>{view.slug}</dd><dt>Your role</dt><dd>{view.role}</dd><dt>Status</dt><dd>{view.status}</dd></dl>
      {canManage && <div className="auth-form"><label>Organisation name<input value={name} onChange={e => setName(e.target.value)} /></label><button className="button primary" onClick={() => void save()}>Save changes</button></div>}
      {message && <p role="status">{message}</p>}</> : <p>Choose an organisation from the workspace selector to view its settings.</p>}
  </section></main>;
}

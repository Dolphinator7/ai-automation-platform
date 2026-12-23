'use client';

import Link from 'next/link';
import { FormEvent, useCallback, useEffect, useState } from 'react';

type Credential = { id: string; name: string; provider: string; status: string };
type Connection = { id: string; tenant_id: string; provider: string; name: string; credential_id: string; status: string; configuration: Record<string, unknown>; health: { status: string; last_checked_at: string | null; last_error: string | null }; created_at: string; updated_at: string };

const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000';
const tenantId = process.env.NEXT_PUBLIC_TENANT_ID ?? 'demo-tenant';

async function request(path: string, init: RequestInit = {}) {
  const response = await fetch(`${apiBase}${path}`, { ...init, headers: { 'X-Tenant-ID': tenantId, ...(init.body ? { 'Content-Type': 'application/json' } : {}), ...init.headers }, cache: 'no-store' });
  const body = response.status === 204 ? null : await response.json();
  if (!response.ok) throw new Error(body?.error?.message ?? body?.detail?.message ?? 'Integration request failed.');
  return body;
}

export default function IntegrationDetailPage({ params }: { params: { id: string } }) {
  const [connection, setConnection] = useState<Connection | null>(null);
  const [credentials, setCredentials] = useState<Credential[]>([]);
  const [name, setName] = useState('');
  const [credentialId, setCredentialId] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [record, credentialResult] = await Promise.all([request(`/api/v1/integrations/${params.id}`), request('/api/v1/credentials')]);
      setConnection(record);
      setName(record.name);
      setCredentialId(record.credential_id);
      setCredentials((credentialResult.items ?? []).filter((item: Credential) => item.status === 'ACTIVE'));
      setError('');
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : 'Connection details are unavailable.');
    } finally {
      setLoading(false);
    }
  }, [params.id]);

  useEffect(() => { void load(); }, [load]);

  async function mutate(path: string, method = 'POST', body?: unknown, success = 'Integration updated.') {
    setBusy(true);
    setError('');
    try {
      const result = await request(path, { method, ...(body ? { body: JSON.stringify(body) } : {}) });
      if (method === 'DELETE') { window.location.assign('/integrations'); return; }
      setConnection(result);
      setNotice(success);
    } catch (mutationError) {
      setError(mutationError instanceof Error ? mutationError.message : 'Integration could not be updated.');
    } finally { setBusy(false); }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await mutate(`/api/v1/integrations/${params.id}`, 'PATCH', { name, credential_id: credentialId }, 'Connection details saved.');
  }

  if (loading) return <main className="page-shell"><p className="empty-state">Loading connection…</p></main>;
  if (!connection) return <main className="page-shell"><p className="action-errors" role="alert">{error || 'Connection unavailable.'}</p><Link href="/integrations">Back to integrations</Link></main>;

  return (
    <main className="page-shell integration-detail-page">
      <div className="section-heading workflow-title-row"><div><span className="eyebrow">{connection.provider} connection</span><h2>{connection.name}</h2></div><Link className="button secondary" href="/integrations">All integrations</Link></div>
      <div className="workflow-status-strip"><span>Connection <strong className={`status ${connection.status.toLowerCase()}`}>{connection.status}</strong></span><span>Health <strong className={`status ${connection.health.status.toLowerCase()}`}>{connection.health.status}</strong></span><span>Last checked <strong>{connection.health.last_checked_at ? new Date(connection.health.last_checked_at).toLocaleString() : 'Never'}</strong></span></div>
      {error && <p className="action-errors" role="alert">{error}</p>}{notice && <p className="workflow-notice" role="status">{notice}</p>}
      <section className="content-grid integration-detail-grid">
        <div className="card"><div className="card-head"><h2>Connection settings</h2><span className="muted-label">Credential material stays in the credential store.</span></div>
          <form className="action-form" onSubmit={save}>
            <label>Name<input required maxLength={160} value={name} onChange={(event) => setName(event.target.value)} /></label>
            <label>Credential<select required value={credentialId} onChange={(event) => setCredentialId(event.target.value)}>{credentials.map((credential) => <option key={credential.id} value={credential.id}>{credential.name} · {credential.provider}</option>)}</select></label>
            <dl className="credential-metadata-list"><div><dt>Provider</dt><dd>{connection.provider}</dd></div><div><dt>Created</dt><dd>{new Date(connection.created_at).toLocaleString()}</dd></div><div><dt>Last safe error</dt><dd>{connection.health.last_error || 'None'}</dd></div></dl>
            <button className="button primary" disabled={busy || credentials.length === 0}>Save connection</button>
          </form>
        </div>
        <div className="card"><div className="card-head"><h2>Connection health</h2></div><p className="muted-label">Provider responses and authentication details are never displayed.</p>
          <div className="integration-actions"><button className="button primary" disabled={busy || connection.status === 'DISABLED'} onClick={() => mutate(`/api/v1/integrations/${params.id}/test`, 'POST', undefined, 'Connection test completed.')}>{busy ? 'Checking…' : 'Test connection'}</button>
            {connection.status === 'DISABLED' ? <button className="button secondary" disabled={busy} onClick={() => mutate(`/api/v1/integrations/${params.id}/enable`, 'POST', undefined, 'Connection enabled.')}>Enable</button> : <button className="button secondary" disabled={busy} onClick={() => mutate(`/api/v1/integrations/${params.id}/disable`, 'POST', undefined, 'Connection disabled.')}>Disable</button>}
            <button className="button danger-button" disabled={busy} onClick={() => { if (window.confirm('Delete this integration connection? Its credential will remain stored.')) void mutate(`/api/v1/integrations/${params.id}`, 'DELETE'); }}>Delete connection</button>
          </div>
        </div>
      </section>
    </main>
  );
}

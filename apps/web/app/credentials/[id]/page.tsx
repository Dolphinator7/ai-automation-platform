'use client';

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { useRouter } from 'next/navigation';

type Credential = {
  id: string;
  name: string;
  provider: string;
  description: string | null;
  version: number;
  encryption_key_version: string;
  status: string;
  created_at: string | null;
  updated_at: string | null;
  last_used_at: string | null;
};

type Usage = { execution_id: string | null; action_type: string; used_at: string };

const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000';
const tenantId = process.env.NEXT_PUBLIC_TENANT_ID ?? 'demo-tenant';

async function credentialRequest(path: string, init: RequestInit = {}) {
  const response = await fetch(`${apiBase}${path}`, {
    ...init,
    headers: { 'X-Tenant-ID': tenantId, ...(init.body ? { 'Content-Type': 'application/json' } : {}), ...init.headers },
    cache: 'no-store',
  });
  const body = response.status === 204 ? null : await response.json();
  if (!response.ok) throw new Error(body?.error?.message ?? body?.detail?.message ?? 'Credential request failed.');
  return body;
}

export default function CredentialDetailPage({ params }: { params: { id: string } }) {
  const router = useRouter();
  const [credential, setCredential] = useState<Credential | null>(null);
  const [usage, setUsage] = useState<Usage[]>([]);
  const [name, setName] = useState('');
  const [provider, setProvider] = useState('');
  const [description, setDescription] = useState('');
  const [secretHeader, setSecretHeader] = useState('Authorization');
  const [secretValue, setSecretValue] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);

  const loadCredential = useCallback(async () => {
    setLoading(true);
    try {
      const [record, history] = await Promise.all([
        credentialRequest(`/api/v1/credentials/${params.id}`),
        credentialRequest(`/api/v1/credentials/${params.id}/usage`),
      ]);
      setCredential(record);
      setName(record.name);
      setProvider(record.provider);
      setDescription(record.description ?? '');
      setUsage(history.items ?? []);
      setError('');
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : 'Credential details are unavailable.');
    } finally {
      setLoading(false);
    }
  }, [params.id]);

  useEffect(() => { void loadCredential(); }, [loadCredential]);

  async function saveMetadata(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      await credentialRequest(`/api/v1/credentials/${params.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ name, provider, description: description || null }),
      });
      setNotice('Credential metadata updated.');
      await loadCredential();
    } catch (updateError) {
      setError(updateError instanceof Error ? updateError.message : 'Credential could not be updated.');
    } finally {
      setBusy(false);
    }
  }

  async function rotate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      await credentialRequest(`/api/v1/credentials/${params.id}/rotate`, {
        method: 'POST',
        body: JSON.stringify({ secret: { [secretHeader]: secretValue } }),
      });
      setSecretValue('');
      setNotice('Credential rotated. Workflow references remain unchanged.');
      await loadCredential();
    } catch (rotateError) {
      setError(rotateError instanceof Error ? rotateError.message : 'Credential could not be rotated.');
    } finally {
      setBusy(false);
    }
  }

  async function revoke() {
    if (!window.confirm('Revoke this credential? Requests that use it will fail safely.')) return;
    setBusy(true);
    try {
      await credentialRequest(`/api/v1/credentials/${params.id}/revoke`, { method: 'POST' });
      setNotice('Credential revoked.');
      await loadCredential();
    } catch (revokeError) {
      setError(revokeError instanceof Error ? revokeError.message : 'Credential could not be revoked.');
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!window.confirm('Permanently delete this credential? Usage and audit history remain.')) return;
    setBusy(true);
    try {
      await credentialRequest(`/api/v1/credentials/${params.id}`, { method: 'DELETE' });
      router.push('/credentials');
    } catch (deleteError) {
      setError(deleteError instanceof Error ? deleteError.message : 'Credential could not be deleted.');
      setBusy(false);
    }
  }

  if (loading) return <main className="page-shell"><p className="empty-state">Loading credential metadata…</p></main>;
  if (!credential) return <main className="page-shell"><p className="action-errors" role="alert">{error || 'Credential unavailable.'}</p><Link href="/credentials">Back to credentials</Link></main>;

  return (
    <main className="page-shell credential-detail-page">
      <div className="section-heading workflow-title-row">
        <div><span className="eyebrow">Credential</span><h2>{credential.name}</h2></div>
        <div className="workflow-library-actions"><span className={`status ${credential.status.toLowerCase()}`}>{credential.status}</span><Link className="button secondary" href="/credentials">All credentials</Link></div>
      </div>
      <p className="muted-label">Secret values are write-only. This page only displays credential metadata.</p>
      {error && <p className="action-errors" role="alert">{error}</p>}
      {notice && <p className="workflow-notice" role="status">{notice}</p>}

      <div className="content-grid credential-detail-grid">
        <section className="card">
          <div className="card-head"><h2>Metadata</h2><span className="status-pill live">TENANT SCOPED</span></div>
          <form className="action-form" onSubmit={saveMetadata}>
            <label>Name<input required maxLength={160} value={name} onChange={(event) => setName(event.target.value)} /></label>
            <label>Provider<input required maxLength={80} value={provider} onChange={(event) => setProvider(event.target.value)} /></label>
            <label>Description<textarea rows={3} maxLength={2000} value={description} onChange={(event) => setDescription(event.target.value)} /></label>
            <dl className="credential-metadata-list">
              <div><dt>Credential version</dt><dd>{credential.version}</dd></div>
              <div><dt>Encryption key version</dt><dd>{credential.encryption_key_version}</dd></div>
              <div><dt>Created</dt><dd>{credential.created_at ? new Date(credential.created_at).toLocaleString() : '—'}</dd></div>
              <div><dt>Updated</dt><dd>{credential.updated_at ? new Date(credential.updated_at).toLocaleString() : '—'}</dd></div>
              <div><dt>Last used</dt><dd>{credential.last_used_at ? new Date(credential.last_used_at).toLocaleString() : 'Never'}</dd></div>
            </dl>
            <div className="credential-actions"><button className="button primary" disabled={busy || credential.status !== 'ACTIVE'}>Save metadata</button>{credential.status === 'ACTIVE' && <button className="button danger-button" type="button" disabled={busy} onClick={revoke}>Revoke</button>}<button className="button danger-button" type="button" disabled={busy} onClick={remove}>Delete</button></div>
          </form>
        </section>

        <section className="card">
          <div className="card-head"><h2>Rotate secret</h2><span className="muted-label">Version {credential.version}</span></div>
          {credential.status !== 'ACTIVE' ? <p className="empty-state">This credential is revoked and cannot be reactivated. Create a replacement credential and update its references.</p> : (
            <form className="action-form" onSubmit={rotate}>
              <label>Secret field<select value={secretHeader} onChange={(event) => setSecretHeader(event.target.value)}><option value="Authorization">Authorization</option><option value="X-API-Key">X-API-Key</option><option value="Api-Key">Api-Key</option></select></label>
              <label>New secret<input required type="password" autoComplete="new-password" value={secretValue} onChange={(event) => setSecretValue(event.target.value)} /></label>
              <button className="button primary" disabled={busy}>Rotate credential</button>
            </form>
          )}
        </section>
      </div>

      <section className="card credential-usage-section">
        <div className="card-head"><h2>Usage history</h2><span className="muted-label">{usage.length} calls</span></div>
        {usage.length === 0 ? <p className="empty-state">This credential has not been used by an action yet.</p> : <ul className="health-list">{usage.map((item, index) => <li key={`${item.execution_id}-${item.used_at}-${index}`}><span>{item.action_type}{item.execution_id && <small className="workflow-row-description">Execution {item.execution_id}</small>}</span><em>{new Date(item.used_at).toLocaleString()}</em></li>)}</ul>}
      </section>
    </main>
  );
}

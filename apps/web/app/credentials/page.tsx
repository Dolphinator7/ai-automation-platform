'use client';

import { FormEvent, useEffect, useState } from 'react';
import Link from 'next/link';

type Credential = {
  id: string;
  name: string;
  provider: string;
  description: string | null;
  version: number;
  status: string;
  created_at: string | null;
  updated_at: string | null;
  last_used_at: string | null;
};

const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000';
const tenantId = process.env.NEXT_PUBLIC_TENANT_ID ?? 'demo-tenant';

async function apiRequest(path: string, init: RequestInit = {}) {
  const response = await fetch(`${apiBase}${path}`, {
    ...init,
    headers: { 'X-Tenant-ID': tenantId, ...(init.body ? { 'Content-Type': 'application/json' } : {}), ...init.headers },
    cache: 'no-store',
  });
  const body = response.status === 204 ? null : await response.json();
  if (!response.ok) throw new Error(body?.error?.message ?? body?.detail?.message ?? 'Credential operation failed.');
  return body;
}

export default function CredentialsPage() {
  const [credentials, setCredentials] = useState<Credential[]>([]);
  const [name, setName] = useState('');
  const [provider, setProvider] = useState('HTTP');
  const [description, setDescription] = useState('');
  const [secretHeaderName, setSecretHeaderName] = useState('Authorization');
  const [secretValue, setSecretValue] = useState('');
  const [editingId, setEditingId] = useState('');
  const [rotatingId, setRotatingId] = useState('');
  const [editingName, setEditingName] = useState('');
  const [editingDescription, setEditingDescription] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    let disposed = false;
    async function loadCredentials() {
      try {
        const response = await apiRequest('/api/v1/credentials');
        if (!disposed) {
          setCredentials(response.items ?? []);
          setError('');
        }
      } catch (loadError) {
        if (!disposed) setError(loadError instanceof Error ? loadError.message : 'Credentials could not be loaded.');
      } finally {
        if (!disposed) setLoading(false);
      }
    }
    void loadCredentials();
    return () => { disposed = true; };
  }, [refresh]);

  async function createCredential(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await apiRequest('/api/v1/credentials', {
        method: 'POST',
        body: JSON.stringify({
          name,
          provider,
          description: description || null,
          secret: { [secretHeaderName]: secretValue },
        }),
      });
      setName('');
      setProvider('HTTP');
      setDescription('');
      setSecretHeaderName('Authorization');
      setSecretValue('');
      setNotice('Credential stored. Secret material is not returned or displayed.');
      setRefresh((value) => value + 1);
    } catch (createError) {
      setError(createError instanceof Error ? createError.message : 'Credential could not be created.');
    } finally {
      setBusy(false);
    }
  }

  async function saveMetadata(event: FormEvent<HTMLFormElement>, credentialId: string) {
    event.preventDefault();
    setBusy(true);
    try {
      await apiRequest(`/api/v1/credentials/${credentialId}`, {
        method: 'PATCH',
        body: JSON.stringify({ name: editingName, description: editingDescription || null }),
      });
      setEditingId('');
      setNotice('Credential metadata updated.');
      setError('');
      setRefresh((value) => value + 1);
    } catch (updateError) {
      setError(updateError instanceof Error ? updateError.message : 'Credential metadata could not be updated.');
    } finally {
      setBusy(false);
    }
  }

  async function rotateCredential(event: FormEvent<HTMLFormElement>, credentialId: string) {
    event.preventDefault();
    setBusy(true);
    try {
      await apiRequest(`/api/v1/credentials/${credentialId}/rotate`, {
        method: 'POST',
        body: JSON.stringify({ secret: { [secretHeaderName]: secretValue } }),
      });
      setSecretValue('');
      setRotatingId('');
      setNotice('Credential rotated. Existing workflow references were preserved.');
      setError('');
      setRefresh((value) => value + 1);
    } catch (rotateError) {
      setError(rotateError instanceof Error ? rotateError.message : 'Credential could not be rotated.');
    } finally {
      setBusy(false);
    }
  }

  async function revokeCredential(credentialId: string) {
    if (!window.confirm('Revoke this credential? Actions referencing it will fail until a new active credential is configured.')) return;
    setBusy(true);
    try {
      await apiRequest(`/api/v1/credentials/${credentialId}/revoke`, { method: 'POST' });
      setNotice('Credential revoked.');
      setError('');
      setRefresh((value) => value + 1);
    } catch (revokeError) {
      setError(revokeError instanceof Error ? revokeError.message : 'Credential could not be revoked.');
    } finally {
      setBusy(false);
    }
  }

  async function deleteCredential(credentialId: string) {
    if (!window.confirm('Permanently delete this credential? Usage history will remain.')) return;
    setBusy(true);
    try {
      await apiRequest(`/api/v1/credentials/${credentialId}`, { method: 'DELETE' });
      setNotice('Credential deleted.');
      setError('');
      setRefresh((value) => value + 1);
    } catch (deleteError) {
      setError(deleteError instanceof Error ? deleteError.message : 'Credential could not be deleted.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="page-shell credential-page">
      <div className="section-heading workflow-title-row">
        <div><span className="eyebrow">Security</span><h2>Credentials</h2></div>
        <span className="muted-label">Tenant-scoped · encrypted at rest</span>
      </div>
      <p className="muted-label">Workflows store credential references only. Secret values are write-only and never returned after submission.</p>
      {error && <p className="action-errors" role="alert">{error}</p>}
      {notice && <p className="workflow-notice" role="status">{notice}</p>}

      <section className="card credential-create">
        <div className="card-head"><h2>Store a credential</h2><span className="status-pill live">WRITE ONLY</span></div>
        <form className="action-form" onSubmit={createCredential}>
          <div className="credential-form-grid">
            <label>Name<input required maxLength={160} value={name} onChange={(event) => setName(event.target.value)} placeholder="CRM production" /></label>
            <label>Provider<select value={provider} onChange={(event) => setProvider(event.target.value)}><option value="HTTP">HTTP Request</option><option value="CUSTOM">Custom</option></select></label>
            <label>Description<input maxLength={2000} value={description} onChange={(event) => setDescription(event.target.value)} placeholder="Production CRM API" /></label>
          </div>
          <div className="credential-secret-grid">
            <label>Secret field<select value={secretHeaderName} onChange={(event) => setSecretHeaderName(event.target.value)}><option value="Authorization">Authorization</option><option value="X-API-Key">X-API-Key</option><option value="Api-Key">Api-Key</option></select></label>
            <label>Secret value<input required type="password" autoComplete="new-password" value={secretValue} onChange={(event) => setSecretValue(event.target.value)} /></label>
          </div>
          <button className="button primary action-submit" type="submit" disabled={busy}>{busy ? 'Storing…' : 'Store credential'}</button>
        </form>
      </section>

      <section className="credential-list-section">
        <div className="card-head"><h2>Stored credentials</h2><span className="muted-label">{credentials.length} total</span></div>
        {loading ? <p className="empty-state">Loading credentials…</p> : credentials.length === 0 ? <p className="empty-state">No credentials stored for this tenant.</p> : (
          <div className="credential-list">
            {credentials.map((credential) => (
              <article className="card credential-row" key={credential.id}>
                <div className="credential-summary">
                  <div><strong><Link href={`/credentials/${credential.id}`}>{credential.name}</Link></strong><small>{credential.provider} · version {credential.version}</small>{credential.description && <small>{credential.description}</small>}</div>
                  <span className={`status ${credential.status.toLowerCase()}`}>{credential.status}</span>
                  <div className="credential-dates"><small>Updated {credential.updated_at ? new Date(credential.updated_at).toLocaleDateString() : '—'}</small><small>Last used {credential.last_used_at ? new Date(credential.last_used_at).toLocaleString() : 'Never'}</small></div>
                </div>
                <div className="credential-actions">
                  <button type="button" className="button secondary" onClick={() => { setEditingId(editingId === credential.id ? '' : credential.id); setEditingName(credential.name); setEditingDescription(credential.description ?? ''); }}>Edit metadata</button>
                  {credential.status === 'ACTIVE' && <button type="button" className="button secondary" onClick={() => { setRotatingId(rotatingId === credential.id ? '' : credential.id); setSecretValue(''); }}>Rotate</button>}
                  {credential.status === 'ACTIVE' && <button type="button" className="button secondary" disabled={busy} onClick={() => revokeCredential(credential.id)}>Revoke</button>}
                  <button type="button" className="button danger-button" disabled={busy} onClick={() => deleteCredential(credential.id)}>Delete</button>
                </div>
                {editingId === credential.id && <form className="credential-inline-form" onSubmit={(event) => saveMetadata(event, credential.id)}><label>Name<input required value={editingName} onChange={(event) => setEditingName(event.target.value)} /></label><label>Description<input value={editingDescription} onChange={(event) => setEditingDescription(event.target.value)} /></label><button className="button primary" disabled={busy}>Save metadata</button></form>}
                {rotatingId === credential.id && <form className="credential-inline-form" onSubmit={(event) => rotateCredential(event, credential.id)}><label>Secret field<select value={secretHeaderName} onChange={(event) => setSecretHeaderName(event.target.value)}><option value="Authorization">Authorization</option><option value="X-API-Key">X-API-Key</option><option value="Api-Key">Api-Key</option></select></label><label>New secret<input required type="password" autoComplete="new-password" value={secretValue} onChange={(event) => setSecretValue(event.target.value)} /></label><button className="button primary" disabled={busy}>Save new secret</button></form>}
              </article>
            ))}
          </div>
        )}
      </section>
    </main>
  );
}

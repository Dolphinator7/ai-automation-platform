'use client';

import Link from 'next/link';
import { FormEvent, useEffect, useState } from 'react';

type Provider = { provider: string; name: string; description: string; capabilities: string[]; available: boolean; version: string };
type Credential = { id: string; name: string; provider: string; status: string };
type Connection = { id: string; provider: string; name: string; status: string; health: { status: string; last_checked_at: string | null; last_error: string | null } };

const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000';
const tenantId = process.env.NEXT_PUBLIC_TENANT_ID ?? 'demo-tenant';

async function request(path: string, init: RequestInit = {}) {
  const response = await fetch(`${apiBase}${path}`, {
    ...init,
    headers: { 'X-Tenant-ID': tenantId, ...(init.body ? { 'Content-Type': 'application/json' } : {}), ...init.headers },
    cache: 'no-store',
  });
  const body = response.status === 204 ? null : await response.json();
  if (!response.ok) throw new Error(body?.error?.message ?? body?.detail?.message ?? 'Integration request failed.');
  return body;
}

export default function IntegrationsPage() {
  const [providers, setProviders] = useState<Provider[]>([]);
  const [connections, setConnections] = useState<Connection[]>([]);
  const [credentials, setCredentials] = useState<Credential[]>([]);
  const [providerToConnect, setProviderToConnect] = useState('');
  const [connectionName, setConnectionName] = useState('');
  const [credentialId, setCredentialId] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  async function load() {
    setLoading(true);
    try {
      const [integrationResult, credentialResult] = await Promise.all([request('/api/v1/integrations'), request('/api/v1/credentials')]);
      setProviders(integrationResult.providers ?? []);
      setConnections(integrationResult.connections ?? []);
      setCredentials((credentialResult.items ?? []).filter((item: Credential) => item.status === 'ACTIVE'));
      setError('');
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : 'Integrations could not be loaded.');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { void load(); }, []);

  async function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      await request('/api/v1/integrations', {
        method: 'POST',
        body: JSON.stringify({ provider: providerToConnect, name: connectionName, credential_id: credentialId, configuration: {} }),
      });
      setNotice(`${providers.find((item) => item.provider === providerToConnect)?.name ?? providerToConnect} connection created.`);
      setProviderToConnect('');
      setConnectionName('');
      setCredentialId('');
      await load();
    } catch (connectError) {
      setError(connectError instanceof Error ? connectError.message : 'Connection could not be created.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="page-shell integrations-page">
      <div className="section-heading workflow-title-row">
        <div><span className="eyebrow">Integration platform</span><h2>Business connections</h2><p className="muted-label">Connect provider accounts through tenant-owned credentials.</p></div>
        <Link className="button secondary" href="/credentials">Manage credentials</Link>
      </div>
      {error && <p className="action-errors" role="alert">{error}</p>}
      {notice && <p className="workflow-notice" role="status">{notice}</p>}
      {loading ? <p className="empty-state">Loading integration providers…</p> : (
        <section className="integration-catalog" aria-label="Integration providers">
          {providers.map((provider) => {
            const providerConnections = connections.filter((connection) => connection.provider === provider.provider);
            const connecting = providerToConnect === provider.provider;
            return (
              <article className="card integration-card" key={provider.provider}>
                <div className="integration-card-heading">
                  <div><span className="integration-mark" aria-hidden="true">{provider.name.slice(0, 1)}</span><div><h3>{provider.name}</h3><span className="muted-label">{provider.provider}</span></div></div>
                  <span className={`status ${provider.available ? providerConnections.length ? 'active' : 'draft' : 'disabled'}`}>{provider.available ? providerConnections.length ? `${providerConnections.length} connected` : 'Available' : 'Coming soon'}</span>
                </div>
                <p>{provider.description}</p>
                <div className="integration-capabilities">{provider.capabilities.map((capability) => <span key={capability}>{capability.replace(':', ' · ').replaceAll('_', ' ')}</span>)}</div>
                {providerConnections.length > 0 && <ul className="integration-connection-list">{providerConnections.map((connection) => <li key={connection.id}><span>{connection.name}<small>{connection.health.status}</small></span><Link className="button secondary" href={`/integrations/${connection.id}`}>Manage</Link></li>)}</ul>}
                {!provider.available ? <button className="button secondary" type="button" disabled>Coming soon</button> : !connecting ? (
                  <button className="button primary" type="button" onClick={() => { setProviderToConnect(provider.provider); setConnectionName(`${provider.name} connection`); }}>Connect {provider.name}</button>
                ) : (
                  <form className="action-form integration-connect-form" onSubmit={connect}>
                    <label>Connection name<input required maxLength={160} value={connectionName} onChange={(event) => setConnectionName(event.target.value)} /></label>
                    <label>Existing credential<select required value={credentialId} onChange={(event) => setCredentialId(event.target.value)}><option value="">Select a credential</option>{credentials.map((credential) => <option key={credential.id} value={credential.id}>{credential.name} · {credential.provider}</option>)}</select></label>
                    {credentials.length === 0 && <p className="field-hint">Create an encrypted credential before connecting a provider.</p>}
                    <div className="workflow-actions"><button className="button primary" disabled={busy || credentials.length === 0}>{busy ? 'Connecting…' : 'Create connection'}</button><button className="button secondary" type="button" disabled={busy} onClick={() => setProviderToConnect('')}>Cancel</button></div>
                  </form>
                )}
              </article>
            );
          })}
        </section>
      )}
    </main>
  );
}

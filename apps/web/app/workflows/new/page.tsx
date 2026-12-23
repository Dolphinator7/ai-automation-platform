'use client';

import { useState } from 'react';
import { useRouter } from 'next/navigation';

const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000';
const tenantId = process.env.NEXT_PUBLIC_TENANT_ID ?? 'demo-tenant';

export default function NewWorkflowPage() {
  const router = useRouter();
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function createWorkflow(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const response = await fetch(`${apiBase}/api/v1/workflows`, {
        method: 'POST',
        headers: { 'X-Tenant-ID': tenantId, 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name,
          description: description || null,
          definition: {
            trigger: { type: 'webhook' },
            steps: [{
              id: 'http_request',
              type: 'HTTP_REQUEST',
              action_version: '1',
              config: {
                method: 'GET',
                url: 'https://api.example.com/resource',
                query_params: {},
                headers: {},
                timeout_seconds: 10,
                retry_count: 0,
              },
            }],
          },
        }),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error?.message ?? 'Workflow draft could not be created.');
      router.push(`/workflows/${body.id}`);
    } catch (createError) {
      setError(createError instanceof Error ? createError.message : 'Workflow draft could not be created.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="page-shell workflow-new-page">
      <div className="section-heading">
        <span className="eyebrow">Workflow library</span>
        <h2>New workflow</h2>
      </div>
      <section className="card workflow-new-panel">
        <form className="action-form" onSubmit={createWorkflow}>
          <label>Workflow name<input required maxLength={255} value={name} onChange={(event) => setName(event.target.value)} placeholder="Customer lead enrichment" /></label>
          <label>Description<textarea rows={3} maxLength={2000} value={description} onChange={(event) => setDescription(event.target.value)} placeholder="Enrich and route inbound leads" /></label>
          {error && <p className="action-errors" role="alert">{error}</p>}
          <div className="workflow-actions">
            <button className="button primary" type="submit" disabled={busy}>{busy ? 'Creating draft…' : 'Create draft'}</button>
            <button className="button secondary" type="button" disabled={busy} onClick={() => router.push('/workflows')}>Cancel</button>
          </div>
        </form>
      </section>
    </main>
  );
}

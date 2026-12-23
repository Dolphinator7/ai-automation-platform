'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';

type WorkflowVersion = {
  id: string;
  version: number;
  name: string;
  description: string | null;
  status: string;
  definition: { trigger: Record<string, unknown>; steps: unknown[] };
  created_at: string | null;
  published_at: string | null;
  archived_at: string | null;
};

const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000';
const tenantId = process.env.NEXT_PUBLIC_TENANT_ID ?? 'demo-tenant';

export default function WorkflowVersionsPage({ params }: { params: { id: string } }) {
  const [versions, setVersions] = useState<WorkflowVersion[]>([]);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let disposed = false;
    async function load() {
      try {
        const response = await fetch(`${apiBase}/api/v1/workflows/${params.id}/versions`, {
          headers: { 'X-Tenant-ID': tenantId },
          cache: 'no-store',
        });
        const body = await response.json();
        if (!response.ok) throw new Error(body.error?.message ?? 'Version history is unavailable.');
        if (!disposed) setVersions(body.items ?? []);
      } catch (loadError) {
        if (!disposed) setError(loadError instanceof Error ? loadError.message : 'Version history is unavailable.');
      } finally {
        if (!disposed) setLoading(false);
      }
    }
    void load();
    return () => { disposed = true; };
  }, [params.id]);

  return (
    <main className="page-shell">
      <div className="section-heading workflow-title-row">
        <div><span className="eyebrow">Workflow versions</span><h2>Version history</h2></div>
        <Link className="button secondary" href={`/workflows/${params.id}`}>Back to workflow</Link>
      </div>
      {error && <p className="action-errors" role="alert">{error}</p>}
      {loading ? <p className="empty-state">Loading versions…</p> : versions.length === 0 ? <p className="empty-state">No versions available.</p> : (
        <div className="workflow-version-list">
          {versions.map((version) => (
            <article className="card workflow-version-card" key={version.id}>
              <div className="card-head">
                <div><h2>v{version.version} · {version.name}</h2><p className="muted-label">{version.description || 'No description'}</p></div>
                <span className={`status ${version.status.toLowerCase()}`}>{version.status}</span>
              </div>
              <div className="workflow-version-dates">
                <span>Created <time>{version.created_at ? new Date(version.created_at).toLocaleString() : '—'}</time></span>
                <span>Published <time>{version.published_at ? new Date(version.published_at).toLocaleString() : '—'}</time></span>
                {version.archived_at && <span>Archived <time>{new Date(version.archived_at).toLocaleString()}</time></span>}
              </div>
              <details className="version-snapshot"><summary>Inspect immutable snapshot</summary><pre>{JSON.stringify(version.definition, null, 2)}</pre></details>
            </article>
          ))}
        </div>
      )}
    </main>
  );
}

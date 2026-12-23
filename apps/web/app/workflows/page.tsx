'use client';

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';

type WorkflowRow = {
  id: string;
  name: string;
  description: string | null;
  status: string;
  current_version_id: string | null;
  published_version_id: string | null;
  current_version_number: number | null;
  trigger_type: string | null;
  owner: string;
  last_execution_at: string | null;
  updated_at: string | null;
};

const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000';
const tenantId = process.env.NEXT_PUBLIC_TENANT_ID ?? 'demo-tenant';

function visibleStatus(status: string) {
  return status === 'ACTIVE' ? 'PUBLISHED' : status;
}

export default function WorkflowsPage() {
  const [workflowRows, setWorkflowRows] = useState<WorkflowRow[]>([]);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState('');
  const [refresh, setRefresh] = useState(0);

  const loadWorkflows = useCallback(async () => {
    setLoading(true);
    try {
      const response = await fetch(`${apiBase}/api/v1/workflows`, {
        headers: { 'X-Tenant-ID': tenantId },
        cache: 'no-store',
      });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error?.message ?? 'Workflow library is unavailable.');
      setWorkflowRows(body.items ?? []);
      setError('');
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : 'Workflow library is unavailable.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void loadWorkflows(); }, [loadWorkflows, refresh]);

  async function performAction(workflow: WorkflowRow, action: 'duplicate' | 'publish' | 'archive') {
    if (action === 'archive' && !window.confirm(`Archive "${workflow.name}"? It will no longer accept new executions.`)) return;
    const label = action === 'duplicate' ? 'duplicate' : action === 'publish' ? 'publish' : 'archive';
    setBusyId(workflow.id);
    setError('');
    setNotice('');
    try {
      const response = await fetch(`${apiBase}/api/v1/workflows/${workflow.id}/${action}`, {
        method: 'POST',
        headers: { 'X-Tenant-ID': tenantId },
      });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error?.message ?? `Workflow could not ${label}.`);
      setNotice(action === 'duplicate' ? 'Draft duplicate created.' : action === 'publish' ? 'Workflow version published.' : 'Workflow archived.');
      if (action === 'duplicate' && body.id) window.location.assign(`/workflows/${body.id}`);
      else setRefresh((value) => value + 1);
    } catch (actionError) {
      setError(actionError instanceof Error ? actionError.message : `Workflow could not ${label}.`);
    } finally {
      setBusyId('');
    }
  }

  return (
    <main className="page-shell">
      <div className="section-heading workflow-title-row">
        <div>
          <span className="eyebrow">Workflow library</span>
          <h2>Operational workflows</h2>
          <p className="muted-label">Drafts remain inactive until explicitly published.</p>
        </div>
        <div className="workflow-library-actions">
          <Link className="button secondary" href="/credentials">Credentials</Link>
          <Link className="button primary" href="/workflows/new">New workflow</Link>
        </div>
      </div>

      {error && <p className="action-errors" role="alert">{error}</p>}
      {notice && <p className="workflow-notice" role="status">{notice}</p>}

      <section className="card workflow-library-table">
        <table style={{ width: '100%', borderCollapse: 'collapse', marginTop: 8 }}>
          <thead>
            <tr style={{ textAlign: 'left', color: '#a3b3d3' }}>
              <th>Name</th><th>Status</th><th>Version</th><th>Trigger</th><th>Last execution</th><th>Owner</th><th>Updated</th><th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {workflowRows.map((workflow) => {
              const status = visibleStatus(workflow.status);
              const hasDraft = workflow.current_version_id !== workflow.published_version_id;
              return (
                <tr key={workflow.id}>
                  <td><Link className="workflow-name-link" href={`/workflows/${workflow.id}`}>{workflow.name}</Link>{workflow.description && <small className="workflow-row-description">{workflow.description}</small>}</td>
                  <td><span className={`status ${status.toLowerCase()}`}>{status}</span></td>
                  <td>v{workflow.current_version_number ?? '—'}{hasDraft && workflow.published_version_id && <small className="workflow-row-description">Draft</small>}</td>
                  <td>{workflow.trigger_type ?? '—'}</td>
                  <td>{workflow.last_execution_at ? new Date(workflow.last_execution_at).toLocaleString() : 'Never'}</td>
                  <td>{workflow.owner}</td>
                  <td>{workflow.updated_at ? new Date(workflow.updated_at).toLocaleDateString() : '—'}</td>
                  <td>
                    <div className="workflow-row-actions">
                      <Link href={`/workflows/${workflow.id}/edit`}>Edit</Link>
                      <Link href={`/workflows/${workflow.id}/versions`}>Versions</Link>
                      <Link href={`/executions?workflow_id=${workflow.id}`}>Executions</Link>
                      <button type="button" disabled={busyId === workflow.id || status === 'ARCHIVED'} onClick={() => performAction(workflow, 'duplicate')}>Duplicate</button>
                      {(status === 'DRAFT' || hasDraft) && <button type="button" disabled={busyId === workflow.id} onClick={() => performAction(workflow, 'publish')}>Publish</button>}
                      {status !== 'ARCHIVED' && <button type="button" disabled={busyId === workflow.id} onClick={() => performAction(workflow, 'archive')}>Archive</button>}
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {loading && <p className="empty-state">Loading workflows…</p>}
        {!loading && !error && workflowRows.length === 0 && <p className="empty-state">No workflows yet. Create a draft to get started.</p>}
      </section>
    </main>
  );
}

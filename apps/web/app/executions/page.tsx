'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';

type ExecutionRow = {
  id: string;
  workflow_id: string;
  status: string;
  trigger_type: string;
  workflow_version: number | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  duration_ms: number | null;
  retry_count: number;
};

const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000';
const tenantId = process.env.NEXT_PUBLIC_TENANT_ID ?? 'demo-tenant';
const activeStatuses = new Set(['QUEUED', 'RUNNING']);

function displayStatus(status: string) {
  return status === 'COMPLETED' ? 'SUCCEEDED' : status;
}

function statusClass(status: string) {
  return displayStatus(status).toLowerCase().replaceAll('_', '-');
}

function formatDuration(duration: number | null) {
  if (duration === null) return 'In progress';
  if (duration < 1000) return `${duration} ms`;
  return `${(duration / 1000).toFixed(1)} s`;
}

export default function ExecutionsPage() {
  const [executionRows, setExecutionRows] = useState<ExecutionRow[]>([]);
  const [error, setError] = useState('');
  const [refreshToken, setRefreshToken] = useState(0);
  const [hasActiveExecutions, setHasActiveExecutions] = useState(false);

  useEffect(() => {
    let disposed = false;
    async function loadExecutions() {
      try {
        const response = await fetch(`${apiBase}/api/v1/executions`, {
          headers: { 'X-Tenant-ID': tenantId },
          cache: 'no-store',
        });
        const body = await response.json();
        if (!response.ok) throw new Error(body.error?.message ?? 'Execution history is unavailable.');
        if (!disposed) {
          const items: ExecutionRow[] = body.items ?? [];
          setExecutionRows(items);
          setHasActiveExecutions(items.some((item) => activeStatuses.has(item.status)));
          setError('');
        }
      } catch (loadError) {
        if (!disposed) setError(loadError instanceof Error ? loadError.message : 'Execution history is unavailable.');
      }
    }
    void loadExecutions();
    const timer = hasActiveExecutions ? window.setInterval(loadExecutions, 2000) : undefined;
    return () => {
      disposed = true;
      if (timer !== undefined) window.clearInterval(timer);
    };
  }, [hasActiveExecutions, refreshToken]);

  return (
    <main className="page-shell">
      <div className="section-heading">
        <span className="eyebrow">Execution history</span>
        <h2>Recent automation runs</h2>
      </div>

      <div className="card">
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead>
            <tr style={{ textAlign: 'left', color: '#a3b3d3' }}>
              <th style={{ padding: '12px 8px' }}>Execution</th>
              <th style={{ padding: '12px 8px' }}>Workflow</th>
              <th style={{ padding: '12px 8px' }}>Status</th>
              <th style={{ padding: '12px 8px' }}>Trigger</th>
              <th style={{ padding: '12px 8px' }}>Version</th>
              <th style={{ padding: '12px 8px' }}>Started</th>
              <th style={{ padding: '12px 8px' }}>Completed</th>
              <th style={{ padding: '12px 8px' }}>Duration</th>
              <th style={{ padding: '12px 8px' }}>Retries</th>
            </tr>
          </thead>
          <tbody>
            {executionRows.map((row) => (
              <tr key={row.id} style={{ borderTop: '1px solid rgba(148, 163, 184, 0.18)' }}>
                <td style={{ padding: '14px 8px' }}><Link href={`/executions/${row.id}`}>{row.id}</Link></td>
                <td style={{ padding: '14px 8px' }}>{row.workflow_id}</td>
                <td style={{ padding: '14px 8px' }}><span className={`status ${statusClass(row.status)}`}>{displayStatus(row.status)}</span></td>
                <td style={{ padding: '14px 8px' }}>{row.trigger_type}</td>
                <td style={{ padding: '14px 8px' }}>{row.workflow_version ? `v${row.workflow_version}` : '—'}</td>
                <td style={{ padding: '14px 8px', color: '#a3b3d3' }}>{row.started_at ? new Date(row.started_at).toLocaleString() : 'Not started'}</td>
                <td style={{ padding: '14px 8px', color: '#a3b3d3' }}>{row.completed_at ? new Date(row.completed_at).toLocaleString() : '—'}</td>
                <td style={{ padding: '14px 8px' }}>{formatDuration(row.duration_ms)}</td>
                <td style={{ padding: '14px 8px' }}>{row.retry_count}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {error && <p className="action-errors" role="alert">{error}</p>}
        {!error && executionRows.length === 0 && <p className="empty-state">No executions found.</p>}
        <button className="button secondary execution-refresh" type="button" onClick={() => setRefreshToken((token) => token + 1)}>Refresh</button>
      </div>
    </main>
  );
}

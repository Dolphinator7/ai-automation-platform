'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';

type ExecutionStep = {
  id: string;
  step_id: string;
  step_type: string;
  action_type: string | null;
  status: string;
  attempt: number;
  duration_ms: number | null;
  retry_count: number;
  http_status_code: number | null;
  started_at: string | null;
  completed_at: string | null;
  error_code: string | null;
  error_message: string | null;
  input: Record<string, unknown> | null;
  output: Record<string, unknown> | null;
  metadata: Record<string, unknown> | null;
};

type ExecutionDetail = {
  id: string;
  workflow_id: string;
  workflow_version_id: string;
  workflow_version: number | null;
  status: string;
  trigger_type: string;
  retry_count: number;
  correlation_id: string;
  queue_wait_ms: number | null;
  approval_wait_ms: number;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  duration_ms: number | null;
  cancel_requested: boolean;
  error_code: string | null;
  error_message: string | null;
  input: unknown;
  output: unknown;
  metadata: Record<string, unknown> | null;
  steps: ExecutionStep[];
  events: { event_type: string; created_at: string }[];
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

function formatDuration(duration: number | null, startedAt: string | null = null, completedAt: string | null = null) {
  if (duration !== null) {
    if (duration < 1000) return `${duration} ms`;
    return `${(duration / 1000).toFixed(1)} s`;
  }
  if (!startedAt) return 'Not started';
  const elapsed = Math.max(0, new Date(completedAt ?? new Date().toISOString()).getTime() - new Date(startedAt).getTime());
  if (elapsed < 1000) return `${elapsed} ms`;
  return `${(elapsed / 1000).toFixed(1)} s`;
}

export default function ExecutionDetailPage({ params }: { params: { id: string } }) {
  const [execution, setExecution] = useState<ExecutionDetail | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [refreshToken, setRefreshToken] = useState(0);
  const [isActiveExecution, setIsActiveExecution] = useState(false);

  useEffect(() => {
    let disposed = false;
    async function loadExecution() {
      try {
        const response = await fetch(`${apiBase}/api/v1/executions/${params.id}`, {
          headers: { 'X-Tenant-ID': tenantId },
          cache: 'no-store',
        });
        const body = await response.json();
        if (!response.ok) throw new Error(body.error?.message ?? 'Execution is unavailable.');
        if (!disposed) {
          setExecution(body);
          setIsActiveExecution(activeStatuses.has(body.status));
          setError('');
        }
      } catch (loadError) {
        if (!disposed) setError(loadError instanceof Error ? loadError.message : 'Execution is unavailable.');
      }
    }
    void loadExecution();
    const timer = isActiveExecution
      ? window.setInterval(loadExecution, 2000)
      : undefined;
    return () => {
      disposed = true;
      if (timer !== undefined) window.clearInterval(timer);
    };
  }, [isActiveExecution, params.id, refreshToken]);

  async function cancelExecution() {
    setBusy(true);
    try {
      const response = await fetch(`${apiBase}/api/v1/executions/${params.id}/cancel`, {
        method: 'POST',
        headers: { 'X-Tenant-ID': tenantId },
      });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error?.message ?? 'Cancellation was not accepted.');
      setExecution((current) => current ? { ...current, ...body } : current);
      setError('');
      setRefreshToken((token) => token + 1);
    } catch (cancelError) {
      setError(cancelError instanceof Error ? cancelError.message : 'Cancellation was not accepted.');
    } finally {
      setBusy(false);
    }
  }

  const status = execution ? displayStatus(execution.status) : 'LOADING';
  const canCancel = execution && (activeStatuses.has(execution.status) || execution.status === 'WAITING_FOR_APPROVAL') && !execution.cancel_requested;

  return (
    <main className="page-shell">
      <div className="section-heading">
        <span className="eyebrow">Execution</span>
        <h2>{execution?.id ?? params.id}</h2>
      </div>

      {error && <p className="action-errors" role="alert">{error}</p>}
      <div className="content-grid">
        <div className="card">
          <div className="card-head">
            <h2>Status</h2>
            <span className={`status ${statusClass(status)}`}>{status}</span>
          </div>
          <ul className="health-list">
            <li><span>Workflow</span><em>{execution?.workflow_id ?? 'Loading'}</em></li>
            <li><span>Workflow version</span><em>{execution?.workflow_version ? `v${execution.workflow_version}` : execution?.workflow_version_id ?? 'Loading'}</em></li>
            <li><span>Trigger</span><em>{execution?.trigger_type ?? 'Loading'}</em></li>
            <li><span>Created</span><em>{execution ? new Date(execution.created_at).toLocaleString() : 'Loading'}</em></li>
            <li><span>Started</span><em>{execution?.started_at ? new Date(execution.started_at).toLocaleString() : 'Not started'}</em></li>
            <li><span>Completed</span><em>{execution?.completed_at ? new Date(execution.completed_at).toLocaleString() : 'In progress'}</em></li>
            <li><span>Duration</span><em>{formatDuration(execution?.duration_ms ?? null)}</em></li>
            <li><span>Queue wait</span><em>{formatDuration(execution?.queue_wait_ms ?? null)}</em></li>
            <li><span>Approval wait</span><em>{formatDuration(execution?.approval_wait_ms ?? null)}</em></li>
            <li><span>Retries</span><em>{execution?.retry_count ?? 0}</em></li>
            <li><span>Correlation ID</span><em>{execution?.correlation_id ?? 'Loading'}</em></li>
          </ul>
          {execution?.status === 'WAITING_FOR_APPROVAL' && <p>This execution is paused until a reviewer responds. <Link href="/approvals">Open approvals</Link></p>}
          {execution?.error_code && <p className="execution-error">{execution.error_code}: {execution.error_message}</p>}
          <div className="execution-actions">
            {canCancel && <button className="button secondary" type="button" disabled={busy} onClick={cancelExecution}>{busy ? 'Cancelling…' : 'Cancel execution'}</button>}
            {execution?.cancel_requested && <span className="muted-label">Cancellation requested</span>}
            <button className="button secondary" type="button" onClick={() => setRefreshToken((token) => token + 1)}>Refresh</button>
          </div>
        </div>

        <div className="card">
          <div className="card-head">
            <h2>Step timeline</h2>
          </div>
          {!execution?.steps.length && <p className="empty-state">Steps appear after a worker starts this execution.</p>}
          <ul className="execution-steps">
            {execution?.steps.map((step) => (
              <li key={step.id}>
                <div>
                  <strong>{step.step_id}</strong>
                  <small>{step.action_type ?? step.step_type}{step.http_status_code ? ` · HTTP ${step.http_status_code}` : ''}</small>
                  {step.error_code && <small className="execution-error">{step.error_code}: {step.error_message}</small>}
                  {(step.input || step.output || step.metadata) && <details className="execution-safe-details"><summary>Safe step details</summary><pre>{JSON.stringify({ input: step.input, output: step.output, metadata: step.metadata }, null, 2)}</pre></details>}
                </div>
                <span className={`status ${displayStatus(step.status).toLowerCase()}`}>{displayStatus(step.status)}</span>
                <small>{formatDuration(step.duration_ms, step.started_at, step.completed_at)} · {step.retry_count} retries</small>
              </li>
            ))}
          </ul>
        </div>
      </div>

      <section className="card execution-events">
        <div className="card-head"><h2>Execution events</h2></div>
        <ul className="health-list">
          {execution?.events.map((event, index) => (
            <li key={`${event.event_type}-${event.created_at}-${index}`}>
              <span>{event.event_type.replaceAll('_', ' ')}</span>
              <em>{new Date(event.created_at).toLocaleTimeString()}</em>
            </li>
          ))}
        </ul>
      </section>
    </main>
  );
}

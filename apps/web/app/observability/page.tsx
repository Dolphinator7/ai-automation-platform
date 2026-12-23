'use client';

import { useCallback, useEffect, useState } from 'react';
import Link from 'next/link';

const api = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000';
const tenant = process.env.NEXT_PUBLIC_TENANT_ID ?? 'demo-tenant';
type Snapshot = {
  executions: { total: number; active: number; succeeded: number; failed: number; success_rate: number; failure_rate: number; average_duration_ms: number; queue_wait_ms: number };
  queue: { depth: number; oldest_age_seconds: number };
  workers: { healthy: number; stale: number; active_jobs: number };
  ai: { invocations: number; success_rate: number; failures: number; average_latency_ms: number; provider_failures: number; schema_failures: number; latest_evaluation_score: number | null };
  integrations: { calls: number; failures: number; average_latency_ms: number };
  approvals: { pending: number; approved: number; rejected: number; expired: number; average_wait_ms: number };
  alerts: { code: string; severity: string }[];
};
type Health = { status: string; components: Record<string, string> };
type Failure = { id: string; workflow_id: string | null; error_code: string; category: string; occurred_at: string; message: string };

export default function ObservabilityPage() {
  const [data, setData] = useState<Snapshot | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [failures, setFailures] = useState<Failure[]>([]);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const load = useCallback(async () => {
    const headers = { 'X-Tenant-ID': tenant };
    const [summaryRes, healthRes, errorsRes] = await Promise.all([
      fetch(`${api}/api/v1/observability/summary`, { headers, cache: 'no-store' }),
      fetch(`${api}/api/v1/observability/health`, { headers, cache: 'no-store' }),
      fetch(`${api}/api/v1/observability/errors?limit=8`, { headers, cache: 'no-store' }),
    ]);
    const [summaryBody, healthBody, errorsBody] = await Promise.all([summaryRes.json(), healthRes.json(), errorsRes.json()]);
    if (!summaryRes.ok) throw new Error(summaryBody.error?.message ?? 'Observability data is unavailable.');
    setData(summaryBody); setHealth(healthBody); setFailures(errorsBody.items ?? []); setError('');
  }, []);
  useEffect(() => { void load().catch((cause: unknown) => setError(cause instanceof Error ? cause.message : 'Observability data is unavailable.')); }, [load, refresh]);
  const card = (label: string, value: string | number, note?: string) => <article className="card metric-card" key={label}><span className="eyebrow">{label}</span><strong>{value}</strong>{note && <small>{note}</small>}</article>;
  return <main className="page-shell">
    <section className="page-heading"><div><p className="eyebrow">Platform operations</p><h1>Observability</h1><p>Live operational snapshot from AtlasOps execution and worker records.</p></div><button className="button secondary" onClick={() => setRefresh((v) => v + 1)}>Refresh</button></section>
    {error && <p className="action-errors" role="alert">{error}</p>}
    {health && <section className="card"><div className="card-head"><h2>System health</h2><span className={`status ${health.status === 'healthy' ? 'succeeded' : 'failed'}`}>{health.status}</span></div><div className="metric-grid">{Object.entries(health.components).map(([name, status]) => card(name.replaceAll('_', ' '), status.replaceAll('_', ' ')))}</div></section>}
    {data && <>
      <section><h2>Executions</h2><div className="metric-grid">{card('Total', data.executions.total)}{card('Active', data.executions.active)}{card('Success rate', `${(data.executions.success_rate * 100).toFixed(1)}%`)}{card('Failed', data.executions.failed)}{card('Average duration', `${data.executions.average_duration_ms} ms`)}{card('Average queue wait', `${data.executions.queue_wait_ms} ms`)}</div></section>
      <section><h2>Workers and queue</h2><div className="metric-grid">{card('Healthy workers', data.workers.healthy)}{card('Stale workers', data.workers.stale)}{card('Active jobs', data.workers.active_jobs)}{card('Queue depth', data.queue.depth, `Oldest ${data.queue.oldest_age_seconds}s`)}</div></section>
      <section><h2>AI and evaluations</h2><div className="metric-grid">{card('Invocations', data.ai.invocations)}{card('Success rate', `${(data.ai.success_rate * 100).toFixed(1)}%`)}{card('Average latency', `${data.ai.average_latency_ms} ms`)}{card('Provider failures', data.ai.provider_failures)}{card('Schema failures', data.ai.schema_failures)}{card('Latest evaluation', data.ai.latest_evaluation_score === null ? '—' : `${(data.ai.latest_evaluation_score * 100).toFixed(1)}%`)}</div></section>
      <section><h2>Integrations and approvals</h2><div className="metric-grid">{card('Integration calls', data.integrations.calls)}{card('Integration failures', data.integrations.failures)}{card('Integration latency', `${data.integrations.average_latency_ms} ms`)}{card('Pending approvals', data.approvals.pending)}{card('Approved', data.approvals.approved)}{card('Rejected / expired', `${data.approvals.rejected} / ${data.approvals.expired}`)}{card('Average approval wait', `${data.approvals.average_wait_ms} ms`)}</div></section>
      <section className="card"><div className="card-head"><h2>Recent failures</h2><Link href="/executions">View executions</Link></div>{failures.length ? <ul className="health-list">{failures.map((item) => <li key={item.id}><span>{item.workflow_id ?? 'Workflow'} · {item.category} · {item.error_code}<small>{item.message}</small></span><em>{new Date(item.occurred_at).toLocaleString()}</em></li>)}</ul> : <p className="empty-state">No recent recorded errors for this tenant.</p>}</section>
      <section className="card"><div className="card-head"><h2>Alert conditions</h2></div>{data.alerts.length ? <ul className="health-list">{data.alerts.map((alert) => <li key={alert.code}><span>{alert.code.replaceAll('_', ' ')}</span><em>{alert.severity}</em></li>)}</ul> : <p className="empty-state">No active threshold conditions.</p>}</section>
    </>}
  </main>;
}

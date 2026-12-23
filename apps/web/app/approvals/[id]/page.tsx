'use client';

import Link from 'next/link';
import { useParams } from 'next/navigation';
import { useCallback, useEffect, useState } from 'react';

type Approval = { id: string; workflow_name: string; workflow_id: string; execution_id: string; execution_status: string | null; step_id: string; action_type: string; risk_level: string; action_summary: unknown; reason: string; status: string; requested_at: string; expires_at: string; resolution_reason: string | null };
const api = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000';
const tenant = process.env.NEXT_PUBLIC_TENANT_ID ?? 'demo-tenant';
const actor = process.env.NEXT_PUBLIC_ACTOR_ID ?? '';

export default function ApprovalDetailPage() {
  const params = useParams<{ id: string }>();
  const [approval, setApproval] = useState<Approval | null>(null);
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    const response = await fetch(`${api}/api/v1/approvals/${encodeURIComponent(params.id)}`, { headers: { 'X-Tenant-ID': tenant }, cache: 'no-store' });
    const body = await response.json();
    if (!response.ok) throw new Error(body.error?.message ?? 'Approval is unavailable.');
    setApproval(body);
  }, [params.id]);
  useEffect(() => { void load().catch((cause: unknown) => setError(cause instanceof Error ? cause.message : 'Approval is unavailable.')); }, [load]);
  async function resolve(outcome: 'approve' | 'reject') {
    if (outcome === 'reject' && !reason.trim()) { setError('Enter a reason before rejecting.'); return; }
    setBusy(true); setError('');
    try {
      const response = await fetch(`${api}/api/v1/approvals/${encodeURIComponent(params.id)}/${outcome}`, {
        method: 'POST', headers: { 'X-Tenant-ID': tenant, 'X-Actor-ID': actor, ...(outcome === 'reject' ? { 'Content-Type': 'application/json' } : {}) },
        ...(outcome === 'reject' ? { body: JSON.stringify({ reason }) } : {}),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error?.message ?? 'Approval could not be processed.');
      await load();
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Network request failed.'); await load().catch(() => undefined); }
    finally { setBusy(false); }
  }
  if (!approval) return <main className="page-shell"><p>{error || 'Loading approval…'}</p></main>;
  return <main className="page-shell"><Link href="/approvals">← Approval queue</Link><section className="page-heading"><div><p className="eyebrow">{approval.risk_level} risk · {approval.status}</p><h1>{approval.workflow_name}</h1><p>{approval.reason}</p></div></section>
    {error && <p className="action-errors" role="alert">{error}</p>}
    <section className="panel"><h2>Action under review</h2><dl><dt>Action</dt><dd>{approval.action_type}</dd><dt>Workflow step</dt><dd>{approval.step_id}</dd><dt>Requested</dt><dd>{new Date(approval.requested_at).toLocaleString()}</dd><dt>Expires</dt><dd>{new Date(approval.expires_at).toLocaleString()}</dd><dt>Execution</dt><dd><Link href={`/executions/${approval.execution_id}`}>{approval.execution_id} · {approval.execution_status}</Link></dd></dl><h3>Safe action summary</h3><pre>{JSON.stringify(approval.action_summary, null, 2)}</pre></section>
    {approval.status === 'PENDING' && <section className="panel"><label htmlFor="reject-reason">Rejection reason</label><textarea id="reject-reason" value={reason} onChange={(event) => setReason(event.target.value)} maxLength={1000} rows={3} /><div className="button-row"><button type="button" disabled={busy} onClick={() => void resolve('approve')}>Approve action</button><button type="button" disabled={busy || !reason.trim()} onClick={() => void resolve('reject')}>Reject action</button></div></section>}
    {approval.resolution_reason && <section className="panel"><h2>Resolution</h2><p>{approval.resolution_reason}</p></section>}
  </main>;
}

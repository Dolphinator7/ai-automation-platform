'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';

type Approval = { id: string; workflow_name: string; action_type: string; risk_level: string; status: string; requested_at: string; reason: string };
const api = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000';
const tenant = process.env.NEXT_PUBLIC_TENANT_ID ?? 'demo-tenant';

export default function ApprovalsPage() {
  const [items, setItems] = useState<Approval[]>([]);
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    fetch(`${api}/api/v1/approvals?status=PENDING`, { headers: { 'X-Tenant-ID': tenant }, cache: 'no-store' })
      .then(async (response) => { const body = await response.json(); if (!response.ok) throw new Error(body.error?.message ?? 'Approvals are unavailable.'); return body; })
      .then((body) => { if (active) setItems(body.items ?? []); })
      .catch((cause: unknown) => { if (active) setError(cause instanceof Error ? cause.message : 'Approvals are unavailable.'); });
    return () => { active = false; };
  }, []);
  return <main className="page-shell"><section className="page-heading"><div><p className="eyebrow">Human review</p><h1>Approvals</h1><p>Review actions held by workflow policy before they execute.</p></div></section>
    {error && <p className="action-errors" role="alert">{error}</p>}
    {!error && items.length === 0 && <section className="panel"><h2>No pending approvals</h2><p>Actions requiring review will appear here.</p></section>}
    <div className="card-grid">{items.map((item) => <article className="panel" key={item.id}><p className="eyebrow">{item.risk_level} risk</p><h2>{item.workflow_name}</h2><p>{item.action_type}</p><p>{item.reason}</p><p>Requested {new Date(item.requested_at).toLocaleString()}</p><Link href={`/approvals/${item.id}`}>Review approval</Link></article>)}</div>
  </main>;
}

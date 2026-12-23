'use client';

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';

type Dataset = { id: string; name: string; description: string | null; task_type: string; version: number; status: string; versions: { id: string; version: number; case_count: number }[] };
type Run = { id: string; dataset_id: string | null; dataset_name: string | null; dataset_version: number | null; task_type: string | null; provider: string; model: string; status: string; total_cases: number; passed_cases: number; failed_cases: number; score: number | null; metrics: Record<string, number>; started_at: string | null; completed_at: string | null; duration_ms: number | null; quality_gates: { status: string }[] };
const api = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000';
const tenant = process.env.NEXT_PUBLIC_TENANT_ID ?? 'demo-tenant';

async function request(path: string, init: RequestInit = {}) {
  const response = await fetch(`${api}${path}`, { ...init, headers: { 'X-Tenant-ID': tenant, ...(init.body ? { 'Content-Type': 'application/json' } : {}), ...init.headers }, cache: 'no-store' });
  const body = await response.json();
  if (!response.ok) throw new Error(body.error?.message ?? body.detail?.message ?? 'Evaluation request failed.');
  return body;
}

export default function EvaluationsPage() {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [runs, setRuns] = useState<Run[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  const load = useCallback(async () => {
    try {
      const [datasetResponse, runResponse] = await Promise.all([request('/api/v1/evaluations/datasets'), request('/api/v1/evaluations/runs')]);
      setDatasets(datasetResponse.items ?? []); setRuns(runResponse.items ?? []); setError('');
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Evaluations are unavailable.'); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  async function startRun(dataset: Dataset) {
    const latest = dataset.versions[0];
    if (!latest) return;
    setBusy(dataset.id); setError('');
    try { await request('/api/v1/evaluations/runs', { method: 'POST', body: JSON.stringify({ dataset_version_id: latest.id }) }); await load(); }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'Evaluation could not be queued.'); }
    finally { setBusy(''); }
  }
  return <main className="page-shell"><section className="page-heading"><div><p className="eyebrow">AI quality</p><h1>Evaluations</h1><p>Measure classification and extraction quality against versioned synthetic or curated datasets.</p></div></section>
    {error && <p className="action-errors" role="alert">{error}</p>}
    <section className="panel"><div className="card-head"><div><p className="eyebrow">Datasets</p><h2>Available evaluation sets</h2></div></div>
      {datasets.length === 0 ? <p>No datasets yet. Use the evaluation API or the local synthetic seed script to create one.</p> : <div className="card-grid">{datasets.map((dataset) => { const latest = dataset.versions[0]; return <article className="panel" key={dataset.id}><p className="eyebrow">{dataset.task_type} · v{latest?.version ?? dataset.version}</p><h3>{dataset.name}</h3><p>{dataset.description}</p><p>{latest?.case_count ?? 0} cases</p><button type="button" disabled={!latest || busy === dataset.id} onClick={() => void startRun(dataset)}>{busy === dataset.id ? 'Queueing…' : 'Run evaluation'}</button></article>; })}</div>}
    </section>
    <section className="panel"><div className="card-head"><div><p className="eyebrow">Run history</p><h2>Evaluation runs</h2></div><button type="button" className="button secondary" onClick={() => void load()}>Refresh</button></div>
      {runs.length === 0 ? <p>No evaluation runs yet.</p> : <div className="card-grid">{runs.map((run) => <article className="panel" key={run.id}><p className="eyebrow">{run.task_type ?? 'AI'} · {run.provider} / {run.model}</p><h3>{run.dataset_name ?? 'Dataset'}{run.dataset_version ? ` · v${run.dataset_version}` : ''}</h3><p><span className={`status ${run.status.toLowerCase()}`}>{run.status}</span></p><p>Score: {run.score === null ? 'Pending' : `${(run.score * 100).toFixed(1)}%`}</p><p>{run.passed_cases}/{run.total_cases} passed · {run.failed_cases} failed</p><p>Duration: {run.duration_ms === null ? 'In progress' : `${(run.duration_ms / 1000).toFixed(2)}s`}</p><p>Gate: {run.quality_gates[0]?.status ?? 'Not evaluated'}</p><Link href={`/evaluations/${run.id}`}>View run</Link></article>)}</div>}
    </section>
  </main>;
}

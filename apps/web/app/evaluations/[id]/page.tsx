'use client';

import Link from 'next/link';
import { useParams } from 'next/navigation';
import { useCallback, useEffect, useState } from 'react';
import type { FormEvent } from 'react';

type Run = { id: string; dataset_name: string | null; dataset_version: number | null; task_type: string | null; provider: string; model: string; status: string; total_cases: number; passed_cases: number; failed_cases: number; score: number | null; metrics: Record<string, number>; invocation_metadata: Record<string, string | number | null>; duration_ms: number | null; error_code: string | null; quality_gates: { id: string; status: string; minimum_score: number; actual_score: number | null; reason_code: string }[] };
type Result = { id: string; case_id: string; case_key: string; status: string; input: Record<string, unknown>; expected_output: unknown; validated_output: unknown; score: number; metrics: Record<string, number | boolean>; latency_ms: number | null; error_code: string | null };
const api = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000';
const tenant = process.env.NEXT_PUBLIC_TENANT_ID ?? 'demo-tenant';

async function request(path: string, init: RequestInit = {}) {
  const response = await fetch(`${api}${path}`, { ...init, headers: { 'X-Tenant-ID': tenant, ...(init.body ? { 'Content-Type': 'application/json' } : {}), ...init.headers }, cache: 'no-store' });
  const body = await response.json();
  if (!response.ok) throw new Error(body.error?.message ?? body.detail?.message ?? 'Evaluation request failed.');
  return body;
}

export default function EvaluationDetailPage() {
  const params = useParams<{ id: string }>();
  const [run, setRun] = useState<Run | null>(null);
  const [results, setResults] = useState<Result[]>([]);
  const [minimumScore, setMinimumScore] = useState('0.9');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const load = useCallback(async () => {
    const [runBody, resultBody] = await Promise.all([request(`/api/v1/evaluations/runs/${encodeURIComponent(params.id)}`), request(`/api/v1/evaluations/runs/${encodeURIComponent(params.id)}/results`)]);
    setRun(runBody); setResults(resultBody.items ?? []);
  }, [params.id]);
  useEffect(() => { void load().catch((cause: unknown) => setError(cause instanceof Error ? cause.message : 'Evaluation is unavailable.')); }, [load]);
  useEffect(() => { if (!run || !['QUEUED', 'RUNNING'].includes(run.status)) return; const timer = window.setInterval(() => { void load().catch(() => undefined); }, 3000); return () => window.clearInterval(timer); }, [run, load]);
  async function evaluateGate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true); setError('');
    try { await request('/api/v1/evaluations/quality-gates', { method: 'POST', body: JSON.stringify({ evaluation_run_id: params.id, minimum_score: Number(minimumScore) }) }); await load(); }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'Quality gate could not be evaluated.'); }
    finally { setBusy(false); }
  }
  async function cancel() {
    setBusy(true); setError('');
    try { await request(`/api/v1/evaluations/runs/${encodeURIComponent(params.id)}/cancel`, { method: 'POST' }); await load(); }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'Cancellation was not accepted.'); }
    finally { setBusy(false); }
  }
  if (!run) return <main className="page-shell"><p className="action-errors" role="alert">{error || 'Loading evaluation…'}</p></main>;
  return <main className="page-shell"><Link href="/evaluations">← Evaluations</Link><section className="page-heading"><div><p className="eyebrow">{run.task_type} · {run.provider} / {run.model}</p><h1>{run.dataset_name ?? 'Evaluation run'}{run.dataset_version ? ` · v${run.dataset_version}` : ''}</h1><p>Run <code>{run.id}</code></p></div><span className={`status ${run.status.toLowerCase()}`}>{run.status}</span></section>
    {error && <p className="action-errors" role="alert">{error}</p>}
    <section className="card-grid"><article className="panel"><p className="eyebrow">Overall score</p><h2>{run.score === null ? 'Pending' : `${(run.score * 100).toFixed(1)}%`}</h2><p>{run.passed_cases} passed · {run.failed_cases} failed · {run.total_cases} total</p></article><article className="panel"><p className="eyebrow">Metrics</p><pre>{JSON.stringify(run.metrics, null, 2)}</pre></article><article className="panel"><p className="eyebrow">Invocation</p><p>{run.duration_ms === null ? 'In progress' : `${(run.duration_ms / 1000).toFixed(2)} seconds`}</p><pre>{JSON.stringify(run.invocation_metadata, null, 2)}</pre>{run.error_code && <p>{run.error_code}</p>}</article></section>
    {['QUEUED', 'RUNNING'].includes(run.status) && <button type="button" disabled={busy} onClick={() => void cancel()}>Cancel evaluation</button>}
    {run.status === 'SUCCEEDED' && <section className="panel"><h2>Quality gate</h2><form className="action-form" onSubmit={evaluateGate}><label>Minimum score (0 to 1)<input type="number" min="0" max="1" step="0.01" value={minimumScore} onChange={(event) => setMinimumScore(event.target.value)} required /></label><button type="submit" disabled={busy}>Evaluate gate</button></form>{run.quality_gates.map((gate) => <p key={gate.id}>Gate {gate.status}: {gate.reason_code} · required {(gate.minimum_score * 100).toFixed(1)}%, actual {gate.actual_score === null ? 'unavailable' : `${(gate.actual_score * 100).toFixed(1)}%`}</p>)}</section>}
    <section className="panel"><h2>Case results</h2>{results.length === 0 ? <p>Case results will appear here as the worker processes the run.</p> : <div className="card-grid">{results.map((result) => <article className="panel" key={result.id}><p className="eyebrow">{result.case_key} · {result.status}</p><p>Score: {(result.score * 100).toFixed(1)}% · Latency: {result.latency_ms ?? '—'} ms</p>{result.error_code && <p>{result.error_code}</p>}<h3>Expected</h3><pre>{JSON.stringify(result.expected_output, null, 2)}</pre><h3>Validated output</h3><pre>{result.validated_output === null ? 'No validated output' : JSON.stringify(result.validated_output, null, 2)}</pre><details><summary>Synthetic input</summary><pre>{JSON.stringify(result.input, null, 2)}</pre></details><pre>{JSON.stringify(result.metrics, null, 2)}</pre></article>)}</div>}</section>
  </main>;
}

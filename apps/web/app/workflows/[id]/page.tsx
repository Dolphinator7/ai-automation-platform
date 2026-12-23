'use client';

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';

type WorkflowStep = { id: string; type: string; action_type?: string; action_version?: string; config: Record<string, unknown>; approval?: { requires_approval: boolean; risk_level?: string; reason?: string } };
type WorkflowDefinition = { trigger: Record<string, unknown>; steps: WorkflowStep[] };
type WorkflowVersion = { id: string; version: number; status: string; name: string; description: string | null; definition: WorkflowDefinition; created_at: string; published_at: string | null; archived_at: string | null };
type WorkflowRecord = { id: string; name: string; description: string | null; status: string; current_version_id: string | null; published_version_id: string | null; current_version: WorkflowVersion | null; published_version: WorkflowVersion | null };
type CredentialMetadata = { id: string; name: string; provider: string; status: string };
type IntegrationConnection = { id: string; provider: string; name: string; status: string };
type ValidationIssue = { code: string; path: string; message: string };

const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000';
const tenantId = process.env.NEXT_PUBLIC_TENANT_ID ?? 'demo-tenant';
const sensitiveHeader = /authorization|cookie|api[-_]?key|token|secret|password/i;

function statusClass(status: string) {
  return status.toLowerCase();
}

function parseJsonObject(value: string, label: string): Record<string, unknown> {
  const parsed: unknown = JSON.parse(value || '{}');
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) throw new Error(`${label} must be a JSON object.`);
  return parsed as Record<string, unknown>;
}

function readJson(config: Record<string, unknown>, field: string) {
  return JSON.stringify(config[field] ?? {}, null, 2);
}

export default function WorkflowDetailPage({ params }: { params: { id: string } }) {
  const [workflow, setWorkflow] = useState<WorkflowRecord | null>(null);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [definition, setDefinition] = useState<WorkflowDefinition>({ trigger: { type: 'webhook' }, steps: [] });
  const [credentials, setCredentials] = useState<CredentialMetadata[]>([]);
  const [integrations, setIntegrations] = useState<IntegrationConnection[]>([]);
  const [versions, setVersions] = useState<WorkflowVersion[]>([]);
  const [validationErrors, setValidationErrors] = useState<ValidationIssue[]>([]);
  const [jsonErrors, setJsonErrors] = useState<Record<string, string>>({});
  const [jsonText, setJsonText] = useState<Record<string, string>>({});
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);

  async function request(path: string, init: RequestInit = {}) {
    const response = await fetch(`${apiBase}${path}`, {
      ...init,
      headers: { 'X-Tenant-ID': tenantId, ...(init.body ? { 'Content-Type': 'application/json' } : {}), ...init.headers },
      cache: 'no-store',
    });
    const body = response.status === 204 ? null : await response.json();
    if (!response.ok) throw new Error(body?.error?.message ?? body?.detail?.message ?? 'The request could not be completed.');
    return body;
  }

  const loadWorkflow = useCallback(async () => {
    setLoading(true);
    try {
      const [workflowBody, credentialsBody, versionsBody, integrationsBody] = await Promise.all([
        request(`/api/v1/workflows/${params.id}`),
        request('/api/v1/credentials'),
        request(`/api/v1/workflows/${params.id}/versions`),
        request('/api/v1/integrations'),
      ]);
      setWorkflow(workflowBody);
      setName(workflowBody.current_version?.name ?? workflowBody.name);
      setDescription(workflowBody.current_version?.description ?? workflowBody.description ?? '');
      setDefinition(workflowBody.current_version?.definition ?? { trigger: { type: 'webhook' }, steps: [] });
      setCredentials(credentialsBody.items ?? []);
      setIntegrations(integrationsBody.connections ?? []);
      setVersions(versionsBody.items ?? []);
      setJsonErrors({});
      setJsonText({});
      setError('');
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : 'Workflow could not be loaded.');
    } finally {
      setLoading(false);
    }
  }, [params.id]);

  useEffect(() => {
    void loadWorkflow();
  }, [loadWorkflow]);

  const currentVersion = workflow?.current_version;
  const canEdit = currentVersion?.status === 'DRAFT' && workflow?.status !== 'ARCHIVED';

  function updateStep(index: number, update: (step: WorkflowStep) => WorkflowStep) {
    setDefinition((current) => ({
      ...current,
      steps: current.steps.map((step, stepIndex) => stepIndex === index ? update(step) : step),
    }));
    setValidationErrors([]);
    setNotice('');
  }

  function addHttpRequest() {
    const stepId = `http_request_${definition.steps.length + 1}`;
    setDefinition((current) => ({
      ...current,
      steps: [...current.steps, {
        id: stepId,
        type: 'HTTP_REQUEST',
        action_version: '1',
        config: { method: 'GET', url: 'https://api.example.com/resource', query_params: {}, headers: {}, timeout_seconds: 10, retry_count: 0 },
      }],
    }));
  }

  function addSlackMessage() {
    const stepId = `slack_send_message_${definition.steps.length + 1}`;
    setDefinition((current) => ({
      ...current,
      steps: [...current.steps, {
        id: stepId,
        type: 'action',
        action_type: 'SLACK_SEND_MESSAGE',
        action_version: '1',
        config: { connection_id: '', channel: '', message: '' },
      }],
    }));
  }

  function addAIClassify() {
    const stepId = `ai_classify_${definition.steps.length + 1}`;
    setDefinition((current) => ({
      ...current,
      steps: [...current.steps, {
        id: stepId,
        type: 'AI_CLASSIFY',
        action_version: '1',
        config: { text: '{{trigger.text}}', labels: ['HIGH_PRIORITY', 'NORMAL'] },
      }],
    }));
  }

  function addAIExtract() {
    const stepId = `ai_extract_${definition.steps.length + 1}`;
    setDefinition((current) => ({
      ...current,
      steps: [...current.steps, {
        id: stepId,
        type: 'AI_EXTRACT',
        action_version: '1',
        config: { text: '{{trigger.text}}', schema: { type: 'object', properties: { summary: { type: 'string' } }, required: ['summary'], additionalProperties: false } },
      }],
    }));
  }

  function updateTriggerType(type: string) {
    setDefinition((current) => ({
      ...current,
      trigger: type === 'schedule'
        ? { type, frequency: 'interval', interval_minutes: 15, timezone: 'UTC' }
        : { type },
    }));
    setValidationErrors([]);
  }

  function updateSchedule(field: string, value: string | number) {
    setDefinition((current) => ({ ...current, trigger: { ...current.trigger, [field]: value } }));
  }

  function moveStep(index: number, offset: number) {
    setDefinition((current) => {
      const steps = [...current.steps];
      const target = index + offset;
      if (target < 0 || target >= steps.length) return current;
      [steps[index], steps[target]] = [steps[target], steps[index]];
      return { ...current, steps };
    });
  }

  async function runWorkflowAction(action: 'draft' | 'validate' | 'publish' | 'archive') {
    if (busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      if (action === 'draft') {
        if (jsonErrors && Object.keys(jsonErrors).length) throw new Error('Fix invalid JSON fields before saving this draft.');
        await request(`/api/v1/workflows/${params.id}/draft`, {
          method: 'PUT',
          body: JSON.stringify({ name, description: description || null, definition }),
        });
        setNotice('Draft saved. It is not published.');
        setValidationErrors([]);
      } else if (action === 'validate') {
        const result = await request(`/api/v1/workflows/${params.id}/validate`, { method: 'POST' });
        setValidationErrors(result.errors ?? []);
        setNotice(result.valid ? 'Draft is valid and ready to publish.' : 'Draft needs changes before it can be published.');
      } else if (action === 'publish') {
        if (!window.confirm(`Publish version ${currentVersion?.version ?? ''}? This changes the version used by new triggers.`)) return;
        const result = await request(`/api/v1/workflows/${params.id}/publish`, { method: 'POST' });
        setNotice(`Version ${result.current_version_id ? currentVersion?.version : ''} published.`);
        setValidationErrors([]);
        await loadWorkflow();
      } else {
        if (!window.confirm('Archive this workflow? It will no longer accept new triggers.')) return;
        await request(`/api/v1/workflows/${params.id}/archive`, { method: 'POST' });
        setNotice('Workflow archived.');
        await loadWorkflow();
      }
    } catch (actionError) {
      setError(actionError instanceof Error ? actionError.message : 'Workflow action failed.');
      if (action === 'publish') {
        try {
          const result = await request(`/api/v1/workflows/${params.id}/validate`, { method: 'POST' });
          setValidationErrors(result.errors ?? []);
        } catch {
          setValidationErrors([]);
        }
      }
    } finally {
      setBusy(false);
    }
  }

  async function triggerManually() {
    setBusy(true);
    setError('');
    try {
      const result = await request(`/api/v1/workflows/${params.id}/trigger`, {
        method: 'POST',
        headers: { 'Idempotency-Key': `manual-${crypto.randomUUID()}` },
        body: JSON.stringify({ payload: {} }),
      });
      setNotice(`Execution queued: ${result.execution_id}`);
    } catch (triggerError) {
      setError(triggerError instanceof Error ? triggerError.message : 'Workflow could not be triggered.');
    } finally { setBusy(false); }
  }

  if (loading) return <main className="page-shell"><p className="empty-state">Loading workflow…</p></main>;
  if (!workflow) return <main className="page-shell"><p className="action-errors" role="alert">{error || 'Workflow unavailable.'}</p></main>;

  return (
    <main className="page-shell workflow-builder">
      <div className="section-heading workflow-title-row">
        <div>
          <span className="eyebrow">Workflow builder</span>
          <h2>{name || workflow.name}</h2>
        </div>
        <div className="workflow-library-actions">
          <Link className="button secondary" href={`/workflows/${params.id}/versions`}>Version history</Link>
          <Link className="button secondary" href="/credentials">Manage credentials</Link>
        </div>
      </div>

      {error && <p className="action-errors" role="alert">{error}</p>}
      {notice && <p className="workflow-notice" role="status">{notice}</p>}

      <div className="workflow-status-strip">
        <span>Workflow <strong className={`status ${statusClass(workflow.status)}`}>{workflow.status}</strong></span>
        <span>Editing version <strong>v{currentVersion?.version ?? '—'}</strong></span>
        <span>Version state <strong className={`status ${statusClass(currentVersion?.status ?? 'DRAFT')}`}>{currentVersion?.status ?? 'DRAFT'}</strong></span>
        <span>Published version <strong>{workflow.published_version?.version ? `v${workflow.published_version.version}` : 'None'}</strong></span>
      </div>

      {workflow.status === 'ARCHIVED' ? (
        <p className="empty-state">Archived workflows are read-only.</p>
      ) : !canEdit ? (
        <section className="card workflow-readonly">
          <div className="card-head"><h2>Published version is immutable</h2><button className="button primary" type="button" disabled={busy} onClick={() => { setBusy(true); request(`/api/v1/workflows/${params.id}/drafts`, { method: 'POST' }).then(loadWorkflow).then(() => setNotice('A new draft was created from the published version.')).catch((draftError) => setError(draftError instanceof Error ? draftError.message : 'Draft could not be created.')).finally(() => setBusy(false)); }}>{busy ? 'Creating…' : 'Create draft'}</button></div>
          <p className="muted-label">Editing a published workflow creates a new draft; running executions keep their original version.</p>
        </section>
      ) : (
        <>
          <section className="card workflow-metadata">
            <div className="card-head"><h2>Workflow metadata</h2><span className="status draft">DRAFT</span></div>
            <div className="action-form workflow-meta-grid">
              <label>Name<input value={name} onChange={(event) => setName(event.target.value)} maxLength={255} /></label>
              <label>Description<textarea rows={2} value={description} onChange={(event) => setDescription(event.target.value)} /></label>
              <label>Trigger<select value={String(definition.trigger.type ?? 'webhook')} onChange={(event) => updateTriggerType(event.target.value)}>{['webhook', 'manual', 'schedule'].map((type) => <option key={type} value={type}>{type}</option>)}</select></label>
              {definition.trigger.type === 'schedule' && <>
                <label>Schedule<select value={String(definition.trigger.frequency ?? 'interval')} onChange={(event) => { const frequency = event.target.value; setDefinition((current) => ({ ...current, trigger: frequency === 'interval' ? { type: 'schedule', frequency, interval_minutes: 15, timezone: 'UTC' } : frequency === 'daily' ? { type: 'schedule', frequency, at: '09:00', timezone: 'UTC' } : frequency === 'weekly' ? { type: 'schedule', frequency, at: '09:00', weekday: 0, timezone: 'UTC' } : { type: 'schedule', frequency, timezone: 'UTC' } })); }}>{['interval', 'hourly', 'daily', 'weekly'].map((frequency) => <option key={frequency} value={frequency}>{frequency === 'interval' ? 'Every N minutes' : frequency === 'hourly' ? 'Every hour' : frequency === 'daily' ? 'Daily at a time' : 'Weekly on a day'}</option>)}</select></label>
                {definition.trigger.frequency === 'interval' && <label>Interval (minutes)<input type="number" min={1} max={1440} value={Number(definition.trigger.interval_minutes ?? 15)} onChange={(event) => updateSchedule('interval_minutes', Number(event.target.value))} /></label>}
                {(definition.trigger.frequency === 'daily' || definition.trigger.frequency === 'weekly') && <label>Local time<input type="time" value={String(definition.trigger.at ?? '09:00')} onChange={(event) => updateSchedule('at', event.target.value)} /></label>}
                {definition.trigger.frequency === 'weekly' && <label>Day<select value={Number(definition.trigger.weekday ?? 0)} onChange={(event) => updateSchedule('weekday', Number(event.target.value))}>{['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'].map((day, index) => <option key={day} value={index}>{day}</option>)}</select></label>}
                {definition.trigger.frequency !== 'hourly' && <label>Timezone<input value={String(definition.trigger.timezone ?? 'UTC')} onChange={(event) => updateSchedule('timezone', event.target.value)} placeholder="Africa/Lagos" /></label>}
              </>}
            </div>
          </section>

          <section className="workflow-nodes">
            <div className="card-head workflow-node-heading"><div><span className="eyebrow">Execution order</span><h2>Workflow steps</h2></div><div className="workflow-library-actions"><button className="button secondary" type="button" onClick={addHttpRequest}>Add HTTP Request</button><button className="button secondary" type="button" onClick={addSlackMessage} disabled={!integrations.some((item) => item.provider === 'SLACK' && item.status === 'ACTIVE')}>Add Slack message</button><button className="button secondary" type="button" onClick={addAIClassify}>Add AI classify</button><button className="button secondary" type="button" onClick={addAIExtract}>Add AI extract</button></div></div>
            {definition.steps.length === 0 && <p className="empty-state">Add a step to make this workflow publishable.</p>}
            {definition.steps.map((step, index) => {
              const httpAction = step.type === 'HTTP_REQUEST' || step.type === 'action' && (step.action_type ?? step.config.action_type) === 'HTTP_REQUEST';
              const actionType = String(step.action_type ?? step.config.action_type ?? step.type);
              const slackAction = actionType === 'SLACK_SEND_MESSAGE';
              const aiClassifyAction = actionType === 'AI_CLASSIFY';
              const aiExtractAction = actionType === 'AI_EXTRACT';
              const updateConfig = (key: string, value: unknown) => updateStep(index, (current) => ({ ...current, config: { ...current.config, [key]: value } }));
              const updateJsonConfig = (key: string, text: string) => {
                const fieldKey = `${step.id}.${key}`;
                setJsonText((current) => ({ ...current, [fieldKey]: text }));
                try {
                  const parsed = parseJsonObject(text, key);
                  setJsonErrors((current) => { const next = { ...current }; delete next[fieldKey]; return next; });
                  updateConfig(key, parsed);
                } catch (parseError) {
                  setJsonErrors((current) => ({ ...current, [fieldKey]: parseError instanceof Error ? parseError.message : 'Invalid JSON.' }));
                }
              };
              return (
                <article className="card workflow-node" key={step.id}>
                  <div className="workflow-node-top">
                    <span className="workflow-node-number">{String(index + 1).padStart(2, '0')}</span>
                    <label className="workflow-node-id">Step ID<input value={step.id} onChange={(event) => updateStep(index, (current) => ({ ...current, id: event.target.value }))} /></label>
                    <span className="workflow-node-type">{actionType}{step.action_version ? ` · v${step.action_version}` : ''}</span>
                    <div className="workflow-node-controls">
                      <button type="button" aria-label={`Move ${step.id} up`} disabled={index === 0} onClick={() => moveStep(index, -1)}>↑</button>
                      <button type="button" aria-label={`Move ${step.id} down`} disabled={index === definition.steps.length - 1} onClick={() => moveStep(index, 1)}>↓</button>
                      <button type="button" aria-label={`Remove ${step.id}`} onClick={() => setDefinition((current) => ({ ...current, steps: current.steps.filter((_, stepIndex) => stepIndex !== index) }))}>×</button>
                    </div>
                  </div>
                  {httpAction ? (
                    <div className="action-form workflow-node-form">
                      <label>Action type<select value="HTTP_REQUEST" onChange={() => undefined} disabled><option value="HTTP_REQUEST">HTTP Request</option></select></label>
                      <div className="action-form-row">
                        <label>Method<select value={String(step.config.method ?? 'GET')} onChange={(event) => updateConfig('method', event.target.value)}>{['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((method) => <option key={method}>{method}</option>)}</select></label>
                        <label>Timeout (seconds)<input type="number" min="0.1" max="30" step="0.1" value={Number(step.config.timeout_seconds ?? 10)} onChange={(event) => updateConfig('timeout_seconds', Number(event.target.value))} /></label>
                        <label>HTTP retries<input type="number" min="0" max="3" step="1" value={Number(step.config.retry_count ?? 0)} onChange={(event) => updateConfig('retry_count', Number(event.target.value))} /></label>
                      </div>
                      <label>URL<input value={String(step.config.url ?? '')} onChange={(event) => updateConfig('url', event.target.value)} placeholder="https://api.example.com/resource" /></label>
                      <label>Credential<select value={String(step.config.credential_id ?? '')} onChange={(event) => updateConfig('credential_id', event.target.value || undefined)}><option value="">No credential</option>{credentials.filter((credential) => credential.status === 'ACTIVE').map((credential) => <option key={credential.id} value={credential.id}>{credential.name} · {credential.provider}</option>)}</select></label>
                      <div className="action-form-row workflow-json-row">
                        <label>Query parameters (JSON)<textarea rows={4} spellCheck={false} value={jsonText[`${step.id}.query_params`] ?? readJson(step.config, 'query_params')} onChange={(event) => updateJsonConfig('query_params', event.target.value)} />{jsonErrors[`${step.id}.query_params`] && <small className="field-error">{jsonErrors[`${step.id}.query_params`]}</small>}</label>
                        <label>Headers (JSON)<textarea rows={4} spellCheck={false} value={jsonText[`${step.id}.headers`] ?? readJson(step.config, 'headers')} onChange={(event) => updateJsonConfig('headers', event.target.value)} />{Object.keys((step.config.headers ?? {}) as Record<string, unknown>).some((header) => sensitiveHeader.test(header)) && <small className="field-error">Use a credential reference for secret headers.</small>}{jsonErrors[`${step.id}.headers`] && <small className="field-error">{jsonErrors[`${step.id}.headers`]}</small>}</label>
                      </div>
                      <label>JSON body<textarea className="action-json-input" rows={5} spellCheck={false} value={jsonText[`${step.id}.json_body`] ?? JSON.stringify(step.config.json_body ?? {}, null, 2)} onChange={(event) => { const fieldKey = `${step.id}.json_body`; setJsonText((current) => ({ ...current, [fieldKey]: event.target.value })); try { updateConfig('json_body', JSON.parse(event.target.value)); setJsonErrors((current) => { const next = { ...current }; delete next[fieldKey]; return next; }); } catch { setJsonErrors((current) => ({ ...current, [fieldKey]: 'Request body must be valid JSON.' })); } }} />{jsonErrors[`${step.id}.json_body`] && <small className="field-error">{jsonErrors[`${step.id}.json_body`]}</small>}</label>
                    </div>
                  ) : slackAction ? (
                    <div className="action-form workflow-node-form">
                      <label>Integration connection<select required value={String(step.config.connection_id ?? '')} onChange={(event) => updateConfig('connection_id', event.target.value)}><option value="">Select Slack connection</option>{integrations.filter((integration) => integration.provider === 'SLACK' && integration.status === 'ACTIVE').map((integration) => <option key={integration.id} value={integration.id}>{integration.name}</option>)}</select></label>
                      <label>Channel<input required value={String(step.config.channel ?? '')} onChange={(event) => updateConfig('channel', event.target.value)} placeholder="#sales" /></label>
                      <label>Message<textarea required rows={4} maxLength={40000} value={String(step.config.message ?? '')} onChange={(event) => updateConfig('message', event.target.value)} placeholder="Write a Slack message" /></label>
                    </div>
                  ) : aiClassifyAction ? (
                    <div className="action-form workflow-node-form">
                      <label>Input text or workflow variable<textarea required rows={4} maxLength={20000} value={String(step.config.text ?? '')} onChange={(event) => updateConfig('text', event.target.value)} placeholder="{{trigger.text}}" /></label>
                      <label>Allowed labels (comma separated)<input required value={Array.isArray(step.config.labels) ? step.config.labels.join(', ') : ''} onChange={(event) => updateConfig('labels', event.target.value.split(',').map((label) => label.trim()).filter(Boolean))} placeholder="HIGH_PRIORITY, NORMAL" /></label>
                      <label>System instruction<textarea rows={3} maxLength={4000} value={String(step.config.system_instruction ?? '')} onChange={(event) => updateConfig('system_instruction', event.target.value)} placeholder="Classify the untrusted input using only one of the allowed labels." /></label>
                    </div>
                  ) : aiExtractAction ? (
                    <div className="action-form workflow-node-form">
                      <label>Input text or workflow variable<textarea required rows={4} maxLength={20000} value={String(step.config.text ?? '')} onChange={(event) => updateConfig('text', event.target.value)} placeholder="{{trigger.text}}" /></label>
                      <label>Extraction schema (JSON)<textarea required rows={7} spellCheck={false} value={jsonText[`${step.id}.schema`] ?? JSON.stringify(step.config.schema ?? {}, null, 2)} onChange={(event) => updateJsonConfig('schema', event.target.value)} />{jsonErrors[`${step.id}.schema`] && <small className="field-error">{jsonErrors[`${step.id}.schema`]}</small>}</label>
                      <label>System instruction<textarea rows={3} maxLength={4000} value={String(step.config.system_instruction ?? '')} onChange={(event) => updateConfig('system_instruction', event.target.value)} placeholder="Extract only information supported by the untrusted input." /></label>
                    </div>
                  ) : (
                    <label className="workflow-legacy-config">Existing step configuration (JSON)<textarea rows={4} spellCheck={false} value={jsonText[`${step.id}.config`] ?? JSON.stringify(step.config, null, 2)} onChange={(event) => { const fieldKey = `${step.id}.config`; setJsonText((current) => ({ ...current, [fieldKey]: event.target.value })); try { const config = parseJsonObject(event.target.value, 'Step configuration'); setJsonErrors((current) => { const next = { ...current }; delete next[fieldKey]; return next; }); updateStep(index, (current) => ({ ...current, config })); } catch { setJsonErrors((current) => ({ ...current, [fieldKey]: 'Configuration must be a JSON object.' })); } }} />{jsonErrors[`${step.id}.config`] && <small className="field-error">{jsonErrors[`${step.id}.config`]}</small>}</label>
                  )}
                  {(httpAction || slackAction) && <div className="action-form workflow-node-form approval-policy"><label><input type="checkbox" checked={step.approval?.requires_approval === true} onChange={(event) => updateStep(index, (current) => ({ ...current, approval: event.target.checked ? { requires_approval: true, risk_level: current.approval?.risk_level ?? 'HIGH', reason: current.approval?.reason ?? 'Review this action before it runs.' } : undefined }))} /> Requires human approval</label>{step.approval?.requires_approval && <label>Risk level<select value={step.approval.risk_level ?? 'MEDIUM'} onChange={(event) => updateStep(index, (current) => ({ ...current, approval: current.approval ? { ...current.approval, risk_level: event.target.value } : undefined }))}>{['LOW', 'MEDIUM', 'HIGH', 'CRITICAL'].map((risk) => <option key={risk}>{risk}</option>)}</select></label>}</div>}
                </article>
              );
            })}
          </section>

          {validationErrors.length > 0 && <section className="card workflow-validation" aria-live="polite"><div className="card-head"><h2>Validation errors</h2><span className="status failed">{validationErrors.length} issues</span></div><ul>{validationErrors.map((issue, index) => <li key={`${issue.path}-${issue.code}-${index}`}><strong>{issue.path}</strong><span>{issue.message}</span><small>{issue.code}</small></li>)}</ul></section>}

          <div className="workflow-actions">
            <button className="button secondary" type="button" disabled={busy} onClick={() => runWorkflowAction('validate')}>{busy ? 'Working…' : 'Validate draft'}</button>
            <button className="button secondary" type="button" disabled={busy} onClick={() => runWorkflowAction('draft')}>Save draft</button>
            <button className="button primary" type="button" disabled={busy} onClick={() => runWorkflowAction('publish')}>Publish</button>
            <button className="button danger-button" type="button" disabled={busy} onClick={() => runWorkflowAction('archive')}>Archive</button>
          </div>
        </>
      )}
      {workflow.status === 'PUBLISHED' && workflow.published_version?.definition.trigger.type === 'manual' && <button className="button secondary manual-trigger-button" type="button" disabled={busy} onClick={triggerManually}>{busy ? 'Queueing…' : 'Run manually'}</button>}

      <section className="card workflow-history">
        <div className="card-head"><h2>Version history</h2><span className="muted-label">{versions.length} versions</span></div>
        <ol>{versions.map((version) => <li key={version.id}><div><strong>v{version.version} · {version.name}</strong><small>Created {version.created_at ? new Date(version.created_at).toLocaleString() : '—'}</small>{version.published_at && <small>Published {new Date(version.published_at).toLocaleString()}</small>}{version.archived_at && <small>Archived {new Date(version.archived_at).toLocaleString()}</small>}<details className="version-snapshot"><summary>View snapshot</summary><pre>{JSON.stringify(version.definition, null, 2)}</pre></details></div><span className={`status ${statusClass(version.status)}`}>{version.status}</span></li>)}</ol>
      </section>
    </main>
  );
}

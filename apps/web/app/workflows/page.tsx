const workflowRows = [
  { id: 'wf-lead-qual', name: 'Lead qualification', status: 'ACTIVE', version: 3, lastRun: '2 min ago', created: '2026-09-20' },
  { id: 'wf-support', name: 'Support triage', status: 'DRAFT', version: 1, lastRun: 'Never', created: '2026-09-21' },
  { id: 'wf-invoice', name: 'Invoice processing', status: 'ACTIVE', version: 2, lastRun: '18 min ago', created: '2026-09-18' },
];

export default function WorkflowsPage() {
  return (
    <main className="page-shell">
      <div className="section-heading">
        <span className="eyebrow">Workflow library</span>
        <h2>Operational workflows</h2>
      </div>

      <div className="card">
        <div className="card-head">
          <h2>All workflows</h2>
          <button className="button primary">New workflow</button>
        </div>

        <table style={{ width: '100%', borderCollapse: 'collapse', marginTop: 20 }}>
          <thead>
            <tr style={{ textAlign: 'left', color: '#a3b3d3' }}>
              <th style={{ padding: '12px 8px' }}>Name</th>
              <th style={{ padding: '12px 8px' }}>Status</th>
              <th style={{ padding: '12px 8px' }}>Version</th>
              <th style={{ padding: '12px 8px' }}>Last run</th>
              <th style={{ padding: '12px 8px' }}>Created</th>
            </tr>
          </thead>
          <tbody>
            {workflowRows.map((workflow) => (
              <tr key={workflow.id} style={{ borderTop: '1px solid rgba(148, 163, 184, 0.18)' }}>
                <td style={{ padding: '14px 8px' }}>{workflow.name}</td>
                <td style={{ padding: '14px 8px' }}><span className={`status ${workflow.status.toLowerCase()}`}>{workflow.status}</span></td>
                <td style={{ padding: '14px 8px' }}>v{workflow.version}</td>
                <td style={{ padding: '14px 8px', color: '#a3b3d3' }}>{workflow.lastRun}</td>
                <td style={{ padding: '14px 8px', color: '#a3b3d3' }}>{workflow.created}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </main>
  );
}

const executionRows = [
  { id: 'EX-1023', workflow: 'Lead qualification', status: 'COMPLETED', trigger: 'webhook', started: '2m ago' },
  { id: 'EX-1022', workflow: 'Support triage', status: 'WAITING_APPROVAL', trigger: 'event', started: '11m ago' },
  { id: 'EX-1021', workflow: 'Invoice processing', status: 'FAILED', trigger: 'manual', started: '26m ago' },
];

export default function ExecutionsPage() {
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
              <th style={{ padding: '12px 8px' }}>Started</th>
            </tr>
          </thead>
          <tbody>
            {executionRows.map((row) => (
              <tr key={row.id} style={{ borderTop: '1px solid rgba(148, 163, 184, 0.18)' }}>
                <td style={{ padding: '14px 8px' }}>{row.id}</td>
                <td style={{ padding: '14px 8px' }}>{row.workflow}</td>
                <td style={{ padding: '14px 8px' }}><span className={`status ${row.status.toLowerCase().replace(/\s+/g, '-')}`}>{row.status}</span></td>
                <td style={{ padding: '14px 8px' }}>{row.trigger}</td>
                <td style={{ padding: '14px 8px', color: '#a3b3d3' }}>{row.started}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </main>
  );
}

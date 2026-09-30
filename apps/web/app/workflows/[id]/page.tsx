export default function WorkflowDetailPage() {
  return (
    <main className="page-shell">
      <div className="section-heading">
        <span className="eyebrow">Workflow</span>
        <h2>Lead qualification</h2>
      </div>

      <div className="content-grid">
        <div className="card">
          <div className="card-head">
            <h2>Workflow summary</h2>
            <span className="status active">ACTIVE</span>
          </div>
          <ul className="health-list">
            <li><span>Current version</span><em className="good">v3</em></li>
            <li><span>Trigger</span><em className="good">manual</em></li>
            <li><span>Created by</span><em className="good">Ops Lead</em></li>
          </ul>
        </div>

        <div className="card">
          <div className="card-head">
            <h2>Definition</h2>
          </div>
          <pre style={{ whiteSpace: 'pre-wrap', color: '#dbeafe' }}>
{`{
  "trigger": { "type": "webhook" },
  "steps": [
    { "id": "validate_lead", "type": "transform", "config": {} },
    { "id": "classify_lead", "type": "ai", "config": {} },
    { "id": "notify_sales", "type": "notification", "config": {} }
  ]
}`}
          </pre>
        </div>
      </div>
    </main>
  );
}

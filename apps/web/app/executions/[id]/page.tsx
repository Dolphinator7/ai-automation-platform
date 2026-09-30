export default function ExecutionDetailPage() {
  return (
    <main className="page-shell">
      <div className="section-heading">
        <span className="eyebrow">Execution</span>
        <h2>EX-1023</h2>
      </div>

      <div className="content-grid">
        <div className="card">
          <div className="card-head">
            <h2>Status</h2>
            <span className="status completed">COMPLETED</span>
          </div>
          <ul className="health-list">
            <li><span>Workflow</span><em className="good">Lead qualification</em></li>
            <li><span>Version</span><em className="good">v3</em></li>
            <li><span>Duration</span><em className="good">1m 42s</em></li>
          </ul>
        </div>

        <div className="card">
          <div className="card-head">
            <h2>Step timeline</h2>
          </div>
          <ul className="health-list">
            <li><span>validate_lead</span><em className="good">completed</em></li>
            <li><span>classify_lead</span><em className="good">completed</em></li>
            <li><span>notify_sales</span><em className="good">completed</em></li>
          </ul>
        </div>
      </div>
    </main>
  );
}

const statCards = [
  { label: 'Total workflows', value: '128', change: '+12%' },
  { label: 'Active workflows', value: '96', change: '+8%' },
  { label: 'Executions today', value: '2,432', change: '+15%' },
  { label: 'Pending approvals', value: '24', change: '-4%' },
];

const recentExecutions = [
  { id: 'EX-8842', workflow: 'Lead qualification', status: 'Completed', at: '2 min ago' },
  { id: 'EX-8841', workflow: 'Support triage', status: 'Waiting approval', at: '11 min ago' },
  { id: 'EX-8840', workflow: 'Invoice validation', status: 'Failed', at: '26 min ago' },
  { id: 'EX-8839', workflow: 'Account sync', status: 'Completed', at: '49 min ago' },
];

const healthItems = [
  { label: 'Workflow engine', status: 'Healthy', tone: 'good' },
  { label: 'AI gateway', status: 'Healthy', tone: 'good' },
  { label: 'PostgreSQL', status: 'Degraded', tone: 'warn' },
  { label: 'Webhook relay', status: 'Healthy', tone: 'good' },
];

export default function HomePage() {
  return (
    <main className="page-shell">
      <section className="hero">
        <div className="hero-copy">
          <span className="eyebrow">AI automation control centre</span>
          <h1>Turn operational work into governed, measurable automation.</h1>
          <p>
            AtlasOps connects workflows, AI decisions, approvals, and system events into one operational command layer.
            Businesses can automate the repetitive parts of work without losing control over high-impact decisions.
          </p>
          <div className="cta-row">
            <a href="#demo" className="button primary">View demo</a>
            <a href="#platform" className="button secondary">Explore platform</a>
          </div>
          <ul className="hero-metrics">
            <li><strong>61%</strong><span>Ops time saved</span></li>
            <li><strong>99.94%</strong><span>Workflow uptime</span></li>
            <li><strong>2.3x</strong><span>Faster triage</span></li>
          </ul>
        </div>

        <div className="hero-panel">
          <div className="panel-header">
            <span className="status-pill live">Live</span>
            <span>Operations overview</span>
          </div>
          <div className="mini-grid">
            <div className="mini-box">
              <small>Lead score</small>
              <strong>92/100</strong>
            </div>
            <div className="mini-box">
              <small>Approval queue</small>
              <strong>24</strong>
            </div>
            <div className="mini-box accent">
              <small>Automation saved</small>
              <strong>17.2h</strong>
            </div>
            <div className="mini-box">
              <small>AI confidence</small>
              <strong>96%</strong>
            </div>
          </div>
        </div>
      </section>

      <section className="stats" id="platform">
        {statCards.map((card) => (
          <div className="stat-card" key={card.label}>
            <span>{card.label}</span>
            <strong>{card.value}</strong>
            <small>{card.change} vs last week</small>
          </div>
        ))}
      </section>

      <section className="content-grid">
        <div className="card">
          <div className="card-head">
            <h2>Recent executions</h2>
            <a href="/executions">View all</a>
          </div>
          <ul className="execution-list">
            {recentExecutions.map((item) => (
              <li key={item.id}>
                <div>
                  <strong>{item.workflow}</strong>
                  <small>{item.id}</small>
                </div>
                <span className={`status ${item.status.toLowerCase().replace(/\s+/g, '-')}`}>{item.status}</span>
                <time>{item.at}</time>
              </li>
            ))}
          </ul>
        </div>

        <div className="card">
          <div className="card-head">
            <h2>System health</h2>
            <a href="/settings">Review</a>
          </div>
          <ul className="health-list">
            {healthItems.map((item) => (
              <li key={item.label}>
                <span>{item.label}</span>
                <em className={item.tone}>{item.status}</em>
              </li>
            ))}
          </ul>
        </div>
      </section>

      <section className="showcase" id="demo">
        <div className="section-heading">
          <span className="eyebrow">Workflow example</span>
          <h2>AI + automation without losing business control</h2>
        </div>
        <div className="demo-flow">
          <div>Webhook lead arrives</div>
          <div className="arrow">→</div>
          <div>Validate + score</div>
          <div className="arrow">→</div>
          <div>AI recommendation</div>
          <div className="arrow">→</div>
          <div>Human approval</div>
          <div className="arrow">→</div>
          <div>Create CRM record</div>
        </div>
      </section>

      <section className="feature-grid">
        <article className="feature-card">
          <h3>Deterministic workflows</h3>
          <p>Use clear business logic and rule-based automation for repeatable operational tasks.</p>
        </article>
        <article className="feature-card">
          <h3>AI guidance</h3>
          <p>Use AI for classification, extraction, summarisation, and recommendations where ambiguity is high.</p>
        </article>
        <article className="feature-card">
          <h3>Human approval</h3>
          <p>High-impact recommendations pause for review to keep risk under control.</p>
        </article>
        <article className="feature-card">
          <h3>Observability</h3>
          <p>Trace each request, workflow, execution, step, AI decision, and approval end-to-end.</p>
        </article>
      </section>
    </main>
  );
}

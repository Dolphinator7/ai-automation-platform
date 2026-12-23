import Link from 'next/link';

const features = [
  { title: 'Build workflows', text: 'Chain AI steps and web requests, then test and publish each version.', href: '/workflows' },
  { title: 'Follow every run', text: 'See what each step received, what it returned and where it failed.', href: '/executions' },
  { title: 'Keep people in charge', text: 'Pause risky steps until someone else approves them.', href: '/approvals' },
  { title: 'Measure the AI', text: 'Score AI steps against known answers before you trust them.', href: '/evaluations' },
];

export default function HomePage() {
  return (
    <main className="page-shell">
      <section className="hero">
        <div className="hero-copy">
          <h1>Automate the routine. Approve what matters.</h1>
          <p>
            AtlasOps runs workflows that mix AI with fixed rules, and stops for a person before anything risky happens.
          </p>
          <div className="cta-row">
            <Link href="/workflows" className="button primary">Open workflows</Link>
            <Link href="/approvals" className="button secondary">Review approvals</Link>
          </div>
        </div>
      </section>
      <section className="stats">
        {features.map((feature) => (
          <Link key={feature.href} href={feature.href} className="stat-card">
            <strong style={{ fontSize: '1.15rem' }}>{feature.title}</strong>
            <span>{feature.text}</span>
          </Link>
        ))}
      </section>
    </main>
  );
}

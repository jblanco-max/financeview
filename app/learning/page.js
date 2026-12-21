import { ForwardTest, Research, TrainingStatus } from '@/components/Learning';
import { analyzeForward, analyzeResearch, analyzeStatus } from '@/lib/learning';
import research from '@/data/learning/research.json';
import status from '@/data/learning/status.json';
import forward from '@/data/forward/summary.json';

export const metadata = { title: 'Learning · Market Insights' };

export default function LearningPage() {
  const r = analyzeResearch(research);
  const f = analyzeForward(forward);
  const st = analyzeStatus(status);
  return (
    <>
      <header className="topbar">
        <div className="wrap topbar-inner">
          <a className="brand" href="/">
            <svg className="logo" viewBox="0 0 24 24" aria-hidden="true">
              <circle cx="12" cy="12" r="9" />
              <path d="M12 3a9 9 0 0 1 9 9" />
            </svg>
            <span>Market Insights</span>
          </a>
          <nav className="nav" aria-label="Sections">
            <a href="/">Home</a>
            <a href="#status">Status</a>
            <a href="#forward">Forward test</a>
            <a href="#research">Research</a>
          </nav>
        </div>
      </header>
      <main className="wrap">
        <section className="section learning-hero">
          <h1>Learning</h1>
          <p className="muted section-sub">
            Can the bots learn to skip trades that won&apos;t cover their costs? Everything here is paper trading and
            simulation. No real money, and no model changes the bots without a person approving it.
          </p>
        </section>
        <section id="status" className="section">
          <h2>Training status</h2>
          <p className="muted section-sub">What the learning pipeline is doing, and what it has been trained on.</p>
          <TrainingStatus st={st} r={r} />
        </section>
        <section id="forward" className="section">
          <h2>Forward test</h2>
          <p className="muted section-sub">Four strategies side by side on live prices, from the same start.</p>
          <ForwardTest f={f} />
        </section>
        <section id="research" className="section">
          <h2>Research</h2>
          <p className="muted section-sub">Five years of history, tested model by model.</p>
          <Research r={r} versions={st.ready ? st.versions : null} />
        </section>
      </main>
      <footer className="footer">
        <div className="wrap">
          <p><strong>Not financial advice.</strong> Simulated results. Past results do not predict future ones.</p>
        </div>
      </footer>
    </>
  );
}

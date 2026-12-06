import { Logo } from "./Logo";
import { LINKS } from "../config";

const doc = (path: string) => `${LINKS.repo}/blob/main/${path}`;

export function Header() {
  return (
    <header className="site-header">
      <div className="header-inner">
        <a className="brand" href="/" aria-label="KVRaft Playground home">
          <Logo />
          <span className="brand-name">KVRaft</span>
          <span className="brand-tag">Playground</span>
        </a>
        <nav className="main-nav" aria-label="Main">
          <a href="#playground">Playground</a>
          <a href="#how-it-works">How it works</a>
          <a href={doc("docs/ARCHITECTURE.md")}>Architecture</a>
          {LINKS.liveCluster && <a href={LINKS.liveCluster}>Live cluster</a>}
        </nav>
        <a className="btn btn-outline header-cta" href={LINKS.repo}>
          <CodeIcon /> Source code
        </a>
      </div>
    </header>
  );
}

export function Footer() {
  return (
    <footer className="site-footer">
      <div className="footer-inner">
        <div className="footer-brand">
          <div className="brand">
            <Logo size={24} />
            <span className="brand-name">KVRaft</span>
          </div>
          <p>
            A fault-tolerant, linearizable key-value store built on the Raft consensus algorithm, with clients in
            Python, Go and Java.
          </p>
        </div>
        <div className="footer-col">
          <h2>Project</h2>
          <ul>
            <li><a href={LINKS.repo}>Source code</a></li>
            <li><a href={doc("docs/ARCHITECTURE.md")}>Architecture</a></li>
            <li><a href={doc("docs/TESTING.md")}>Testing strategy</a></li>
            <li><a href={doc("SECURITY.md")}>Security model</a></li>
          </ul>
        </div>
        <div className="footer-col">
          <h2>This playground</h2>
          <ul>
            <li><a href="#playground">Open the playground</a></li>
            <li><a href="#how-it-works">How Raft works</a></li>
            {LINKS.liveCluster && <li><a href={LINKS.liveCluster}>Live 3-server cluster</a></li>}
            {LINKS.portfolio && <li><a href={LINKS.portfolio}>About the author</a></li>}
          </ul>
        </div>
        <div className="footer-col">
          <h2>Built with</h2>
          <ul className="plain">
            <li>Python and asyncio</li>
            <li>Pyodide (WebAssembly)</li>
            <li>React and TypeScript</li>
            <li>gRPC and Protocol Buffers</li>
          </ul>
        </div>
      </div>
      <div className="footer-bottom">
        <p>© {new Date().getFullYear()} KVRaft. MIT licensed.</p>
        <p>Runs entirely in your browser. No accounts, cookies or trackers.</p>
      </div>
    </footer>
  );
}

function CodeIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="m8 6-6 6 6 6M16 6l6 6-6 6" />
    </svg>
  );
}

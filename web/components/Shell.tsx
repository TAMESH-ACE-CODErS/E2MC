"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

interface ShellProps {
  children: React.ReactNode;
}

export function Shell({ children }: ShellProps) {
  const pathname = usePathname();
  const projectsActive = pathname === "/" || pathname.startsWith("/projects");

  return (
    <>
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <header className="topbar">
        <div className="brand">
          <Link href="/" className="brand-link">
            <span className="brand-mark" aria-hidden="true" />
            <span className="brand-name">E2MC</span>
          </Link>
          <span className="brand-section">Creative Studio</span>
        </div>
        <nav className="topbar-nav" aria-label="Primary">
          <Link href="/" aria-current={projectsActive ? "page" : undefined}>
            Projects
          </Link>
        </nav>
        <div className="topbar-spacer" />
        <span className="topbar-meta">Erster Mond</span>
      </header>
      <main className="container" id="main">
        {children}
      </main>
    </>
  );
}

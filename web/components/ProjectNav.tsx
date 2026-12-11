"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

export function ProjectNav({ projectId }: { projectId: string }) {
  const pathname = usePathname();
  const items = [
    { href: `/projects/${projectId}`, label: "Overview", exact: true },
    { href: `/projects/${projectId}/create`, label: "Creator Studio" },
    { href: `/projects/${projectId}/script`, label: "Script" },
    { href: `/projects/${projectId}/storyboard`, label: "Storyboard" },
    { href: `/projects/${projectId}/assets`, label: "Assets" },
    { href: `/projects/${projectId}/production`, label: "Production" },
    { href: `/projects/${projectId}/automations`, label: "Automation" },
  ];

  return (
    <nav className="section-nav" aria-label="Project sections">
      {items.map((item) => {
        const active = item.exact
          ? pathname === item.href
          : pathname.startsWith(item.href);
        return (
          <Link key={item.href} href={item.href} aria-current={active ? "page" : undefined}>
            {item.label}
          </Link>
        );
      })}
    </nav>
  );
}

"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { api, me } from "@/lib/api";

const LINKS = [
  { href: "/", label: "Runs" },
  { href: "/runs/new", label: "New run" },
  { href: "/compare", label: "Compare" },
  { href: "/studies", label: "Studies" },
  { href: "/chat", label: "Chat" },
  { href: "/clusters", label: "Clusters" },
];

export default function Nav() {
  return (
    <header className="topbar">
      <Link href="/" className="brand">Simkivo</Link>
      {/* the pathname is request-time data under cacheComponents: plain links until it streams in */}
      <Suspense fallback={<NavLinks path={null} />}>
        <ActiveNavLinks />
      </Suspense>
      <ThemeToggle />
      <Suspense fallback={null}>
        <UserMenu />
      </Suspense>
    </header>
  );
}

function ActiveNavLinks() {
  return <NavLinks path={usePathname()} />;
}

function NavLinks({ path }: { path: string | null }) {
  const active = (href: string) => path !== null && (href === "/" ? path === "/" : path.startsWith(href));
  return (
    <nav>
      {LINKS.map((l) => (
        <Link key={l.href} href={l.href} aria-current={active(l.href) ? "page" : undefined}>{l.label}</Link>
      ))}
    </nav>
  );
}

function UserMenu() {
  const path = usePathname();
  const [user, setUser] = useState<string | null>(null);
  const [admin, setAdmin] = useState(false);
  useEffect(() => {
    if (path.startsWith("/login")) return;
    // asked once per page load (shared with the other views)
    me().then((r) => { setUser(r?.user ?? null); setAdmin(r?.role === "admin"); });
  }, [path]);
  if (!user || path.startsWith("/login")) return null;
  async function logout() {
    await api("/auth/logout", { method: "POST" }).catch(() => {});
    me(true);
    window.location.assign("/login");
  }
  return (
    <span className="row secondary" style={{ gap: 8, fontSize: 13 }}>
      <Link href="/tokens" title="API tokens for scripts and MCP clients">API tokens</Link>
      {admin && <Link href="/users">Users</Link>}
      {admin && <Link href="/audit">Audit</Link>}
      {user}
      <button className="ghost" style={{ padding: "2px 8px" }} onClick={logout}>Log out</button>
    </span>
  );
}

function ThemeToggle() {
  const [theme, setTheme] = useState<"system" | "light" | "dark">("system");
  useEffect(() => {
    try {
      const t = localStorage.getItem("theme");
      if (t === "light" || t === "dark") setTheme(t);
    } catch { /* storage unavailable */ }
  }, []);
  useEffect(() => {
    const el = document.documentElement;
    if (theme === "system") el.removeAttribute("data-theme"); else el.setAttribute("data-theme", theme);
    try { localStorage.setItem("theme", theme); } catch { /* ignore */ }
  }, [theme]);
  return (
    <label className="row secondary" style={{ gap: 6, fontSize: 13 }}>
      Theme
      <select value={theme} onChange={(e) => setTheme(e.target.value as typeof theme)}>
        <option value="system">System</option>
        <option value="light">Light</option>
        <option value="dark">Dark</option>
      </select>
    </label>
  );
}

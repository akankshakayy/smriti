import { Activity, AudioLines, Building2, Gauge, Home, Inbox, Mic2, LayoutGrid, ListChecks, LogOut, Menu, MessageCircleQuestion, Search, ShieldCheck, X } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";

import * as api from "../api/endpoints";
import { useAsync, useInterval } from "../lib/useAsync";

import { useAuth, useUser } from "../auth/AuthContext";
import { initials } from "../lib/format";
import { CloudBadge } from "./CloudBadge";
import { ThemeToggle } from "./ThemeToggle";
import { Logo } from "./ui";

export function Layout() {
  const user = useUser();
  const { signOut } = useAuth();
  // Sidebar numbers (14.8, 14.12): refreshed on load, after any change (several
  // changes at once are one refresh), when the window comes back, and every minute.
  const counts = useAsync(() => api.getMyCounts(), []);
  useInterval(() => void counts.reload(), 60_000, true);
  useEffect(() => {
    let timer: number | undefined;
    const refresh = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => void counts.reload(), 400);
    };
    const onVisible = () => document.visibilityState === "visible" && refresh();
    window.addEventListener("smriti:counts", refresh);
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("smriti:counts", refresh);
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [counts.reload]);
  // The organization's name and logo (plan 22.2); "Smriti" until it loads.
  const branding = useAsync(() => api.getBranding(), []);
  const [logoUrl, setLogoUrl] = useState<string>();
  useEffect(() => {
    if (!branding.data?.has_logo) return;
    let url: string | undefined;
    api.organizationLogoUrl().then(
      (u) => {
        url = u;
        setLogoUrl(u);
      },
      () => undefined,
    );
    return () => {
      if (url) URL.revokeObjectURL(url);
    };
  }, [branding.data?.has_logo]);
  const brandName = branding.data?.brand_name ?? "Smriti";
  const operator = branding.data?.is_operator ?? false;
  // Phones (14.10): the sidebar is a drawer opened from the top bar; it closes on
  // navigation and with Escape.
  const [menuOpen, setMenuOpen] = useState(false);
  const location = useLocation();
  useEffect(() => setMenuOpen(false), [location.pathname]);
  useEffect(() => {
    if (!menuOpen) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setMenuOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [menuOpen]);
  const overdue = counts.data?.overdue ?? 0;
  const toConfirm = counts.data?.to_confirm ?? 0;
  const toAccept = counts.data?.awaiting_acceptance ?? 0;
  const inbox = counts.data?.inbox ?? 0;

  return (
    <div className="shell">
      <header className="topbar">
        <Link to="/" className="brand">
          {logoUrl ? <img className="brand-logo" src={logoUrl} alt="" width={36} height={36} /> : <Logo size={36} />}
          <span className="brand-name">{brandName}</span>
        </Link>
        <button
          type="button"
          className="btn btn-icon btn-ghost"
          aria-label="Open menu"
          aria-expanded={menuOpen}
          aria-controls="main-sidebar"
          onClick={() => setMenuOpen(true)}
        >
          <Menu size={22} />
        </button>
      </header>
      {menuOpen && <div className="drawer-scrim" aria-hidden onClick={() => setMenuOpen(false)} />}
      <aside id="main-sidebar" className={`sidebar clay${menuOpen ? " open" : ""}`}>
        <button type="button" className="btn btn-icon btn-ghost drawer-close" aria-label="Close menu" onClick={() => setMenuOpen(false)}>
          <X size={22} />
        </button>
        <Link to="/" className="brand">
          {logoUrl ? (
            <img className="brand-logo" src={logoUrl} alt="" width={46} height={46} />
          ) : (
            <Logo size={46} />
          )}
          <div>
            <div className="brand-name">{brandName}</div>
            <div className="brand-tag">Organizational memory</div>
          </div>
        </Link>

        <CloudBadge />

        <nav className="nav" aria-label="Main">
          <NavLink to="/" end>
            <Home size={19} /> My Smriti
            <span className="nav-counts">{toConfirm > 0 && <Count n={toConfirm} tone="sun" label="to confirm" />}</span>
          </NavLink>
          <NavLink to="/conversations">
            <LayoutGrid size={19} /> Conversations
          </NavLink>
          <NavLink to="/search">
            <Search size={19} /> Search
          </NavLink>
          <NavLink to="/ask">
            <MessageCircleQuestion size={19} /> Ask
          </NavLink>
          <NavLink to="/actions">
            <ListChecks size={19} /> Action points
            <span className="nav-counts">
              {overdue > 0 && <Count n={overdue} tone="danger" label="overdue" />}
              {toAccept > 0 && <Count n={toAccept} tone="sun" label="deadlines to accept" />}
            </span>
          </NavLink>
          <NavLink to="/inbox">
            <Inbox size={19} /> Inbox
            <span className="nav-counts">{inbox > 0 && <Count n={inbox} tone="violet" label="in your inbox" />}</span>
          </NavLink>
          <NavLink to="/voice">
            <Mic2 size={19} /> My voice
          </NavLink>
          {user.role === "admin" && (
            <NavLink to="/admin/users">
              <ShieldCheck size={19} /> Users
            </NavLink>
          )}
          {user.role === "admin" && (
            <NavLink to="/admin/voice-enrollment">
              <AudioLines size={19} /> Voice enrollment
            </NavLink>
          )}
          {user.role === "admin" && (
            <NavLink to="/admin/organization">
              <Building2 size={19} /> Organization
            </NavLink>
          )}
          {user.role === "admin" && operator && (
            <NavLink to="/admin/status">
              <Activity size={19} /> Status
            </NavLink>
          )}
          {user.role === "admin" && (
            <NavLink to="/admin/performance">
              <Gauge size={19} /> Performance
            </NavLink>
          )}
        </nav>

        <div className="spacer" />

        <ThemeToggle />

        <div className="user-chip clay-sunken">
          <div className="avatar">{initials(user.display_name || user.username)}</div>
          <div className="user-chip-meta" style={{ minWidth: 0, flex: 1 }}>
            <div className="user-chip-name">{user.display_name || user.username}</div>
            <div className="faint" style={{ fontSize: 12, fontWeight: 750 }}>
              {user.role === "admin" ? "Administrator" : "Member"}
            </div>
          </div>
          <button className="btn btn-icon btn-sm" onClick={signOut} aria-label="Sign out" title="Sign out">
            <LogOut size={16} strokeWidth={2.4} />
          </button>
        </div>
      </aside>

      <main className="main">
        <Outlet />
      </main>

      {/* Phones (14.10): the main pages one thumb away; everything else in the menu. */}
      <nav className="bottombar" aria-label="Quick">
        <NavLink to="/" end>
          <Home size={21} />
          <span>Home</span>
          {toConfirm > 0 && <span className="bottombar-dot" aria-label={`Home: ${toConfirm} to confirm`} />}
        </NavLink>
        <NavLink to="/conversations">
          <LayoutGrid size={21} />
          <span>Meetings</span>
        </NavLink>
        <NavLink to="/ask">
          <MessageCircleQuestion size={21} />
          <span>Ask</span>
        </NavLink>
        <NavLink to="/actions">
          <ListChecks size={21} />
          <span>Actions</span>
          {overdue + toAccept > 0 && <span className="bottombar-dot" aria-label={`Actions: ${overdue + toAccept} need you`} />}
        </NavLink>
        <button type="button" onClick={() => setMenuOpen(true)} aria-label="More pages">
          <Menu size={21} />
          <span>More</span>
          {inbox > 0 && <span className="bottombar-dot" aria-label={`More: ${inbox} in your inbox`} />}
        </button>
      </nav>
    </div>
  );
}

/** A sidebar count (14.12): the number, and what it counts for screen readers. */
function Count({ n, tone, label }: { n: number; tone: "danger" | "sun" | "violet"; label: string }) {
  return (
    <span className={`pill pill-${tone} nav-count`} title={`${n} ${label}`} aria-label={`${n} ${label}`}>
      {n > 99 ? "99+" : n}
    </span>
  );
}

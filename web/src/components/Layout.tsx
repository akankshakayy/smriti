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
  // Sidebar numbers (plan 14.8): refreshed on load, after changes, and every 2 minutes.
  const counts = useAsync(() => api.getMyCounts(), []);
  useInterval(() => void counts.reload(), 120_000, true);
  useEffect(() => {
    const refresh = () => void counts.reload();
    window.addEventListener("smriti:counts", refresh);
    return () => window.removeEventListener("smriti:counts", refresh);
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
            <span className="nav-counts">
              {overdue > 0 && (
                <span className="pill pill-danger nav-count" title="Overdue action points" aria-label={`${overdue} overdue`}>
                  {overdue}
                </span>
              )}
              {toConfirm > 0 && (
                <span className="pill pill-sun nav-count" title="Things to confirm" aria-label={`${toConfirm} to confirm`}>
                  {toConfirm}
                </span>
              )}
            </span>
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
          </NavLink>
          <NavLink to="/inbox">
            <Inbox size={19} /> Inbox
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
          {overdue + toConfirm > 0 && <span className="bottombar-dot" aria-label={`${overdue + toConfirm} need you`} />}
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
        </NavLink>
        <button type="button" onClick={() => setMenuOpen(true)} aria-label="More pages">
          <Menu size={21} />
          <span>More</span>
        </button>
      </nav>
    </div>
  );
}

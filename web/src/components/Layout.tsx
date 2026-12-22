import { Home, Inbox, LayoutGrid, ListChecks, LogOut, Menu, MessageCircleQuestion, RefreshCw, Search, Settings, TriangleAlert, X } from "lucide-react";
import { lazy, Suspense, useEffect, useState } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";

import * as api from "../api/endpoints";
import { useMyPhoto } from "../lib/useMyPhoto";
import { useNewVersion } from "../lib/useNewVersion";
import { useAsync, useInterval } from "../lib/useAsync";
import { useSettled } from "../lib/useSettled";

import { useAuth, useUser } from "../auth/AuthContext";
import { formatDateTime, initials, setDisplayTimeZone } from "../lib/format";
import { useShortcuts } from "../lib/useShortcuts";
import { CloudBadge } from "./CloudBadge";
import { Toaster } from "./Toaster";
import { tourKey } from "../lib/tour";
import { ThemeToggle } from "./ThemeToggle";
import { Loading, Logo } from "./ui";

// Opened on demand: kept out of every page's first load (14.21 budget).
const AssistantPanel = lazy(() => import("./AssistantPanel").then((m) => ({ default: m.AssistantPanel })));
const GlobalSearch = lazy(() => import("./GlobalSearch").then((m) => ({ default: m.GlobalSearch })));
const VoicePanel = lazy(() => import("./VoicePanel").then((m) => ({ default: m.VoicePanel })));
const WelcomeTour = lazy(() => import("./WelcomeTour").then((m) => ({ default: m.WelcomeTour })));

export function Layout() {
  const user = useUser();
  const { signOut } = useAuth();
  const settled = useSettled();
  // Sidebar numbers (14.8, 14.12): refreshed on load, after any change (several
  // changes at once are one refresh), when the window comes back, and every minute.
  const counts = useAsync(() => api.getMyCounts(), []);
  // 10.61: is the Indic worker up? Checked with the counts (every minute, on focus).
  const asrHealth = useAsync(() => api.transcriptionHealth(), []);
  useInterval(() => {
    void counts.reload();
    void asrHealth.reload();
  }, 60_000, true);
  useEffect(() => {
    let timer: number | undefined;
    const refresh = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        void counts.reload();
        void asrHealth.reload();
      }, 400);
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
  }, [counts.reload, asrHealth.reload]);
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
  // My photo (14.13), refreshed at once when it changes in Settings (14.16).
  const photo = useMyPhoto(user);
  // A new release was deployed while this app was open (14.17): offer a reload.
  const newVersion = useNewVersion();
  // Times in my time zone (14.13).
  useEffect(() => {
    api.getMyPreferences().then((p) => setDisplayTimeZone(p.time_zone ?? p.default_time_zone), () => undefined);
  }, []);
  useShortcuts();
  // Global search (14.14): the sidebar box, "/" and Ctrl/⌘+K.
  const [searchOpen, setSearchOpen] = useState(false);
  // The palette's code loads the first time it is opened.
  const [searchUsed, setSearchUsed] = useState(false);
  useEffect(() => {
    if (searchOpen) setSearchUsed(true);
  }, [searchOpen]);
  useEffect(() => {
    const open = () => setSearchOpen(true);
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setSearchOpen(true);
      }
    };
    window.addEventListener("smriti:search", open);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("smriti:search", open);
      window.removeEventListener("keydown", onKey);
    };
  }, []);
  // First-run tour (14.14): once per person on this browser; Settings > Help reopens it.
  const [tour, setTour] = useState(() => !localStorage.getItem(tourKey(user.id)));
  useEffect(() => {
    const open = () => setTour(true);
    window.addEventListener("smriti:tour", open);
    return () => window.removeEventListener("smriti:tour", open);
  }, []);
  const closeTour = () => {
    localStorage.setItem(tourKey(user.id), "seen");
    setTour(false);
  };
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
          {logoUrl ? <img className="brand-logo" src={logoUrl} decoding="async" alt="" width={36} height={36} /> : <Logo size={36} />}
          <span className="brand-name">{brandName}</span>
        </Link>
        <span className="spacer" />
        <button type="button" className="btn btn-icon btn-ghost" aria-label="Search" onClick={() => setSearchOpen(true)}>
          <Search size={21} />
        </button>
        <Link to="/settings" className="avatar avatar-sm" aria-label="Your profile and settings">
          {photo ? <img src={photo} decoding="async" alt="" width={32} height={32} /> : initials(user.display_name || user.username)}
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
            <img className="brand-logo" src={logoUrl} decoding="async" alt="" width={46} height={46} />
          ) : (
            <Logo size={46} />
          )}
          <div>
            <div className="brand-name">{brandName}</div>
            <div className="brand-tag">Organizational memory</div>
          </div>
        </Link>

        <CloudBadge />

        <button type="button" className="search-trigger" onClick={() => setSearchOpen(true)} aria-label="Search meetings, action points and people">
          <Search size={17} aria-hidden /> Search… <kbd>/</kbd>
        </button>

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
          <NavLink to="/settings">
            <Settings size={19} /> Settings
          </NavLink>
        </nav>

        <div className="spacer" />

        <ThemeToggle />

        <div className="user-chip clay-sunken">
          <Link to="/settings" className="avatar" aria-label="Your profile and settings">
            {photo ? <img src={photo} decoding="async" alt="" width={40} height={40} /> : initials(user.display_name || user.username)}
          </Link>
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
        {newVersion && (
          <div className="alert alert-info new-version" role="status">
            <span>A new version is available</span>
            <button type="button" className="btn btn-primary" onClick={() => window.location.reload()}>
              <RefreshCw size={15} /> Reload
            </button>
          </div>
        )}
        {asrHealth.data?.indic_worker === "down" && (
          <div className="outage-banner" role="alert">
            <TriangleAlert size={18} aria-hidden />
            <p>
              Indic-Transcribe is down
              {asrHealth.data.down_since ? ` since ${formatDateTime(asrHealth.data.down_since)}` : ""}. New meetings wait
              for it and are transcribed when it is back; on a meeting&apos;s page you can choose another model now.
            </p>
          </div>
        )}
        <div className="page-enter" key={location.pathname}>
          <Suspense fallback={<Loading label="Loading" />}>
            <Outlet />
          </Suspense>
        </div>
      </main>

      <Suspense fallback={null}>
        {searchUsed && <GlobalSearch open={searchOpen} onClose={() => setSearchOpen(false)} />}
        {settled && <AssistantPanel />}
        {settled && <VoicePanel />}
        {tour && <WelcomeTour onClose={closeTour} />}
      </Suspense>
      <Toaster />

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

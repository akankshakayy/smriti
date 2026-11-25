import { Activity, Gauge, Inbox, LayoutGrid, ListChecks, LogOut, MessageCircleQuestion, Search, ShieldCheck } from "lucide-react";
import { Link, NavLink, Outlet } from "react-router-dom";

import { useAuth, useUser } from "../auth/AuthContext";
import { initials } from "../lib/format";
import { CloudBadge } from "./CloudBadge";
import { ThemeToggle } from "./ThemeToggle";
import { Logo } from "./ui";

export function Layout() {
  const user = useUser();
  const { signOut } = useAuth();

  return (
    <div className="shell">
      <aside className="sidebar clay">
        <Link to="/" className="brand">
          <Logo size={46} />
          <div>
            <div className="brand-name">Smriti</div>
            <div className="brand-tag">Organizational memory</div>
          </div>
        </Link>

        <CloudBadge />

        <nav className="nav" aria-label="Main">
          <NavLink to="/" end>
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
          {user.role === "admin" && (
            <NavLink to="/admin/users">
              <ShieldCheck size={19} /> Users
            </NavLink>
          )}
          {user.role === "admin" && (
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
    </div>
  );
}

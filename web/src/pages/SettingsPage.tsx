import { Bell, CircleHelp, KeyRound, Mic2, ShieldCheck, ShieldHalf, UserRound } from "lucide-react";
import type { ReactNode } from "react";
import { NavLink, Navigate, useParams } from "react-router-dom";

import { toast } from "../lib/toast";
import * as api from "../api/endpoints";
import { useUser } from "../auth/AuthContext";
import { ErrorAlert, Loading } from "../components/ui";
import { setDisplayTimeZone } from "../lib/format";
import { useAsync } from "../lib/useAsync";
import { AdminSection } from "./settings/AdminSection";
import { HelpSection } from "./settings/HelpSection";
import { NotificationsSection } from "./settings/NotificationsSection";
import { PrivacySection } from "./settings/PrivacySection";
import { ProfileSection } from "./settings/ProfileSection";
import { SessionsSection } from "./settings/SessionsSection";
import { VoiceSection } from "./settings/VoiceSection";
import { usePageTitle } from "../lib/title";

type Section = "profile" | "notifications" | "voice" | "privacy" | "sessions" | "admin" | "help";

/** Settings (plan 14.13): one place for everything personal, and admin settings for admins. */
export function SettingsPage({ onStartTour }: { onStartTour?: () => void }) {
  const user = useUser();
  const { section = "profile" } = useParams<{ section: Section }>();
  const prefs = useAsync(() => api.getMyPreferences(), []);
  const branding = useAsync(() => api.getBranding(), []);
  const sections: { key: Section; label: string; icon: ReactNode }[] = [
    { key: "profile", label: "Profile", icon: <UserRound size={17} /> },
    { key: "notifications", label: "Notifications", icon: <Bell size={17} /> },
    { key: "voice", label: "Voice", icon: <Mic2 size={17} /> },
    { key: "privacy", label: "Privacy and data", icon: <ShieldHalf size={17} /> },
    { key: "sessions", label: "Sessions", icon: <KeyRound size={17} /> },
    ...(user.role === "admin" ? [{ key: "admin" as const, label: "Admin", icon: <ShieldCheck size={17} /> }] : []),
    { key: "help", label: "Help", icon: <CircleHelp size={17} /> },
  ];
  usePageTitle("Settings", sections.find((s) => s.key === section)?.label);
  if (!sections.some((s) => s.key === section)) return <Navigate to="/settings" replace />;

  async function save(change: Parameters<typeof api.saveMyPreferences>[0]) {
    const out = await api.saveMyPreferences(change);
    if ("time_zone" in change) setDisplayTimeZone(out.time_zone ?? out.default_time_zone);
    await prefs.reload();
    toast("Saved.");
  }

  const needsPrefs = section === "profile" || section === "notifications";
  return (
    <>
      <div className="page-head">
        <div>
          <h1 className="page-title">Settings</h1>
          <p className="page-sub">Your profile, notifications, voice, data and devices{user.role === "admin" ? ", and your organization" : ""}.</p>
        </div>
      </div>
      <nav className="settings-nav" aria-label="Settings sections">
        {sections.map((s) => (
          <NavLink key={s.key} to={s.key === "profile" ? "/settings" : `/settings/${s.key}`} end
                   className={({ isActive }) => `chip${isActive || (s.key === "profile" && section === "profile") ? " active" : ""}`}>
            {s.icon} {s.label}
          </NavLink>
        ))}
      </nav>
      {needsPrefs && <ErrorAlert error={prefs.error} />}
      {needsPrefs && !prefs.data && !prefs.error && <Loading label="Loading your settings" />}
      {section === "profile" && prefs.data && <ProfileSection prefs={prefs.data} onSave={save} />}
      {section === "notifications" && prefs.data && <NotificationsSection prefs={prefs.data} onSave={save} />}
      {section === "voice" && <VoiceSection />}
      {section === "privacy" && <PrivacySection />}
      {section === "sessions" && <SessionsSection />}
      {section === "admin" && user.role === "admin" && <AdminSection operator={branding.data?.is_operator ?? false} />}
      {section === "help" && <HelpSection onStartTour={onStartTour ?? (() => window.dispatchEvent(new Event("smriti:tour")))} />}
    </>
  );
}

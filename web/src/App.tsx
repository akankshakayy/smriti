import { lazy, Suspense, type ReactNode } from "react";
import { BrowserRouter, Link, Navigate, Route, Routes } from "react-router-dom";

import devanagariFont from "@fontsource-variable/baloo-2/files/baloo-2-devanagari-wght-normal.woff2?url";
import { AuthProvider, useAuth } from "./auth/AuthContext";
import { Layout } from "./components/Layout";
import { Backdrop, Empty, Loading } from "./components/ui";
import { HomePage } from "./pages/HomePage";
import { LoginPage } from "./pages/LoginPage";
import { usePageTitle } from "./lib/title";
import { LostArt } from "./components/Art";

// Each page's code loads when it is first opened (14.19: first load under 2.5 s on a
// phone over 4G). The sign-in page and My Smriti, the first page after it, stay in the
// main file.
const pages = {
  AdminOrganizationPage: () => import("./pages/AdminOrganizationPage").then((m) => ({ default: m.AdminOrganizationPage })),
  AdminPerformancePage: () => import("./pages/AdminPerformancePage").then((m) => ({ default: m.AdminPerformancePage })),
  AdminStatusPage: () => import("./pages/AdminStatusPage").then((m) => ({ default: m.AdminStatusPage })),
  AdminUsersPage: () => import("./pages/AdminUsersPage").then((m) => ({ default: m.AdminUsersPage })),
  AdminVoiceEnrollmentPage: () => import("./pages/AdminVoiceEnrollmentPage").then((m) => ({ default: m.AdminVoiceEnrollmentPage })),
  ActionBoardPage: () => import("./pages/ActionBoardPage").then((m) => ({ default: m.ActionBoardPage })),
  InboxPage: () => import("./pages/InboxPage").then((m) => ({ default: m.InboxPage })),
  AskPage: () => import("./pages/AskPage").then((m) => ({ default: m.AskPage })),
  ConversationPage: () => import("./pages/ConversationPage").then((m) => ({ default: m.ConversationPage })),
  ConversationsPage: () => import("./pages/ConversationsPage").then((m) => ({ default: m.ConversationsPage })),
  GoogleSignInPage: () => import("./pages/GoogleSignInPage").then((m) => ({ default: m.GoogleSignInPage })),
  SearchPage: () => import("./pages/SearchPage").then((m) => ({ default: m.SearchPage })),
  SetPasswordPage: () => import("./pages/SetPasswordPage").then((m) => ({ default: m.SetPasswordPage })),
  SettingsPage: () => import("./pages/SettingsPage").then((m) => ({ default: m.SettingsPage })),
  VoicePage: () => import("./pages/VoicePage").then((m) => ({ default: m.VoicePage })),
  LabellingPage: () => import("./pages/LabellingPage").then((m) => ({ default: m.LabellingPage })),
};

/** The page the browser opened, fetched at once next to the sign-in check instead of after it. */
const FIRST_PAGE: [RegExp, keyof typeof pages][] = [
  [/^\/conversations\/[^/]+\/label/, "LabellingPage"],
  [/^\/conversations\/[^/]+/, "ConversationPage"],
  [/^\/conversations\/?$/, "ConversationsPage"],
  [/^\/(ask)/, "AskPage"],
  [/^\/search/, "SearchPage"],
  [/^\/actions/, "ActionBoardPage"],
  [/^\/inbox/, "InboxPage"],
  [/^\/voice/, "VoicePage"],
  [/^\/settings/, "SettingsPage"],
];
const route = window.location.pathname.slice(import.meta.env.BASE_URL.replace(/\/$/, "").length);
const first = FIRST_PAGE.find(([pattern]) => pattern.test(route));
const opened = first ? { [first[1]]: pages[first[1]]() } : {};
// Transcripts are often in Devanagari: its font is fetched with the page, not after the
// lines appear (otherwise the transcript is drawn twice, the second time late).
if (first?.[1] === "ConversationPage") {
  const font = document.createElement("link");
  Object.assign(font, { rel: "preload", as: "font", type: "font/woff2", href: devanagariFont, crossOrigin: "anonymous" });
  document.head.appendChild(font);
}
const load = (name: keyof typeof pages) => () => (opened[name] as ReturnType<(typeof pages)[typeof name]>) ?? pages[name]();

const AdminOrganizationPage = lazy(load("AdminOrganizationPage"));
const AdminPerformancePage = lazy(load("AdminPerformancePage"));
const AdminStatusPage = lazy(load("AdminStatusPage"));
const AdminUsersPage = lazy(load("AdminUsersPage"));
const AdminVoiceEnrollmentPage = lazy(load("AdminVoiceEnrollmentPage"));
const ActionBoardPage = lazy(load("ActionBoardPage"));
const InboxPage = lazy(load("InboxPage"));
const AskPage = lazy(load("AskPage"));
const ConversationPage = lazy(load("ConversationPage"));
const LabellingPage = lazy(load("LabellingPage"));
const ConversationsPage = lazy(load("ConversationsPage"));
const GoogleSignInPage = lazy(load("GoogleSignInPage"));
const SearchPage = lazy(load("SearchPage"));
const SetPasswordPage = lazy(load("SetPasswordPage"));
const SettingsPage = lazy(load("SettingsPage"));
const VoicePage = lazy(load("VoicePage"));

function Gate({ children }: { children: ReactNode }) {
  const { state } = useAuth();
  if (state.status === "loading") {
    return (
      <div style={{ display: "grid", placeItems: "center", height: "100%" }}>
        <Loading label="Waking up" />
      </div>
    );
  }
  if (state.status === "signed_out") return <LoginPage />;
  return <>{children}</>;
}

function AdminOnly({ children }: { children: ReactNode }) {
  const { state } = useAuth();
  if (state.status !== "signed_in" || state.user.role !== "admin") return <Navigate to="/" replace />;
  return <>{children}</>;
}

function NotFound() {
  usePageTitle("Page not found");
  return (
    <div className="clay">
      <Empty art={<LostArt />} title="Page not found">
        <p className="muted">This page doesn't exist, or the link is out of date.</p>
        <div className="row" style={{ justifyContent: "center", flexWrap: "wrap" }}>
          <Link className="btn btn-primary" to="/">Go to My Smriti</Link>
          <Link className="btn" to="/conversations">Meetings</Link>
        </div>
      </Empty>
    </div>
  );
}

function SignedInApp() {
  return (
    <Gate>
      <Routes>
        <Route element={<Layout />}>
          <Route index element={<HomePage />} />
          <Route path="conversations" element={<ConversationsPage />} />
          <Route path="conversations/:id" element={<ConversationPage />} />
          <Route path="conversations/:id/label" element={<LabellingPage />} />
          <Route path="search" element={<SearchPage />} />
          <Route path="ask" element={<AskPage />} />
          <Route path="actions" element={<ActionBoardPage />} />
          <Route path="inbox" element={<InboxPage />} />
          <Route path="voice" element={<VoicePage />} />
          <Route path="settings" element={<SettingsPage />} />
          <Route path="settings/:section" element={<SettingsPage />} />
          <Route
            path="admin/status"
            element={
              <AdminOnly>
                <AdminStatusPage />
              </AdminOnly>
            }
          />
          <Route
            path="admin/performance"
            element={
              <AdminOnly>
                <AdminPerformancePage />
              </AdminOnly>
            }
          />
          <Route
            path="admin/organization"
            element={
              <AdminOnly>
                <AdminOrganizationPage />
              </AdminOnly>
            }
          />
          <Route
            path="admin/voice-enrollment"
            element={
              <AdminOnly>
                <AdminVoiceEnrollmentPage />
              </AdminOnly>
            }
          />
          <Route
            path="admin/users"
            element={
              <AdminOnly>
                <AdminUsersPage />
              </AdminOnly>
            }
          />
          <Route path="*" element={<NotFound />} />
        </Route>
      </Routes>
    </Gate>
  );
}

export function App() {
  return (
    <AuthProvider>
      <Backdrop />
      <BrowserRouter basename={import.meta.env.BASE_URL.replace(/\/$/, "") || undefined}>
        <Suspense fallback={<Loading label="Loading" />}>
        <Routes>
          {/* A one-time set-password link works signed out (17.8). */}
          <Route path="set-password" element={<SetPasswordPage />} />
          <Route path="signin/google" element={<GoogleSignInPage />} />
          <Route path="*" element={<SignedInApp />} />
        </Routes>
        </Suspense>
      </BrowserRouter>
    </AuthProvider>
  );
}

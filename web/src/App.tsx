import { Compass } from "lucide-react";
import type { ReactNode } from "react";
import { BrowserRouter, Link, Navigate, Route, Routes } from "react-router-dom";

import { AuthProvider, useAuth } from "./auth/AuthContext";
import { Layout } from "./components/Layout";
import { Backdrop, Empty, Loading } from "./components/ui";
import { AdminOrganizationPage } from "./pages/AdminOrganizationPage";
import { AdminPerformancePage } from "./pages/AdminPerformancePage";
import { AdminStatusPage } from "./pages/AdminStatusPage";
import { AdminUsersPage } from "./pages/AdminUsersPage";
import { AdminVoiceEnrollmentPage } from "./pages/AdminVoiceEnrollmentPage";
import { ActionBoardPage } from "./pages/ActionBoardPage";
import { InboxPage } from "./pages/InboxPage";
import { AskPage } from "./pages/AskPage";
import { ConversationPage } from "./pages/ConversationPage";
import { ConversationsPage } from "./pages/ConversationsPage";
import { GoogleSignInPage } from "./pages/GoogleSignInPage";
import { HomePage } from "./pages/HomePage";
import { LoginPage } from "./pages/LoginPage";
import { SearchPage } from "./pages/SearchPage";
import { SetPasswordPage } from "./pages/SetPasswordPage";
import { SettingsPage } from "./pages/SettingsPage";
import { VoicePage } from "./pages/VoicePage";
import { usePageTitle } from "./lib/title";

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
      <Empty icon={<Compass size={30} />} tone="orb-sun" title="Page not found">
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
        <Routes>
          {/* A one-time set-password link works signed out (17.8). */}
          <Route path="set-password" element={<SetPasswordPage />} />
          <Route path="signin/google" element={<GoogleSignInPage />} />
          <Route path="*" element={<SignedInApp />} />
        </Routes>
      </BrowserRouter>
    </AuthProvider>
  );
}

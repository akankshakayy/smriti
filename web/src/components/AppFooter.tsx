import { Mail } from "lucide-react";

/** Version, © year and the support contact (14.18): under the sign-in form and in
 *  Settings > Help > About. The year is computed, never typed. */
export function AppFooter({
  version,
  release,
  supportEmail,
  year = new Date().getFullYear(),
}: {
  version?: string | null;
  release?: string | null;
  supportEmail?: string | null;
  year?: number;
}) {
  const running = [version && `Smriti ${version}`, release && `release ${release}`].filter(Boolean).join(" · ");
  return (
    <footer className="app-footer">
      {running && <span>{running}</span>}
      <span>© {year} Eko</span>
      {supportEmail ? (
        <a href={`mailto:${supportEmail}`}>
          <Mail size={14} aria-hidden="true" /> {supportEmail}
        </a>
      ) : (
        <span>For help, ask your Smriti admin.</span>
      )}
    </footer>
  );
}

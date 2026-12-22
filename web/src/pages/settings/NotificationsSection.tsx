import type * as api from "../../api/endpoints";
import type { MyPreferences } from "../../api/types";
import { useUser } from "../../auth/AuthContext";
import { EmailRecipientsSection } from "../../components/MeetingEmails";

export function NotificationsSection({ prefs, onSave }: {
  prefs: MyPreferences;
  onSave: (change: Parameters<typeof api.saveMyPreferences>[0]) => Promise<void>;
}) {
  const user = useUser();
  const muted = new Set(prefs.muted_notifications ?? []);
  const kinds = (prefs.notification_kinds ?? []).filter((k) => k.audience === "everyone" || user.role === "admin");

  function toggle(kind: string, on: boolean) {
    const next = new Set(muted);
    if (on) next.delete(kind);
    else next.add(kind);
    void onSave({ muted_notifications: [...next].sort() });
  }

  return (
    <div className="settings-stack">
      <section className="card" aria-labelledby="notify-what">
        <h2 className="card-title" id="notify-what">What to tell me about</h2>
        <ul className="settings-switches">
          {kinds.map((k) => (
            <li key={k.kind}>
              <label className="switch-row">
                <input type="checkbox" checked={!muted.has(k.kind)} onChange={(e) => toggle(k.kind, e.target.checked)} />
                <span>{k.label}</span>
                {k.audience === "admins" && <span className="pill">Admins</span>}
              </label>
            </li>
          ))}
        </ul>
        <p className="faint settings-hint">
          Always on: when an admin opens your meeting under break-glass, and requests to delete your meetings.
        </p>
      </section>

      <section className="card" aria-labelledby="notify-how">
        <h2 className="card-title" id="notify-how">How and when</h2>
        <div className="settings-grid">
          <label className="field">
            <span className="field-label">Channel</span>
            <select className="select" value={prefs.notification_channel}
                    onChange={(e) => void onSave({ notification_channel: e.target.value as MyPreferences["notification_channel"] })}>
              <option value="in_app">In the app</option>
              <option value="email">Email (coming soon)</option>
              <option value="teams">Teams (coming soon)</option>
            </select>
            {!prefs.delivery_available.includes(prefs.notification_channel) && (
              <span className="faint settings-hint">Saved. Until delivery there is built, notifications stay in the app.</span>
            )}
          </label>
          <label className="field">
            <span className="field-label">Daily digest</span>
            <input className="input" type="time" value={prefs.digest_time?.slice(0, 5) ?? ""}
                   onChange={(e) => void onSave({ digest_time: e.target.value ? `${e.target.value}:00` : null })} />
            <span className="faint settings-hint">
              {prefs.digest_available ? "One summary a day at this time." : "Saved for later: the digest is coming soon. Empty = no digest."}
            </span>
          </label>
        </div>
      </section>

      <EmailRecipientsSection />
    </div>
  );
}

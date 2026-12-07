import { Camera, Loader2, Trash2 } from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";

import * as api from "../../api/endpoints";
import type { MyPreferences } from "../../api/types";
import { useAuth, useUser } from "../../auth/AuthContext";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { ThemeToggle } from "../../components/ThemeToggle";
import { PhotoCropper } from "../../components/PhotoCropper";
import { ErrorAlert } from "../../components/ui";
import { initials, setDisplayTimeZone } from "../../lib/format";
import { PHOTO_ACCEPT, type Picture, exportPhoto, readPhoto } from "../../lib/photo";
import { useMyPhoto } from "../../lib/useMyPhoto";

/** Common zones first; the browser's own list (when it has one) after them. */
function timeZones(): string[] {
  const common = ["Asia/Kolkata", "Asia/Dubai", "Asia/Singapore", "Europe/London", "Europe/Berlin", "America/New_York", "America/Los_Angeles", "UTC"];
  const all = (Intl as unknown as { supportedValuesOf?: (k: string) => string[] }).supportedValuesOf?.("timeZone") ?? [];
  return [...common, ...all.filter((z) => !common.includes(z))];
}

export function ProfileSection({ prefs, onSave }: {
  prefs: MyPreferences;
  onSave: (change: Parameters<typeof api.saveMyPreferences>[0]) => Promise<void>;
}) {
  const user = useUser();
  const { updateUser } = useAuth();
  const [name, setName] = useState(user.display_name);
  const [error, setError] = useState<string>();
  const [saved, setSaved] = useState<string>();
  const photo = useMyPhoto(user);
  const [confirmRemove, setConfirmRemove] = useState(false);
  // 14.16: the picked photo, read in the browser, waiting for its crop.
  const [picked, setPicked] = useState<Picture>();
  const [reading, setReading] = useState(false);
  useEffect(() => () => picked?.close(), [picked]);

  async function pick(file: File) {
    setError(undefined);
    setSaved(undefined);
    setReading(true);
    try {
      setPicked(await readPhoto(file));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setReading(false);
    }
  }

  async function run(work: () => Promise<void>, done: string) {
    setError(undefined);
    setSaved(undefined);
    try {
      await work();
      setSaved(done);
    } catch (err) {
      setError((err as Error).message);
    }
  }

  async function saveName(event: FormEvent) {
    event.preventDefault();
    await run(async () => {
      const out = await api.saveProfile(name);
      updateUser({ ...user, display_name: out.display_name });
      setName(out.display_name);
    }, "Name saved.");
  }

  return (
    <div className="settings-stack">
      <section className="card" aria-labelledby="profile-title">
        <h2 className="card-title" id="profile-title">Profile</h2>
        <ErrorAlert error={error} />
        <div className="profile-row">
          <div className="profile-photo">
            {photo ? <img src={photo} alt="Your photo" width={72} height={72} /> : <span aria-hidden>{initials(user.display_name || user.username)}</span>}
          </div>
          <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
            <label className={`btn${reading ? " is-busy" : ""}`} aria-busy={reading}>
              {reading ? <Loader2 size={16} className="spin" /> : <Camera size={16} />}{" "}
              {reading ? "Opening photo…" : user.has_photo ? "Change photo" : "Add a photo"}
              <input
                type="file"
                accept={PHOTO_ACCEPT}
                className="sr-only"
                aria-label="Choose a photo"
                disabled={reading}
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  e.target.value = "";
                  if (file) void pick(file);
                }}
              />
            </label>
            {user.has_photo && (
              <button type="button" className="btn btn-ghost" onClick={() => setConfirmRemove(true)}>
                <Trash2 size={16} /> Remove photo
              </button>
            )}
          </div>
          <p className="faint settings-hint">
            Any photo from your phone or computer (JPEG, PNG, WebP or HEIC). You choose the square; it is saved small
            (512 × 512). Shown next to your name.
          </p>
        </div>
        <form className="settings-grid" onSubmit={(e) => void saveName(e)}>
          <label className="field">
            <span className="field-label">Name</span>
            <input className="input" value={name} onChange={(e) => setName(e.target.value)} maxLength={200} required />
          </label>
          <div className="field settings-actions">
            <button className="btn btn-primary" type="submit" disabled={!name.trim() || name.trim() === user.display_name}>
              Save name
            </button>
          </div>
        </form>
        {saved && <p className="faint settings-hint" role="status">{saved}</p>}
      </section>

      <section className="card" aria-labelledby="looks-title">
        <h2 className="card-title" id="looks-title">Language, time and look</h2>
        <div className="settings-grid">
          <label className="field">
            <span className="field-label">Language of summaries</span>
            <select className="select" value={prefs.summary_language ?? ""}
                    onChange={(e) => void onSave({ summary_language: (e.target.value || null) as MyPreferences["summary_language"] })}>
              <option value="">Organization default ({prefs.default_summary_language})</option>
              <option value="English">English</option>
              <option value="Hindi">Hindi</option>
            </select>
            <span className="faint settings-hint">New summaries of meetings you record. Existing ones stay as they are.</span>
          </label>
          <label className="field">
            <span className="field-label">Time zone</span>
            <select className="select" value={prefs.time_zone ?? ""}
                    onChange={(e) => {
                      const zone = e.target.value || null;
                      setDisplayTimeZone(zone ?? prefs.default_time_zone);
                      void onSave({ time_zone: zone });
                    }}>
              <option value="">Organization default ({prefs.default_time_zone ?? "local"})</option>
              {timeZones().map((z) => <option key={z} value={z}>{z.replace(/_/g, " ")}</option>)}
            </select>
            <span className="faint settings-hint">Times in the app are shown in this zone. Deadlines follow the organization's calendar.</span>
          </label>
          <label className="field">
            <span className="field-label">Start page</span>
            <select className="select" value={prefs.home_page}
                    onChange={(e) => void onSave({ home_page: e.target.value as MyPreferences["home_page"] })}>
              <option value="my_smriti">My Smriti</option>
              <option value="conversations">Conversations</option>
            </select>
          </label>
          <label className="field">
            <span className="field-label">Action board opens on</span>
            <select className="select" value={prefs.action_board_view}
                    onChange={(e) => void onSave({ action_board_view: e.target.value as MyPreferences["action_board_view"] })}>
              <option value="mine">Mine</option>
              <option value="all">All I can see</option>
              <option value="meeting">By meeting</option>
            </select>
          </label>
          <div className="field">
            <span className="field-label">Theme</span>
            <ThemeToggle />
          </div>
        </div>
      </section>

      {picked && (
        <PhotoCropper
          picture={picked}
          onClose={() => setPicked(undefined)}
          onSave={async (crop) => {
            const out = await api.uploadMyPhoto(await exportPhoto(picked, crop));
            updateUser({ ...user, has_photo: true, photo_version: out.photo_version });
            setError(undefined);
            setSaved("Photo saved.");
          }}
        />
      )}
      {confirmRemove && (
        <ConfirmDialog
          title="Remove your photo?"
          message="Your initials will show instead. You can add a photo again at any time."
          confirmLabel="Remove photo"
          onClose={() => setConfirmRemove(false)}
          onConfirm={async () => {
            await api.deleteMyPhoto();
            updateUser({ ...user, has_photo: false, photo_version: null });
            setSaved("Photo removed.");
          }}
        />
      )}
    </div>
  );
}

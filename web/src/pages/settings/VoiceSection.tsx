import { Mic2, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import * as api from "../../api/endpoints";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { ErrorAlert, Loading } from "../../components/ui";
import { formatDate } from "../../lib/format";
import { useAsync } from "../../lib/useAsync";
import { toast } from "../../lib/toast";

/** Talk to Smriti (plan 18.10): on by default; off = no voice panel and no mic. */
function VoiceCommandsCard() {
  const prefs = useAsync(() => api.getMyPreferences(), []);
  const [busy, setBusy] = useState(false);
  const on = prefs.data?.voice_enabled !== false;
  return (
    <section className="card" aria-labelledby="voice-commands-title">
      <h2 className="card-title" id="voice-commands-title">Talk to Smriti</h2>
      <ErrorAlert error={prefs.error} />
      <p style={{ marginTop: 0 }}>
        When the app opens, Smriti can offer to start a recording by voice, and the assistant has a mic. Smriti listens
        only after it asks you something or you tap the mic. Your voice is recognized on Eko&apos;s own servers (never
        by the browser or a cloud service) and is not stored.
      </p>
      <label className="row" style={{ gap: 8, fontWeight: 750 }}>
        <input
          type="checkbox"
          checked={on}
          disabled={!prefs.data || busy}
          onChange={async (e) => {
            setBusy(true);
            try {
              await api.saveMyPreferences({ voice_enabled: e.target.checked });
              await prefs.reload();
              toast(e.target.checked ? "Voice is on." : "Voice is off.");
            } finally {
              setBusy(false);
            }
          }}
        />
        Use voice (Talk to Smriti and the mic)
      </label>
    </section>
  );
}

export function VoiceSection() {
  return (
    <>
      <VoiceCommandsCard />
      <VoiceProfileCard />
    </>
  );
}

function VoiceProfileCard() {
  const voice = useAsync(() => api.getMyVoice(), []);
  const [confirm, setConfirm] = useState(false);
  const v = voice.data;

  return (
    <section className="card" aria-labelledby="voice-title">
      <h2 className="card-title" id="voice-title">Voice profile</h2>
      <ErrorAlert error={voice.error} />
      {!v ? (
        voice.error ? null : <Loading label="Loading your voice profile" />
      ) : (
        <>
          <p style={{ marginTop: 0 }}>
            {v.enrolled
              ? `Enrolled${v.enrolled_at ? ` on ${formatDate(v.enrolled_at)}` : ""} from ${v.recordings} recording${v.recordings === 1 ? "" : "s"}. Smriti may suggest your name when you speak in meetings you attend; a person always confirms it.`
              : "Not enrolled. With a voice profile, Smriti can suggest your name when you speak; it is optional."}
          </p>
          {v.last_enrollment?.status === "failed" && (
            <p className="faint settings-hint">The last recording was not used: {v.last_enrollment.error ?? "please record again"}.</p>
          )}
          <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
            <Link className="btn btn-primary" to="/voice">
              <Mic2 size={16} /> {v.enrolled ? "Re-record or add a device" : "Record my voice"}
            </Link>
            {v.enrolled && (
              <button type="button" className="btn btn-ghost" onClick={() => setConfirm(true)}>
                <Trash2 size={16} /> Delete my voice profile
              </button>
            )}
          </div>
        </>
      )}
      {confirm && (
        <ConfirmDialog
          title="Delete your voice profile?"
          message="It is deleted at once. Smriti stops suggesting your name from your voice; names already confirmed stay."
          confirmLabel="Delete voice profile"
          onClose={() => setConfirm(false)}
          onConfirm={async () => {
            await api.deleteMyVoice();
            await voice.reload();
            toast("Voice profile deleted.");
          }}
        />
      )}
    </section>
  );
}

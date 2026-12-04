import { Download, Loader2, Share2 } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { toast } from "../../lib/toast";
import * as api from "../../api/endpoints";
import { ErrorAlert, Loading } from "../../components/ui";
import { formatDate } from "../../lib/format";
import { useAsync } from "../../lib/useAsync";
import { VoiceSection } from "./VoiceSection";

export function PrivacySection() {
  const shares = useAsync(() => api.listMyShares(), []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [done, setDone] = useState(false);

  async function download() {
    setBusy(true);
    setError(undefined);
    setDone(false);
    try {
      const { url, filename } = await api.downloadMyData();
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
      setDone(true);
      toast("Your data is downloading.");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="settings-stack">
      <section className="card" aria-labelledby="data-title">
        <h2 className="card-title" id="data-title">Download my data</h2>
        <p style={{ marginTop: 0 }}>
          One file with the transcripts and summaries of the meetings you recorded, and your action points.
          Numbers such as Aadhaar, PAN, card, account and phone numbers stay hidden, as everywhere in Smriti.
        </p>
        <ErrorAlert error={error} />
        <button type="button" className="btn btn-primary" onClick={() => void download()} disabled={busy}>
          {busy ? <Loader2 size={16} className="spin" /> : <Download size={16} />} Download my data
        </button>
        {done && <p className="faint settings-hint" role="status">Downloaded. The download is recorded in the audit log.</p>}
      </section>

      <VoiceSection />

      <section className="card" aria-labelledby="shares-title">
        <h2 className="card-title" id="shares-title">
          <Share2 size={19} /> Who my meetings are shared with
        </h2>
        <ErrorAlert error={shares.error} />
        {!shares.data ? (
          shares.error ? null : <Loading label="Loading shares" />
        ) : shares.data.length === 0 ? (
          <p className="muted" style={{ margin: 0 }}>None of your meetings is shared with anyone.</p>
        ) : (
          <ul className="share-list">
            {shares.data.map((m) => (
              <li key={m.conversation_id}>
                <Link to={`/conversations/${m.conversation_id}`} className="share-title">{m.title}</Link>
                <span className="faint"> · {formatDate(m.created_at)}</span>
                <div className="share-people">
                  {m.shared_with.map((w) => (
                    <span key={w.user_id} className="pill">{w.name} · {w.level}</span>
                  ))}
                </div>
              </li>
            ))}
          </ul>
        )}
        <p className="faint settings-hint">Change sharing on each meeting's page. Admins cannot read your meetings unless break-glass is used, and then you are told.</p>
      </section>
    </div>
  );
}

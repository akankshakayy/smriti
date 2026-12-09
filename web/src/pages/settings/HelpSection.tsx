import { Loader2, Send } from "lucide-react";
import { type FormEvent, useState } from "react";
import { useLocation } from "react-router-dom";

import { toast } from "../../lib/toast";
import * as api from "../../api/endpoints";
import { ErrorAlert } from "../../components/ui";
import { SHORTCUTS } from "../../lib/shortcuts";
import { useAsync } from "../../lib/useAsync";
import { AppFooter } from "../../components/AppFooter";

export function HelpSection({ onStartTour }: { onStartTour?: () => void }) {
  const about = useAsync(() => api.getAbout(), []);
  const location = useLocation();
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [sent, setSent] = useState(false);

  async function send(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      await api.sendFeedback(message.trim(), location.pathname);
      setMessage("");
      setSent(true);
      toast("Feedback sent. Thank you.");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="settings-stack">
      <section className="card" aria-labelledby="guide-title">
        <h2 className="card-title" id="guide-title">Short guide</h2>
        <ol className="guide-list">
          <li><strong>Record or upload</strong> a meeting from My Smriti or Conversations. The red dot shows while recording.</li>
          <li><strong>Smriti transcribes it</strong>, finds who spoke, and writes the summary, decisions, commitments and action points.</li>
          <li><strong>Check the sources.</strong> Every point cites the lines it rests on; tap a citation to jump to the transcript.</li>
          <li><strong>Correct what is wrong</strong>: transcript lines, speaker names and summary items can be edited in place.</li>
          <li><strong>Ask</strong> questions about past meetings; answers come only from meetings you can open, with sources.</li>
          <li><strong>Action points</strong> list what you owe and what waits on you; accept or change deadlines Smriti set.</li>
        </ol>
        {onStartTour && (
          <button type="button" className="btn" onClick={onStartTour}>Show the welcome tour again</button>
        )}
      </section>

      <section className="card" aria-labelledby="keys-title">
        <h2 className="card-title" id="keys-title">Keyboard shortcuts</h2>
        <dl className="config-list">
          {SHORTCUTS.map((s) => (
            <div key={s.keys}>
              <dt><kbd>{s.keys}</kbd></dt>
              <dd>{s.does}</dd>
            </div>
          ))}
        </dl>
      </section>

      <section className="card" aria-labelledby="feedback-title">
        <h2 className="card-title" id="feedback-title">Send feedback</h2>
        <form onSubmit={(e) => void send(e)} className="stack" style={{ gap: 10 }}>
          <label className="field">
            <span className="field-label">What works, what doesn't, what you'd like</span>
            <textarea className="input" rows={4} value={message} minLength={3} maxLength={2000} required
                      onChange={(e) => { setMessage(e.target.value); setSent(false); }} />
          </label>
          <ErrorAlert error={error} />
          <div className="row" style={{ gap: 10 }}>
            <button className="btn btn-primary" type="submit" disabled={busy || message.trim().length < 3}>
              {busy ? <Loader2 size={16} className="spin" /> : <Send size={16} />} Send to admins
            </button>
            {sent && <span className="faint" role="status">Sent. Thank you.</span>}
          </div>
          <p className="faint settings-hint">Your admins see your name and message. Don't paste meeting content here.</p>
        </form>
      </section>

      <section className="card" aria-labelledby="about-title">
        <h2 className="card-title" id="about-title">About</h2>
        {about.data ? (
          <p style={{ margin: 0 }}>
            Smriti {about.data.version}
            {about.data.release ? ` · release ${about.data.release}` : ""} · {about.data.environment}
          </p>
        ) : (
          <ErrorAlert error={about.error} />
        )}
        <p className="faint settings-hint">Organizational memory for Eko: on-premises transcription, summaries with sources, and questions about past meetings.</p>
        <AppFooter supportEmail={about.data?.support_email} />
      </section>
    </div>
  );
}

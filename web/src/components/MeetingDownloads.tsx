import { ClipboardCopy, Download, FileText, Loader2 } from "lucide-react";
import { useState } from "react";

import { rawRequest, request } from "../api/client";
import { toast, toastError } from "../lib/toast";
import { Modal } from "./ui";

/** Download and share a meeting (plan 14.22), for anyone who can open it: the summary
 *  and action points as PDF or Word, the transcript as PDF, Word or text in the script
 *  chosen, and "Copy as email". Every download is audited on the server. */

type What = "summary" | "transcript";
type Format = "pdf" | "docx" | "txt";
type Script = "original" | "roman" | "english";

const SCRIPTS: { value: Script; label: string }[] = [
  { value: "roman", label: "Hinglish (Roman letters)" },
  { value: "original", label: "Original (Hindi in Devanagari)" },
  { value: "english", label: "English (machine translation)" },
];

function savedName(response: Response, fallback: string): string {
  const header = response.headers.get("content-disposition") ?? "";
  const star = /filename\*=UTF-8''([^;]+)/i.exec(header);
  if (star) return decodeURIComponent(star[1]);
  const plain = /filename="([^"]+)"/i.exec(header);
  return plain ? plain[1] : fallback;
}

export async function downloadMeeting(
  conversationId: string,
  params: { what: What; format: Format; script?: Script; timestamps?: boolean; speakers?: boolean },
): Promise<void> {
  const query: Record<string, string> = { what: params.what, format: params.format };
  if (params.what === "transcript") {
    query.script = params.script ?? "original";
    query.timestamps = String(params.timestamps ?? true);
    query.speakers = String(params.speakers ?? true);
  }
  const response = await rawRequest(`/conversations/${conversationId}/download`, { query });
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = savedName(response, `meeting-${params.what}.${params.format}`);
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

export async function copyMeetingAsEmail(conversationId: string): Promise<void> {
  const { subject, text } = await request<{ subject: string; text: string }>(`/conversations/${conversationId}/email-text`);
  await navigator.clipboard.writeText(`Subject: ${subject}\n\n${text}`);
}

export function MeetingDownloads({ conversationId, onClose }: { conversationId: string; onClose: () => void }) {
  const [busy, setBusy] = useState<string>();
  const [script, setScript] = useState<Script>("roman");
  const [timestamps, setTimestamps] = useState(true);
  const [speakers, setSpeakers] = useState(true);

  async function run(key: string, task: () => Promise<void>, done: string) {
    setBusy(key);
    try {
      await task();
      toast(done);
    } catch (err) {
      toastError(err, "Couldn't do that");
    } finally {
      setBusy(undefined);
    }
  }

  const button = (key: string, label: string, task: () => Promise<void>, done = "Downloaded.") => (
    <button type="button" className="btn btn-sm" disabled={!!busy} onClick={() => void run(key, task, done)}>
      {busy === key ? <Loader2 size={14} className="spin" /> : <Download size={14} />} {label}
    </button>
  );

  return (
    <Modal title="Download and share" onClose={onClose}>
      <section aria-labelledby="dl-summary" style={{ marginBottom: 18 }}>
        <h3 id="dl-summary" className="card-title" style={{ fontSize: "1rem" }}>
          <FileText size={17} /> Summary and action points
        </h3>
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          {button("s-pdf", "PDF", () => downloadMeeting(conversationId, { what: "summary", format: "pdf" }))}
          {button("s-docx", "Word", () => downloadMeeting(conversationId, { what: "summary", format: "docx" }))}
          <button
            type="button"
            className="btn btn-sm btn-primary"
            disabled={!!busy}
            onClick={() => void run("email", () => copyMeetingAsEmail(conversationId), "Copied: paste it into an e-mail.")}
          >
            {busy === "email" ? <Loader2 size={14} className="spin" /> : <ClipboardCopy size={14} />} Copy as email
          </button>
        </div>
      </section>

      <section aria-labelledby="dl-transcript">
        <h3 id="dl-transcript" className="card-title" style={{ fontSize: "1rem" }}>
          <FileText size={17} /> Transcript
        </h3>
        <label className="field">
          <span className="field-label">Language</span>
          <select className="select" value={script} onChange={(e) => setScript(e.target.value as Script)}>
            {SCRIPTS.map((s) => (
              <option key={s.value} value={s.value}>{s.label}</option>
            ))}
          </select>
        </label>
        <label className="switch-row">
          <input type="checkbox" checked={timestamps} onChange={(e) => setTimestamps(e.target.checked)} />
          <span>Timestamps</span>
        </label>
        <label className="switch-row">
          <input type="checkbox" checked={speakers} onChange={(e) => setSpeakers(e.target.checked)} />
          <span>Speaker labels</span>
        </label>
        <div className="row" style={{ gap: 8, flexWrap: "wrap", marginTop: 8 }}>
          {(["pdf", "docx", "txt"] as const).map((format) =>
            button(`t-${format}`, format === "pdf" ? "PDF" : format === "docx" ? "Word" : "Text", () =>
              downloadMeeting(conversationId, { what: "transcript", format, script, timestamps, speakers }),
            ),
          )}
        </div>
        {script === "english" && (
          <p className="faint" style={{ marginTop: 8 }}>
            English needs the meeting's machine translation: if it isn't made yet, choose English on the transcript first.
          </p>
        )}
      </section>
      <p className="faint" style={{ marginTop: 16 }}>Files name the meeting and its date and say "Generated by Smriti".</p>
    </Modal>
  );
}

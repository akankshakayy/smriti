import { BellRing, Mic2 } from "lucide-react";
import { useState } from "react";

import * as api from "../api/endpoints";
import type { VoiceEnrollmentPerson, VoiceEnrollmentState, VoiceQuality } from "../api/types";
import { ErrorAlert, Loading } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { useAsync } from "../lib/useAsync";
import { usePageTitle } from "../lib/title";

const STATE: Record<VoiceEnrollmentState, { label: string; pill: string }> = {
  enrolled: { label: "Enrolled", pill: "pill-mint" },
  processing: { label: "Processing", pill: "pill-sky" },
  needs_re_recording: { label: "Needs re-recording", pill: "pill-sun" },
  deleted_by_person: { label: "Deleted by the person", pill: "pill-coral" },
  not_enrolled: { label: "Not enrolled", pill: "pill-violet" },
};

export const QUALITY: Record<VoiceQuality, string> = {
  accepted: "Accepted",
  too_short: "Too short",
  too_quiet: "Too quiet",
  too_loud: "Too loud (distorted)",
  too_noisy: "Too noisy",
  unreadable: "Could not be read",
};

const when = (v: string | null) => (v ? formatDateTime(v) : "—");
const name = (p: VoiceEnrollmentPerson) => p.display_name || p.username;

/** Who has enrolled their voice (10.12 follow-up), for the admins of the organization.
 *  Status only: no audio and no voiceprint is ever shown or sent to this page. */
export function AdminVoiceEnrollmentPage() {
  usePageTitle("Admin", "Voice enrollment");
  const data = useAsync(api.getVoiceEnrollmentOverview, []);
  const [error, setError] = useState<string>();
  const [notice, setNotice] = useState<string>();
  const [busy, setBusy] = useState<string>();

  async function remind(p: VoiceEnrollmentPerson) {
    setBusy(p.user_id);
    setError(undefined);
    setNotice(undefined);
    try {
      await api.remindToEnroll(p.user_id);
      setNotice(`Reminder sent to ${name(p)} (in Smriti).`);
      await data.reload();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(undefined);
    }
  }

  const people = data.data?.people ?? [];
  const enrolled = people.filter((p) => p.enrolled || p.status === "processing");
  const notEnrolled = people.filter((p) => !p.enrolled && p.status !== "processing");
  return (
    <>
      <header className="page-head">
        <div>
          <h1 className="page-title">Voice enrollment</h1>
          <p className="page-sub">
            Who has a voiceprint in your organization. Status only: nobody, including administrators, can hear a recording or see a voiceprint.
          </p>
        </div>
      </header>
      <ErrorAlert error={error ?? data.error} />
      {notice && <div className="alert alert-info" role="status">{notice}</div>}
      {data.loading && !data.data ? (
        <Loading label="Loading voice enrollment" />
      ) : data.data ? (
        <>
          {!data.data.enabled && (
            <div className="alert alert-info" role="status">Voice enrollment is not switched on for this server (VOICEPRINT_KEY is not set).</div>
          )}
          <p className="muted">
            <Mic2 size={15} /> {data.data.enrolled} of {data.data.users} people enrolled.
          </p>

          <section className="clay card" aria-label="Enrolled" style={{ marginBottom: 20 }}>
            <h2 className="card-title">Enrolled</h2>
            {enrolled.length === 0 ? (
              <p className="faint">Nobody has enrolled yet.</p>
            ) : (
              <div className="table-wrap">
                <table className="table">
                  <thead>
                    <tr>
                      <th>Person</th>
                      <th>Status</th>
                      <th>Enrolled on</th>
                      <th>Devices</th>
                      <th>Quality</th>
                      <th>Last updated</th>
                    </tr>
                  </thead>
                  <tbody>
                    {enrolled.map((p) => (
                      <tr key={p.user_id}>
                        <td>{name(p)}</td>
                        <td><span className={`pill ${STATE[p.status].pill}`}>{STATE[p.status].label}</span></td>
                        <td>{when(p.enrolled_at)}</td>
                        <td>{p.devices}</td>
                        <td>{p.quality ? QUALITY[p.quality] : "—"}</td>
                        <td>{when(p.last_updated)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="clay card" aria-label="Not enrolled">
            <h2 className="card-title">Not enrolled</h2>
            {notEnrolled.length === 0 ? (
              <p className="faint">Everyone has enrolled.</p>
            ) : (
              <div className="table-wrap">
                <table className="table">
                  <thead>
                    <tr>
                      <th>Person</th>
                      <th>Status</th>
                      <th>Last recording</th>
                      <th>Last updated</th>
                      <th>Last reminded</th>
                      <th aria-label="Actions" />
                    </tr>
                  </thead>
                  <tbody>
                    {notEnrolled.map((p) => (
                      <tr key={p.user_id}>
                        <td>{name(p)}</td>
                        <td><span className={`pill ${STATE[p.status].pill}`}>{STATE[p.status].label}</span></td>
                        <td>{p.quality ? QUALITY[p.quality] : "—"}</td>
                        <td>{when(p.last_updated)}</td>
                        <td>{when(p.last_reminded_at)}</td>
                        <td>
                          {p.can_remind ? (
                            <button className="btn btn-sm" type="button" disabled={busy === p.user_id} onClick={() => void remind(p)}>
                              <BellRing size={14} /> Remind
                            </button>
                          ) : (
                            <span className="faint">
                              {p.status === "deleted_by_person" ? "Their choice" : "Reminded today"}
                            </span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      ) : null}
    </>
  );
}

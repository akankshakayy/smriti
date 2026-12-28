import { Check, Mail, Plus, Trash2, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import * as api from "../api/endpoints";
import type { ConversationEmail, EmailRecipient, MeetingEmailItem, MeetingEmailOverview } from "../api/types";
import { formatDateTime } from "../lib/format";
import { toast, toastError } from "../lib/toast";
import { useAsync } from "../lib/useAsync";
import { useConfirm } from "./ConfirmDialog";
import { ErrorAlert, Loading } from "./ui";

/** Daily meeting e-mail (plan 18.6). Nothing is e-mailed without the owner's yes for
 *  that meeting; with several meetings waiting, the owner says how they are grouped. */

function label(r: EmailRecipient) {
  return r.name ? `${r.name} <${r.address}>` : r.address;
}

function RecipientPicker({ recipients, chosen, onChange, name }: {
  recipients: EmailRecipient[];
  chosen: Set<string>;
  onChange: (next: Set<string>) => void;
  name: string;
}) {
  const active = recipients.filter((r) => r.active);
  if (active.length === 0) {
    return (
      <p className="faint">
        Your recipient list is empty: <Link to="/settings/notifications">add addresses in Settings</Link>.
      </p>
    );
  }
  return (
    <fieldset className="email-recipients" aria-label={`Recipients for ${name}`}>
      {active.map((r) => (
        <label key={r.id} className="switch-row">
          <input
            type="checkbox"
            checked={chosen.has(r.id)}
            onChange={(e) => {
              const next = new Set(chosen);
              if (e.target.checked) next.add(r.id);
              else next.delete(r.id);
              onChange(next);
            }}
          />
          <span>{label(r)}</span>
        </label>
      ))}
    </fieldset>
  );
}

function AskedRow({ item, recipients, onDecided }: {
  item: MeetingEmailItem;
  recipients: EmailRecipient[];
  onDecided: () => void;
}) {
  const [chosen, setChosen] = useState(() => new Set(recipients.filter((r) => r.active).map((r) => r.id)));
  const [busy, setBusy] = useState(false);

  async function decide(send: boolean) {
    setBusy(true);
    try {
      const saved = await api.decideConversationEmail(item.conversation_id, send, send ? [...chosen] : undefined);
      toast(!send ? "It won't be e-mailed." : saved.sending_now ? "Approved: it is being sent now." : "Approved for the daily e-mail.");
      onDecided();
    } catch (err) {
      toastError(err, "Couldn't save the decision");
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="inbox-item" aria-label={`E-mail ${item.title}?`}>
      <div style={{ minWidth: 0, flex: "1 1 260px" }}>
        <div className="inbox-text">
          Send <Link to={`/conversations/${item.conversation_id}`}>“{item.title}”</Link> (summary and action points) in
          tonight's e-mail?
        </div>
        <RecipientPicker recipients={recipients} chosen={chosen} onChange={setChosen} name={item.title} />
        <div className="faint inbox-meta">Asked {formatDateTime(item.asked_at)}</div>
      </div>
      <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
        <button type="button" className="btn btn-sm btn-primary" disabled={busy || chosen.size === 0} onClick={() => decide(true)}>
          <Check size={14} /> Send tonight
        </button>
        <button type="button" className="btn btn-sm btn-ghost" disabled={busy} onClick={() => decide(false)}>
          <X size={14} /> Don't send
        </button>
      </div>
    </li>
  );
}

type Mode = "one" | "each" | "custom";

function initialGroups(tonight: MeetingEmailItem[]): Record<string, number> {
  return Object.fromEntries(tonight.map((m, i) => [m.conversation_id, m.group_no ?? i + 1]));
}

function Grouping({ overview, onSaved }: { overview: MeetingEmailOverview; onSaved: (o: MeetingEmailOverview) => void }) {
  const tonight = overview.tonight;
  const [mode, setMode] = useState<Mode>("one");
  const [groups, setGroups] = useState<Record<string, number>>(() => initialGroups(tonight));
  const [busy, setBusy] = useState(false);

  function plan(): string[][] {
    if (mode === "one") return [tonight.map((m) => m.conversation_id)];
    if (mode === "each") return tonight.map((m) => [m.conversation_id]);
    const by: Record<number, string[]> = {};
    for (const m of tonight) (by[groups[m.conversation_id]] ??= []).push(m.conversation_id);
    return Object.keys(by).map(Number).sort((a, b) => a - b).map((k) => by[k]);
  }

  async function save() {
    setBusy(true);
    try {
      onSaved(await api.setMeetingEmailGrouping(plan()));
      toast("Saved: tonight's e-mails are set.");
    } catch (err) {
      toastError(err, "Couldn't save the grouping");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="email-grouping" role="group" aria-label="How to send tonight's meetings">
      <p className="inbox-text">
        <strong>{tonight.length} meetings</strong> are waiting for tonight. How should they be sent? Nothing is sent until you
        choose.
      </p>
      <label className="switch-row">
        <input type="radio" name="email-mode" checked={mode === "one"} onChange={() => setMode("one")} />
        <span>All in one e-mail</span>
      </label>
      <label className="switch-row">
        <input type="radio" name="email-mode" checked={mode === "each"} onChange={() => setMode("each")} />
        <span>One e-mail per meeting ({tonight.length} e-mails)</span>
      </label>
      <label className="switch-row">
        <input type="radio" name="email-mode" checked={mode === "custom"} onChange={() => setMode("custom")} />
        <span>Let me group them</span>
      </label>
      {mode === "custom" && (
        <ul className="inbox-list">
          {tonight.map((m) => (
            <li key={m.conversation_id} className="inbox-item">
              <span className="inbox-text" style={{ flex: "1 1 200px" }}>{m.title}</span>
              <select
                className="select"
                aria-label={`E-mail for ${m.title}`}
                value={groups[m.conversation_id]}
                onChange={(e) => setGroups((g) => ({ ...g, [m.conversation_id]: Number(e.target.value) }))}
              >
                {tonight.map((_, i) => (
                  <option key={i} value={i + 1}>E-mail {i + 1}</option>
                ))}
              </select>
            </li>
          ))}
        </ul>
      )}
      <button type="button" className="btn btn-sm btn-primary" disabled={busy} onClick={save}>
        <Check size={14} /> Save how to send
      </button>
    </div>
  );
}

/** The Inbox card: meetings asking for a yes / no, and tonight's grouping. */
export function MeetingEmailInbox() {
  const state = useAsync(() => api.getMeetingEmails(), []);
  const [fresh, setFresh] = useState<MeetingEmailOverview>();
  const data = fresh ?? state.data;
  if (state.error) return <ErrorAlert error={state.error} />;
  if (!data) return state.loading ? <Loading label="Loading meeting e-mails" /> : null;
  if (!data.enabled) return null;
  const reload = () => void api.getMeetingEmails().then(setFresh, () => undefined);
  const time = formatDateTime(data.next_send_at);
  const groupsDecided = !data.needs_grouping && data.tonight.length > 0;

  return (
    <section className="clay card" aria-label="Meeting e-mails" style={{ marginBottom: 20 }}>
      <h2 className="card-title">
        <Mail size={19} /> Meeting e-mails
        {data.asked.length + (data.needs_grouping ? 1 : 0) > 0 && (
          <span className="pill pill-sun">{data.asked.length + (data.needs_grouping ? 1 : 0)}</span>
        )}
      </h2>
      <p className="faint">
        Approved meetings are e-mailed at {data.send_time} each day (next: {time}). Each recipient gets only the meetings you
        chose for them. A meeting you approve after {data.send_time} is sent right away.
      </p>
      {!data.mail_ready && (
        <p className="sun-text" role="status">No mail server is set up yet: approved meetings wait until one is.</p>
      )}
      {data.asked.length === 0 && data.tonight.length === 0 && <p className="faint inbox-none">Nothing waiting.</p>}
      <ul className="inbox-list">
        {data.asked.map((m) => (
          <AskedRow key={m.conversation_id} item={m} recipients={data.recipients} onDecided={reload} />
        ))}
      </ul>
      {data.needs_grouping && <Grouping key={data.tonight.map((m) => m.conversation_id).join()} overview={data} onSaved={setFresh} />}
      {groupsDecided && (
        <p className="faint">
          Tonight: {data.tonight.length} meeting(s) in {new Set(data.tonight.map((m) => m.group_no ?? 1)).size} e-mail(s):{" "}
          {data.tonight.map((m) => m.title).join(", ")}.
        </p>
      )}
    </section>
  );
}

/** The meeting page switch (owner only). */
export function MeetingEmailCard({ conversationId }: { conversationId: string }) {
  const state = useAsync(() => api.getConversationEmail(conversationId), [conversationId]);
  const [fresh, setFresh] = useState<ConversationEmail>();
  const [chosen, setChosen] = useState<Set<string>>();
  const [busy, setBusy] = useState(false);
  const data = fresh ?? state.data;
  if (!data || !data.enabled || !data.can_decide) return null;
  const on = data.state === "approved";
  const picked = chosen ?? new Set(on ? data.recipient_ids : data.recipients.filter((r) => r.active).map((r) => r.id));

  async function save(send: boolean) {
    setBusy(true);
    try {
      const saved = await api.decideConversationEmail(conversationId, send, send ? [...picked] : undefined);
      setFresh(saved);
      setChosen(undefined);
      toast(!send ? "It won't be e-mailed." : saved.sending_now ? "Approved: it is being sent now." : "Approved for the daily e-mail.");
    } catch (err) {
      toastError(err, "Couldn't save");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="clay card" aria-label="Daily e-mail">
      <h2 className="card-title">
        <Mail size={19} /> Daily e-mail
      </h2>
      {data.state === "sent" ? (
        <p className="muted">E-mailed {data.sent_at ? formatDateTime(data.sent_at) : ""}.</p>
      ) : (
        <>
          <p className="muted">
            {on
              ? data.sending_now
                ? "This meeting's summary and action points are being sent now."
                : `This meeting's summary and action points go out ${formatDateTime(data.next_send_at)}.`
              : "Send this meeting's summary and action points in the next daily e-mail?"}
          </p>
          <RecipientPicker recipients={data.recipients} chosen={picked} onChange={setChosen} name="this meeting" />
          <div className="row" style={{ gap: 6, flexWrap: "wrap", marginTop: 8 }}>
            <button type="button" className="btn btn-sm btn-primary" disabled={busy || picked.size === 0} onClick={() => save(true)}>
              <Check size={14} /> {on ? "Save recipients" : "Send in the daily e-mail"}
            </button>
            {(on || data.state === "asked") && (
              <button type="button" className="btn btn-sm btn-ghost" disabled={busy} onClick={() => save(false)}>
                <X size={14} /> Don't send
              </button>
            )}
          </div>
        </>
      )}
    </section>
  );
}

/** Settings > Notifications: my recipient list (it changes over time). */
export function EmailRecipientsSection() {
  const state = useAsync(() => api.listEmailRecipients(), []);
  const [rows, setRows] = useState<EmailRecipient[]>();
  const [address, setAddress] = useState("");
  const [name, setName] = useState("");
  const [error, setError] = useState<string>();
  const [confirmDialog, ask] = useConfirm();
  const list = rows ?? state.data ?? [];

  async function add(e: React.FormEvent) {
    e.preventDefault();
    setError(undefined);
    try {
      const row = await api.addEmailRecipient(address.trim(), name.trim());
      setRows([...list, row]);
      setAddress("");
      setName("");
    } catch (err) {
      setError((err as Error).message);
    }
  }

  async function toggle(r: EmailRecipient, active: boolean) {
    try {
      const row = await api.updateEmailRecipient(r.id, { active });
      setRows(list.map((x) => (x.id === r.id ? row : x)));
    } catch (err) {
      toastError(err, "Couldn't save");
    }
  }

  function remove(r: EmailRecipient) {
    ask({
      title: "Remove this address?",
      message: `${r.address} stops getting meeting e-mails, including meetings already approved for it.`,
      confirmLabel: "Remove",
      onConfirm: async () => {
        await api.removeEmailRecipient(r.id);
        setRows(list.filter((x) => x.id !== r.id));
      },
    });
  }

  return (
    <section className="card" aria-labelledby="email-recipients">
      <h2 className="card-title" id="email-recipients">
        <Mail size={18} /> Daily meeting e-mail: recipients
      </h2>
      <p className="faint settings-hint">
        When a meeting's summary is ready, Smriti asks you (in the Inbox) whether to e-mail it and to whom. Approved
        meetings go out once a day. Change this list any time; a switched-off address gets nothing.
      </p>
      <ErrorAlert error={state.error} />
      {state.loading && !state.data && <Loading label="Loading recipients" />}
      <ul className="settings-switches">
        {list.map((r) => (
          <li key={r.id} className="row" style={{ gap: 8, alignItems: "center" }}>
            <label className="switch-row" style={{ flex: "1 1 auto" }}>
              <input type="checkbox" checked={r.active} onChange={(e) => toggle(r, e.target.checked)} />
              <span>{label(r)}</span>
            </label>
            <button type="button" className="btn btn-sm btn-ghost" aria-label={`Remove ${r.address}`} onClick={() => remove(r)}>
              <Trash2 size={14} />
            </button>
          </li>
        ))}
      </ul>
      <form className="row" style={{ gap: 8, flexWrap: "wrap" }} onSubmit={add}>
        <input className="input" type="email" required placeholder="name@company.com" aria-label="E-mail address"
               value={address} onChange={(e) => setAddress(e.target.value)} />
        <input className="input" placeholder="Name (optional)" aria-label="Name" value={name}
               onChange={(e) => setName(e.target.value)} />
        <button type="submit" className="btn btn-sm btn-primary"><Plus size={14} /> Add</button>
      </form>
      <ErrorAlert error={error} />
      {confirmDialog}
    </section>
  );
}

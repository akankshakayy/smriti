import { FileText, LayoutGrid, ListChecks, Search, UserRound } from "lucide-react";
import { type KeyboardEvent, type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

import * as api from "../api/endpoints";
import type { ActionPoint, Conversation, DirectoryUser } from "../api/types";
import { formatDate } from "../lib/format";

type Hit = { key: string; group: string; label: string; hint?: string; icon: ReactNode; to: string };

const MAX_PER_GROUP = 5;

function matches(text: string, q: string): boolean {
  return text.toLowerCase().includes(q.toLowerCase());
}

/** The global search box (14.14): meetings and action points by title, people by name,
 *  and a full search of what was said. Opened from the sidebar, "/" or Ctrl/⌘+K.
 *  Everything comes from APIs that already apply the person's permissions. */
export function GlobalSearch({ open, onClose }: { open: boolean; onClose: () => void }) {
  const navigate = useNavigate();
  const input = useRef<HTMLInputElement>(null);
  const [q, setQ] = useState("");
  const [active, setActive] = useState(0);
  const [meetings, setMeetings] = useState<Conversation[]>();
  const [points, setPoints] = useState<ActionPoint[]>();
  const [people, setPeople] = useState<DirectoryUser[]>([]);

  useEffect(() => {
    if (!open) return;
    setQ("");
    setActive(0);
    window.setTimeout(() => input.current?.focus(), 0);
    api.listConversations().then(setMeetings, () => setMeetings([]));
    api.listActionPoints({}).then(setPoints, () => setPoints([]));
  }, [open]);

  useEffect(() => {
    const term = q.trim();
    if (!open || term.length < 2) {
      setPeople([]);
      return;
    }
    const timer = window.setTimeout(() => api.searchUsers(term).then(setPeople, () => setPeople([])), 200);
    return () => window.clearTimeout(timer);
  }, [q, open]);

  const hits = useMemo<Hit[]>(() => {
    const term = q.trim();
    if (!term) {
      return (meetings ?? []).slice(0, MAX_PER_GROUP).map((m) => ({
        key: `m${m.id}`, group: "Recent meetings", label: m.title, hint: formatDate(m.created_at),
        icon: <LayoutGrid size={16} />, to: `/conversations/${m.id}`,
      }));
    }
    const out: Hit[] = [];
    for (const m of (meetings ?? []).filter((m) => matches(m.title, term)).slice(0, MAX_PER_GROUP)) {
      out.push({ key: `m${m.id}`, group: "Meetings", label: m.title, hint: formatDate(m.created_at), icon: <LayoutGrid size={16} />, to: `/conversations/${m.id}` });
    }
    for (const p of (points ?? []).filter((p) => matches(p.title, term)).slice(0, MAX_PER_GROUP)) {
      out.push({ key: `a${p.id}`, group: "Action points", label: p.title, hint: p.origin_conversation_title ?? undefined, icon: <ListChecks size={16} />,
                 to: `/conversations/${p.origin_conversation_id}?tab=actions` });
    }
    for (const u of people.slice(0, MAX_PER_GROUP)) {
      out.push({ key: `p${u.id}`, group: "People", label: u.display_name || u.username, hint: "Search what they said", icon: <UserRound size={16} />,
                 to: `/search?q=${encodeURIComponent(u.display_name || u.username)}` });
    }
    out.push({ key: "all", group: "Everything said", label: `Search all transcripts for “${term}”`, icon: <FileText size={16} />, to: `/search?q=${encodeURIComponent(term)}` });
    return out;
  }, [q, meetings, points, people]);  // prettier-ignore

  if (!open) return null;

  function go(hit: Hit | undefined) {
    if (!hit) return;
    onClose();
    navigate(hit.to);
  }

  function onKey(e: KeyboardEvent) {
    if (e.key === "ArrowDown") { e.preventDefault(); setActive((a) => Math.min(a + 1, hits.length - 1)); }
    if (e.key === "ArrowUp") { e.preventDefault(); setActive((a) => Math.max(a - 1, 0)); }
    if (e.key === "Enter") { e.preventDefault(); go(hits[active]); }
    if (e.key === "Escape") { e.preventDefault(); onClose(); }
  }  // prettier-ignore

  let lastGroup = "";
  return (
    <div className="modal-scrim palette-scrim" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="palette clay" role="dialog" aria-modal="true" aria-label="Search">
        <div className="palette-input">
          <Search size={18} aria-hidden />
          <input
            ref={input}
            value={q}
            onChange={(e) => { setQ(e.target.value); setActive(0); }}
            onKeyDown={onKey}
            placeholder="Meetings, action points, people…"
            aria-label="Search meetings, action points and people"
            role="combobox"
            aria-expanded="true"
            aria-controls="palette-results"
            aria-activedescendant={hits[active] ? `hit-${hits[active].key}` : undefined}
          />
          <kbd>Esc</kbd>
        </div>
        <ul className="palette-results" id="palette-results" role="listbox" aria-label="Results">
          {meetings === undefined && <li className="faint palette-empty">Loading…</li>}
          {meetings !== undefined && hits.length === 0 && <li className="faint palette-empty">No meetings yet. Record or upload one to start.</li>}
          {hits.map((h, i) => {
            const header = h.group !== lastGroup ? h.group : null;
            lastGroup = h.group;
            return (
              <li key={h.key} role="presentation">
                {header && <div className="palette-group" aria-hidden>{header}</div>}
                <div
                  id={`hit-${h.key}`}
                  role="option"
                  aria-selected={i === active}
                  className={`palette-hit${i === active ? " active" : ""}`}
                  onMouseEnter={() => setActive(i)}
                  onClick={() => go(h)}
                >
                  {h.icon}
                  <span className="palette-label">{h.label}</span>
                  {h.hint && <span className="faint palette-hint">{h.hint}</span>}
                </div>
              </li>
            );
          })}
        </ul>
      </div>
    </div>
  );
}

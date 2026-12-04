import { Share2, Trash2, UserPlus } from "lucide-react";
import { useEffect, useState } from "react";

import { useConfirm } from "./ConfirmDialog";
import { toast } from "../lib/toast";
import * as api from "../api/endpoints";
import type { AccessLevel, DirectoryUser } from "../api/types";
import { initials } from "../lib/format";
import { useAsync } from "../lib/useAsync";
import { ErrorAlert } from "./ui";

/** Owner-only: who else can see this meeting. */
export function SharePanel({ conversationId, ownerId }: { conversationId: string; ownerId: string }) {
  const shares = useAsync(() => api.listShares(conversationId), [conversationId]);
  const [query, setQuery] = useState("");
  const [level, setLevel] = useState<AccessLevel>("viewer");
  const [suggestions, setSuggestions] = useState<DirectoryUser[]>([]);
  const [error, setError] = useState<string>();

  useEffect(() => {
    const q = query.trim();
    if (!q) {
      setSuggestions([]);
      return;
    }
    const timer = window.setTimeout(() => {
      api
        .searchUsers(q)
        .then((users) => setSuggestions(users.filter((u) => u.id !== ownerId)))
        .catch(() => setSuggestions([]));
    }, 250);
    return () => window.clearTimeout(timer);
  }, [query, ownerId]);

  async function grant(user: DirectoryUser) {
    setError(undefined);
    try {
      await api.share(conversationId, user.id, level);
      setQuery("");
      await shares.reload();
    } catch (err) {
      setError((err as Error).message);
    }
  }

  const [confirmDialog, ask] = useConfirm();

  async function revoke(userId: string) {
    setError(undefined);
    try {
      await api.revokeShare(conversationId, userId);
      toast("Sharing stopped.");
      await shares.reload();
    } catch (err) {
      setError((err as Error).message);
    }
  }

  return (
    <section className="clay card">
      {confirmDialog}
      <h2 className="card-title">
        <Share2 size={19} /> Sharing
      </h2>
      <div className="row" style={{ gap: 8 }}>
        <div className="input-icon" style={{ flex: 1 }}>
          <UserPlus size={17} />
          <input
            className="input"
            placeholder="Add people…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            aria-label="Find a person to share with"
          />
        </div>
        <select className="select" style={{ width: 112 }} value={level} onChange={(e) => setLevel(e.target.value as AccessLevel)} aria-label="Access level">
          <option value="viewer">Viewer</option>
          <option value="editor">Editor</option>
        </select>
      </div>
      {suggestions.length > 0 && (
        <div className="suggestions clay-sunken">
          {suggestions.map((u) => (
            <button key={u.id} onClick={() => grant(u)}>
              <div className="avatar" style={{ width: 30, height: 30, borderRadius: 10, fontSize: 12 }}>
                {initials(u.display_name || u.username)}
              </div>
              <span>{u.display_name || u.username}</span>
              <span className="faint">@{u.username}</span>
            </button>
          ))}
        </div>
      )}
      <div style={{ marginTop: 12 }}>
        <ErrorAlert error={error ?? shares.error} />
      </div>
      <div className="stack" style={{ gap: 4, marginTop: 8 }}>
        {(shares.data ?? []).map((s) => (
          <div key={s.user_id} className="share-row">
            <div className="avatar" style={{ width: 32, height: 32, borderRadius: 11, fontSize: 12 }}>
              {initials(s.display_name || s.username)}
            </div>
            <div style={{ minWidth: 0, flex: 1, fontWeight: 800 }}>{s.display_name || s.username}</div>
            <span className={`pill ${s.level === "editor" ? "pill-violet" : ""}`}>{s.level}</span>
            <button className="btn btn-icon btn-sm btn-ghost" aria-label={`Remove ${s.username}`}
                    onClick={() => ask({
                      title: `Stop sharing with ${s.username}?`,
                      message: "They can no longer open this meeting. You can share it again later.",
                      confirmLabel: "Stop sharing",
                      onConfirm: () => revoke(s.user_id),
                    })}>
              <Trash2 size={15} />
            </button>
          </div>
        ))}
        {shares.data?.length === 0 && (
          <div className="faint" style={{ fontWeight: 700, fontSize: 13, padding: "6px 4px" }}>
            Only you{" "}(and administrators) can see this meeting.
          </div>
        )}
      </div>
    </section>
  );
}

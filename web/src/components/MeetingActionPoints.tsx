import { ListChecks } from "lucide-react";
import { useMemo, useState } from "react";

import * as api from "../api/endpoints";
import type { ActionPoint } from "../api/types";
import { useAsync } from "../lib/useAsync";
import { ActionCard } from "./ActionCard";
import { ErrorAlert } from "./ui";

/** This meeting's action points on its page (plan 14.4), with the board's controls:
 *  your status, Accept / Change for your deadlines, Confirm / Reject proposals. */
export function MeetingActionPoints({ conversationId }: { conversationId: string }) {
  const list = useAsync(() => api.listActionPoints({ conversation_id: conversationId }), [conversationId]);
  const [points, setPoints] = useState<Record<string, ActionPoint>>({});
  const [error, setError] = useState<string>();
  const shown = useMemo(() => (list.data ?? []).map((p) => points[p.id] ?? p), [list.data, points]);

  async function act(run: () => Promise<ActionPoint>) {
    setError(undefined);
    try {
      const updated = await run();
      setPoints((prev) => ({ ...prev, [updated.id]: updated }));
    } catch (err) {
      setError((err as Error).message);
    }
  }

  if (!list.error && (!list.data || list.data.length === 0)) return null; // loading, or none
  return (
    <section className="clay card rise" aria-label="Action points">
      <h2 className="card-title">
        <ListChecks size={20} /> Action points
        {shown.length > 0 && <span className="pill">{shown.length}</span>}
      </h2>
      <ErrorAlert error={error ?? list.error} />
      <div className="stack" style={{ gap: 12 }}>
        {shown.map((p) => <ActionCard key={p.id} point={p} act={act} showOrigin={false} />)}
      </div>
    </section>
  );
}

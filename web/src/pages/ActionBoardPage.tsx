import {  } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import * as api from "../api/endpoints";
import type { ActionPoint, ActionStatus } from "../api/types";
import { ActionCard, STATUS_LABEL } from "../components/ActionCard";
import { Empty, ErrorAlert, Loading } from "../components/ui";
import { useAsync } from "../lib/useAsync";
import { usePageTitle } from "../lib/title";
import { toast, toastError } from "../lib/toast";
import { ActionsArt } from "../components/Art";

type View = "mine" | "all" | "meeting";

const FILTERS: (ActionStatus | "all")[] = ["all", "open", "in_progress", "blocked", "overdue", "done"];



export function ActionBoardPage() {
  usePageTitle("Action points");
  const [view, setViewState] = useState<View>("mine");
  const chosen = useRef(false);
  const setView = (v: View) => {
    chosen.current = true;
    setViewState(v);
  };
  // Opens on the view chosen in My Smriti's preferences (plan 14.8), until one is clicked.
  useEffect(() => {
    api.getMyPreferences().then(
      (p) => {
        if (!chosen.current && ["mine", "all", "meeting"].includes(p.action_board_view)) setViewState(p.action_board_view);
      },
      () => undefined,
    );
  }, []);
  const [status, setStatus] = useState<ActionStatus | "all">("all");
  const list = useAsync(
    () => api.listActionPoints({ mine: view === "mine", action_status: status === "all" ? undefined : status }),
    [view, status],
  );
  const [points, setPoints] = useState<Record<string, ActionPoint>>({});
  const [error, setError] = useState<string>();

  // Rows replaced by the API's answer after an action (keeps the list's order).
  const shown = useMemo(() => (list.data ?? []).map((p) => points[p.id] ?? p), [list.data, points]);
  const groups = useMemo(() => {
    const map = new Map<string, ActionPoint[]>();
    shown.forEach((p) => {
      const key = p.origin_conversation_title ?? p.origin_conversation_id;
      map.set(key, [...(map.get(key) ?? []), p]);
    });
    return [...map.entries()];
  }, [shown]);

  async function act(run: () => Promise<ActionPoint>) {
    setError(undefined);
    try {
      const updated = await run();
      setPoints((prev) => ({ ...prev, [updated.id]: updated }));
      toast("Saved.");
    } catch (err) {
      setError((err as Error).message);
      toastError(err, "Couldn't save");
    }
  }

  return (
    <>
      <header className="page-head">
        <div>
          <h1 className="page-title">Action points</h1>
          <p className="page-sub">
            Tasks from your meetings, each with the moment it was said. Deadlines show where they came from;
            only stated or accepted ones can become overdue.
          </p>
        </div>
      </header>

      <div className="row" style={{ flexWrap: "wrap", gap: 12, marginBottom: 18 }}>
        <div className="chips clay-sunken" role="group" aria-label="View">
          {(["mine", "all", "meeting"] as View[]).map((v) => (
            <button key={v} type="button" className={`chip${view === v ? " active" : ""}`} aria-pressed={view === v}
                    onClick={() => setView(v)}>
              {v === "mine" ? "Mine" : v === "all" ? "All I can see" : "By meeting"}
            </button>
          ))}
        </div>
        <div className="chips clay-sunken" role="group" aria-label="Status">
          {FILTERS.map((s) => (
            <button key={s} type="button" className={`chip${status === s ? " active" : ""}`} aria-pressed={status === s}
                    onClick={() => setStatus(s)}>
              {s === "all" ? "Any status" : STATUS_LABEL[s]}
            </button>
          ))}
        </div>
      </div>

      <ErrorAlert error={error ?? list.error} />
      {list.loading && !list.data && <Loading label="Loading action points" />}
      {list.data?.length === 0 && (
        <div className="clay">
          <Empty art={<ActionsArt />} title="No action points here">
            They appear after a meeting is processed, with the lines they come from.
          </Empty>
        </div>
      )}

      {view === "meeting" ? (
        groups.map(([title, items]) => (
          <section key={title} className="stack" style={{ gap: 12, marginBottom: 22 }}>
            <h2 className="card-title">{title}</h2>
            {items.map((p) => <ActionCard key={p.id} point={p} act={act} />)}
          </section>
        ))
      ) : (
        <div className="stack" style={{ gap: 12 }}>
          {shown.map((p) => <ActionCard key={p.id} point={p} act={act} />)}
        </div>
      )}
    </>
  );
}

export { deadlineLabel } from "../components/ActionCard";

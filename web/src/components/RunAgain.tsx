import { Columns2, GitBranch, Loader2, RotateCcw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import * as api from "../api/endpoints";
import type { CarryItem, Comparison, PendingRun, RunOptions, TranscriptVersion } from "../api/endpoints";
import { formatDateTime, formatTimestamp } from "../lib/format";
import { toast } from "../lib/toast";
import { ErrorAlert, Modal } from "./ui";

/** Plan 10.62, Run again: transcribe a meeting again with a chosen model as a new
 *  version; the current transcript stays until a person compares and chooses. */

export function expectedTime(seconds: number | null): string {
  if (seconds == null) return "time not known yet";
  if (seconds < 90) return "about a minute";
  const minutes = Math.round(seconds / 60);
  if (minutes < 90) return `about ${minutes} minutes`;
  return `about ${Math.round(minutes / 6) / 10} hours`;
}

export function RunAgainButton({ conversationId, onQueued }: { conversationId: string; onQueued: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button className="btn btn-sm" type="button" onClick={() => setOpen(true)}>
        <RotateCcw size={15} /> Run again
      </button>
      {open && (
        <RunAgainDialog
          conversationId={conversationId}
          onClose={() => setOpen(false)}
          onQueued={() => {
            setOpen(false);
            onQueued();
          }}
        />
      )}
    </>
  );
}

export function RunAgainDialog({
  conversationId,
  onClose,
  onQueued,
}: {
  conversationId: string;
  onClose: () => void;
  onQueued: () => void;
}) {
  const [options, setOptions] = useState<RunOptions>();
  const [model, setModel] = useState("");
  const [error, setError] = useState<Error>();
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    api
      .runOptions(conversationId)
      .then((o) => {
        if (!live) return;
        setOptions(o);
        const first = o.models.find((m) => m.available && m.default) ?? o.models.find((m) => m.available);
        setModel(first?.provider ?? "");
      })
      .catch((err: Error) => live && setError(err));
    return () => {
      live = false;
    };
  }, [conversationId]);

  const picked = options?.models.find((m) => m.provider === model);

  async function run() {
    if (!picked) return;
    setBusy(true);
    setError(undefined);
    try {
      await api.requestRun(conversationId, picked.provider);
      toast(`Transcribing again with ${picked.label}. The new version waits for you to compare it.`);
      onQueued();
    } catch (err) {
      setError(err as Error);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title="Transcribe again" onClose={onClose}>
      <div className="stack" style={{ gap: 16 }}>
        {!options && !error && <Loader2 size={18} className="spin" aria-label="Loading models" />}
        {options && (
          <>
            {options.blocked && <p className="danger-text" style={{ margin: 0 }}>{options.blocked}</p>}
            <fieldset className="ra-models">
              <legend style={{ fontWeight: 700, marginBottom: 6 }}>Model</legend>
              {options.models.map((m) => (
                <label key={m.provider} className="ra-model" data-disabled={!m.available}>
                  <input
                    type="radio"
                    name="run-again-model"
                    value={m.provider}
                    checked={model === m.provider}
                    disabled={!m.available}
                    onChange={() => setModel(m.provider)}
                  />
                  <span className="ra-model-text">
                    <strong>
                      {m.label}
                      {m.default ? " (default)" : ""}
                      {m.cloud ? " – cloud, dev only" : ""}
                    </strong>
                    <span className="faint" style={{ fontSize: 13 }}>
                      {m.available ? `Expected: ${expectedTime(m.expected_seconds)}` : `Unavailable: ${m.reason ?? "not available now"}`}
                    </span>
                  </span>
                </label>
              ))}
            </fieldset>
            <div>
              <strong>What happens</strong>
              <ul style={{ margin: "6px 0 0", paddingLeft: 20 }}>
                {options.downstream.map((d) => (
                  <li key={d}>{d}</li>
                ))}
              </ul>
            </div>
          </>
        )}
        <ErrorAlert error={error} />
        <div className="row" style={{ justifyContent: "flex-end", gap: 10, flexWrap: "wrap" }}>
          <button type="button" className="btn" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => void run()}
            disabled={busy || !picked?.available || !!options?.blocked}
          >
            {busy && <Loader2 size={15} className="spin" />} Transcribe again{picked ? ` with ${picked.label}` : ""}
          </button>
        </div>
      </div>
    </Modal>
  );
}

const RUN_STATE: Record<PendingRun["state"], string> = {
  queued: "Queued",
  running: "Transcribing",
  waiting: "Waiting for the Indic worker",
  failed: "Failed",
  cancelled: "Cancelled",
};

/** Every transcript version of a meeting (owner and editors): compare one with the
 *  current version, or make it current, carrying line corrections over. */
export function TranscriptVersions({
  conversationId,
  refreshKey,
  onChosen,
}: {
  conversationId: string;
  refreshKey?: unknown;
  onChosen: () => void;
}) {
  const [data, setData] = useState<{ versions: TranscriptVersion[]; pending: PendingRun[] }>();
  const [error, setError] = useState<Error>();
  const [comparing, setComparing] = useState<TranscriptVersion>();
  const [choosing, setChoosing] = useState<TranscriptVersion>();

  const load = useCallback(() => {
    api
      .transcriptVersions(conversationId)
      .then(setData)
      .catch((err: Error) => setError(err));
  }, [conversationId]);

  useEffect(load, [load, refreshKey]);

  // Poll while a run is on its way or a version is being prepared.
  const working = !!data && (data.pending.some((p) => ["queued", "running", "waiting"].includes(p.state)) ||
    data.versions.some((v) => v.state === "preparing"));
  useEffect(() => {
    if (!working) return;
    const t = window.setInterval(load, 15000);
    return () => window.clearInterval(t);
  }, [working, load]);

  if (error) return <ErrorAlert error={error} />;
  if (!data || (data.versions.length < 2 && data.pending.length === 0)) return null;
  const current = data.versions.find((v) => v.current);

  return (
    <section className="clay card" aria-label="Transcript versions">
      <h2 className="card-title">
        <GitBranch size={18} /> Transcript versions
      </h2>
      <ul className="ra-list">
        {data.pending.map((p) => (
          <li key={p.run_id} className="ra-version">
            <div className="ra-version-head">
              <strong>{p.model_label}</strong>
              <span className={`pill ${p.state === "failed" ? "pill-danger" : "pill-sky"}`}>{RUN_STATE[p.state]}</span>
            </div>
            <span className="faint" style={{ fontSize: 13 }}>
              Asked {formatDateTime(p.requested_at)}
              {p.requested_by ? ` by ${p.requested_by}` : ""}
              {p.error ? ` · ${p.error}` : ""}
            </span>
          </li>
        ))}
        {data.versions.map((v) => (
          <li key={v.raw_id} className="ra-version">
            <div className="ra-version-head">
              <strong>{v.model_label}</strong>
              {v.current && <span className="pill pill-mint">Current</span>}
              {v.state === "preparing" && <span className="pill pill-sky">Separating speakers</span>}
              {v.fallback_reason && <span className="pill pill-sun">Fallback</span>}
            </div>
            <span className="faint" style={{ fontSize: 13 }}>
              {formatDateTime(v.created_at)}
              {v.requested_by ? ` · asked by ${v.requested_by}` : ""} · {v.lines} lines · {v.speakers} speakers
              {v.corrections ? ` · ${v.corrections} corrected` : ""}
              {v.has_summary ? " · summarized" : ""}
            </span>
            {!v.current && v.state === "ready" && current && (
              <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
                <button className="btn btn-sm" type="button" onClick={() => setComparing(v)}>
                  <Columns2 size={14} /> Compare with current
                </button>
                <button className="btn btn-sm btn-primary" type="button" onClick={() => setChoosing(v)}>
                  Use this version
                </button>
              </div>
            )}
          </li>
        ))}
      </ul>
      {comparing && current && (
        <CompareDialog
          conversationId={conversationId}
          current={current}
          other={comparing}
          onClose={() => setComparing(undefined)}
          onChoose={() => {
            setChoosing(comparing);
            setComparing(undefined);
          }}
        />
      )}
      {choosing && (
        <ChooseDialog
          conversationId={conversationId}
          version={choosing}
          onClose={() => setChoosing(undefined)}
          onChosen={() => {
            setChoosing(undefined);
            load();
            onChosen();
          }}
        />
      )}
    </section>
  );
}

function Lines({ lines }: { lines: Comparison["rows"][number]["a"] }) {
  if (!lines.length) return <span className="faint">–</span>;
  return (
    <>
      {lines.map((l) => (
        <div key={l.segment_id}>
          {l.speaker && <div className="ra-speaker">{l.speaker}</div>}
          {l.text}
        </div>
      ))}
    </>
  );
}

export function CompareDialog({
  conversationId,
  current,
  other,
  onClose,
  onChoose,
}: {
  conversationId: string;
  current: TranscriptVersion;
  other: TranscriptVersion;
  onClose: () => void;
  onChoose: () => void;
}) {
  const [cmp, setCmp] = useState<Comparison>();
  const [error, setError] = useState<Error>();
  const [onlyDiff, setOnlyDiff] = useState(true);

  useEffect(() => {
    api
      .compareVersions(conversationId, current.transcript_id, other.transcript_id)
      .then(setCmp)
      .catch((err: Error) => setError(err));
  }, [conversationId, current.transcript_id, other.transcript_id]);

  const rows = cmp ? (onlyDiff ? cmp.rows.filter((r) => r.similarity < 100) : cmp.rows) : [];

  return (
    <Modal title={`${current.model_label} (current) and ${other.model_label}`} onClose={onClose} wide>
      <div className="stack" style={{ gap: 12 }}>
        {!cmp && !error && <Loader2 size={18} className="spin" aria-label="Loading the comparison" />}
        <ErrorAlert error={error} />
        {cmp && (
          <>
            <div className="row" style={{ gap: 12, flexWrap: "wrap" }}>
              <span>
                {cmp.similarity}% alike · {cmp.differing} of {cmp.rows.length} moments differ
              </span>
              <span className="spacer" />
              <label className="row" style={{ gap: 6 }}>
                <input type="checkbox" checked={onlyDiff} onChange={(e) => setOnlyDiff(e.target.checked)} />
                Only moments that differ
              </label>
              <button className="btn btn-sm btn-primary" type="button" onClick={onChoose}>
                Use {other.model_label}
              </button>
            </div>
            <div className="ra-compare" role="table" aria-label="Versions side by side">
              <div className="ra-compare-head ra-compare-time" role="columnheader">
                Time
              </div>
              <div className="ra-compare-head" role="columnheader">
                {current.model_label} (current)
              </div>
              <div className="ra-compare-head" role="columnheader">
                {other.model_label}
              </div>
              {rows.map((r) => (
                <div key={`${r.start_ms}-${r.end_ms}`} style={{ display: "contents" }} role="row">
                  <div className="ra-compare-time" role="cell">
                    {formatTimestamp(r.start_ms)}
                  </div>
                  <div className={r.similarity < 100 ? "ra-differs" : ""} role="cell">
                    <Lines lines={r.a} />
                  </div>
                  <div className={r.similarity < 100 ? "ra-differs" : ""} role="cell">
                    <Lines lines={r.b} />
                  </div>
                </div>
              ))}
            </div>
            {!rows.length && <p className="faint">No differences.</p>}
          </>
        )}
      </div>
    </Modal>
  );
}

export function ChooseDialog({
  conversationId,
  version,
  onClose,
  onChosen,
}: {
  conversationId: string;
  version: TranscriptVersion;
  onClose: () => void;
  onChosen: () => void;
}) {
  const [items, setItems] = useState<CarryItem[]>();
  const [carry, setCarry] = useState<Set<string>>(new Set());
  const [error, setError] = useState<Error>();
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api
      .carryOver(conversationId, version.transcript_id)
      .then((list) => {
        setItems(list);
        setCarry(new Set(list.filter((i) => i.target_segment_id).map((i) => i.segment_id)));
      })
      .catch((err: Error) => setError(err));
  }, [conversationId, version.transcript_id]);

  async function choose() {
    setBusy(true);
    setError(undefined);
    try {
      const done = await api.chooseVersion(conversationId, version.transcript_id, [...carry]);
      toast(
        `${version.model_label} is now the current transcript` +
          (done.carried ? `; ${done.carried} correction${done.carried === 1 ? "" : "s"} carried over.` : "."),
      );
      onChosen();
    } catch (err) {
      setError(err as Error);
    } finally {
      setBusy(false);
    }
  }

  function toggle(id: string, on: boolean) {
    const next = new Set(carry);
    if (on) next.add(id);
    else next.delete(id);
    setCarry(next);
  }

  return (
    <Modal title={`Use ${version.model_label}?`} onClose={onClose}>
      <div className="stack" style={{ gap: 14 }}>
        <p style={{ margin: 0 }}>
          It becomes the transcript everyone sees. Its summary, search and speaker suggestions follow; the other
          versions are kept and you can switch back. Action points stay as they are.
        </p>
        {!items && !error && <Loader2 size={18} className="spin" aria-label="Loading your corrections" />}
        {items && items.length > 0 && (
          <div className="stack" style={{ gap: 8 }}>
            <strong>Your corrections</strong>
            <ul className="ra-carry">
              {items.map((i) => (
                <li key={i.segment_id}>
                  <input
                    type="checkbox"
                    aria-label={`Carry over the correction at ${formatTimestamp(i.start_ms)}`}
                    checked={carry.has(i.segment_id)}
                    disabled={!i.target_segment_id}
                    onChange={(e) => toggle(i.segment_id, e.target.checked)}
                  />
                  <div className="stack" style={{ gap: 2, minWidth: 0 }}>
                    <span className="faint" style={{ fontSize: 13 }}>
                      {formatTimestamp(i.start_ms)}
                    </span>
                    <span>{i.corrected}</span>
                    {i.target_segment_id ? (
                      <span className="faint" style={{ fontSize: 13 }}>
                        {version.model_label} heard: {i.target_text}
                      </span>
                    ) : (
                      <span className="faint" style={{ fontSize: 13 }}>
                        Not carried: {i.reason}
                      </span>
                    )}
                  </div>
                </li>
              ))}
            </ul>
            <span className="faint" style={{ fontSize: 13 }}>
              Confirmed speaker names stay with the same voices.
            </span>
          </div>
        )}
        <ErrorAlert error={error} />
        <div className="row" style={{ justifyContent: "flex-end", gap: 10, flexWrap: "wrap" }}>
          <button type="button" className="btn" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button type="button" className="btn btn-primary" onClick={() => void choose()} disabled={busy || !items}>
            {busy && <Loader2 size={15} className="spin" />} Use this version
            {carry.size ? ` and carry ${carry.size}` : ""}
          </button>
        </div>
      </div>
    </Modal>
  );
}

import { Languages, Loader2 } from "lucide-react";
import { useState } from "react";
import type { TranscriptScripts, TranscriptView } from "../api/types";

const LABELS: Record<TranscriptView, string> = {
  roman: "Roman script",
  original: "Original (Devanagari)",
  english: "English translation",
};

/**
 * The transcript's script views (plan 10.29). Roman script is the default; the
 * original is one click away; the English view is a machine translation made only
 * when someone asks for it. The choice is remembered per person and meeting.
 */
export function ScriptViewToggle({
  view,
  scripts,
  onChoose,
  onTranslate,
}: {
  view: TranscriptView;
  scripts?: TranscriptScripts;
  onChoose: (view: TranscriptView) => void;
  onTranslate: () => Promise<void>;
}) {
  const [asking, setAsking] = useState(false);
  const translation = scripts?.translation ?? "none";
  const translating = asking || translation === "waiting" || translation === "running";
  const englishReady = translation === "ready" || (scripts?.english.lines ?? 0) > 0;

  return (
    <div className="chips" role="group" aria-label="Transcript view" style={{ marginBottom: 12 }}>
      {(["roman", "original"] as const).map((v) => (
        <button key={v} type="button" className={`chip${view === v ? " active" : ""}`} aria-pressed={view === v}
                onClick={() => onChoose(v)}>
          {LABELS[v]}
        </button>
      ))}
      {englishReady ? (
        <button type="button" className={`chip${view === "english" ? " active" : ""}`} aria-pressed={view === "english"}
                onClick={() => onChoose("english")}>
          <Languages size={13} style={{ verticalAlign: "-2px" }} /> {LABELS.english}
        </button>
      ) : (
        <button type="button" className="chip" disabled={translating}
                onClick={async () => {
                  setAsking(true);
                  try {
                    await onTranslate();
                  } finally {
                    setAsking(false);
                  }
                }}>
          {translating ? (
            <><Loader2 size={13} className="spin" style={{ verticalAlign: "-2px" }} /> Translating…</>
          ) : (
            <><Languages size={13} style={{ verticalAlign: "-2px" }} /> {translation === "failed" ? "Translate to English again" : "Translate to English"}</>
          )}
        </button>
      )}
      {view === "english" && (
        <span className="pill pill-sun" title="Made by AI from the transcript. The original words are one click away.">
          Machine translation
        </span>
      )}
    </div>
  );
}

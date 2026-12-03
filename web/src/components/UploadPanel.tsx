import { CheckCircle2, CloudUpload, Mic, MonitorSpeaker, Wand2 } from "lucide-react";
import { useRef, useState, type DragEvent } from "react";

import * as api from "../api/endpoints";
import type { Conversation, Track, TrackSource } from "../api/types";
import { ACCEPTED_AUDIO, asAudioFile } from "../lib/audio";
import { formatBytes } from "../lib/format";
import { SOURCE_LABEL, requiredSources } from "../lib/status";
import { ErrorAlert } from "./ui";

interface Props {
  conversation: Conversation;
  /** The tracks of the part being added (the first recording: part 0). */
  tracks: Track[];
  onChange: () => Promise<void>;
  /** Audio added to a finished meeting (plan 10.22): one track is enough. */
  adding?: boolean;
}

/** Add the meeting's audio tracks, then close the recording to start transcription. */
export function UploadPanel({ conversation, tracks, onChange, adding = false }: Props) {
  const [error, setError] = useState<string>();
  const [completing, setCompleting] = useState(false);
  const needed = requiredSources(conversation.meeting_type);
  const have = new Set(tracks.map((t) => t.source));
  const ready = adding ? have.size > 0 : needed.every((s) => have.has(s));

  async function complete() {
    setCompleting(true);
    setError(undefined);
    try {
      await api.completeRecording(conversation.id);
      await onChange();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setCompleting(false);
    }
  }

  return (
    <section className="clay card rise">
      <h2 className="card-title">
        <CloudUpload size={20} /> {adding ? "Upload more audio" : "Add the meeting audio"}
      </h2>
      <p className="muted" style={{ margin: "-6px 0 18px", fontWeight: 650 }}>
        {conversation.meeting_type === "online"
          ? "Online meetings have two tracks: your microphone and the system audio (everyone else)."
          : "In-room meetings have one microphone track."}{" "}
        {adding && "It is added after what was already recorded; one track is enough. "}
        Uploaded audio is stored as the original and never altered.
      </p>
      <div className="stack">
        {needed.map((source) => {
          const track = tracks.find((t) => t.source === source);
          return track ? (
            <div key={source} className="row clay-sunken" style={{ padding: "14px 18px" }}>
              <CheckCircle2 size={20} color="var(--mint)" />
              <div style={{ fontWeight: 800 }}>{SOURCE_LABEL[source]}</div>
              <div className="faint" style={{ fontSize: 13, fontWeight: 700 }}>
                {track.original_filename} · {formatBytes(track.size_bytes)}
              </div>
            </div>
          ) : (
            <DropZone key={source} conversationId={conversation.id} source={source} onUploaded={onChange} onError={setError} />
          );
        })}
        <ErrorAlert error={error} />
        <button className="btn btn-primary" disabled={!ready || completing} onClick={complete} style={{ minHeight: 50 }}>
          <Wand2 size={18} /> {completing ? "Starting…" : adding ? "Add it to the meeting" : "Finish and transcribe"}
        </button>
      </div>
    </section>
  );
}

function DropZone({
  conversationId,
  source,
  onUploaded,
  onError,
}: {
  conversationId: string;
  source: TrackSource;
  onUploaded: () => Promise<void>;
  onError: (message: string | undefined) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [progress, setProgress] = useState<number | null>(null);

  async function send(original: File | undefined) {
    if (!original) return;
    const file = asAudioFile(original);
    if (!file) {
      onError(`"${original.name}" is not a supported audio file (wav, flac, ogg, opus, webm, mp3, m4a).`);
      return;
    }
    onError(undefined);
    setProgress(0);
    try {
      await api.uploadTrack(conversationId, source, file, setProgress);
      await onUploaded();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setProgress(null);
    }
  }

  function drop(event: DragEvent) {
    event.preventDefault();
    setOver(false);
    void send(event.dataTransfer.files[0]);
  }

  return (
    <div
      className={`dropzone ${over ? "over" : ""}`}
      role="button"
      tabIndex={0}
      onClick={() => progress === null && input.current?.click()}
      onKeyDown={(e) => e.key === "Enter" && input.current?.click()}
      onDragOver={(e) => {
        e.preventDefault();
        setOver(true);
      }}
      onDragLeave={() => setOver(false)}
      onDrop={drop}
    >
      <div className={`orb ${source === "system" ? "orb-sky" : "orb-coral"}`} style={{ width: 42, height: 42, borderRadius: 15 }}>
        {source === "system" ? <MonitorSpeaker size={20} /> : <Mic size={20} />}
      </div>
      <div style={{ color: "var(--text)", fontWeight: 850 }}>{SOURCE_LABEL[source]} track</div>
      {progress === null ? (
        <div style={{ fontSize: 13 }}>Drop an audio file here, or click to choose</div>
      ) : (
        <div style={{ width: "100%", maxWidth: 260 }}>
          <div className="progress">
            <div className="progress-fill" style={{ width: `${Math.round(progress * 100)}%` }} />
          </div>
          <div style={{ fontSize: 13, marginTop: 6 }}>Uploading… {Math.round(progress * 100)}%</div>
        </div>
      )}
      <input
        ref={input}
        type="file"
        accept={ACCEPTED_AUDIO}
        hidden
        onChange={(e) => {
          void send(e.target.files?.[0]);
          e.target.value = "";
        }}
      />
    </div>
  );
}

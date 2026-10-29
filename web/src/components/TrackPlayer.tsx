import { Download, Mic, MonitorSpeaker, Pause, Play } from "lucide-react";
import { useEffect, useState, type MouseEvent, type RefCallback } from "react";

import type { Track } from "../api/types";
import { formatBytes, formatTimestamp } from "../lib/format";
import { SOURCE_LABEL } from "../lib/status";

interface Props {
  track: Track;
  url: string | undefined;
  loading: boolean;
  onLoad: () => void;
  audioRef: RefCallback<HTMLAudioElement>;
  audio: HTMLAudioElement | null;
}

export function TrackPlayer({ track, url, loading, onLoad, audioRef, audio }: Props) {
  const [playing, setPlaying] = useState(false);
  const [time, setTime] = useState(0);
  const [duration, setDuration] = useState(0);

  useEffect(() => {
    if (!audio) return;
    const sync = () => {
      setPlaying(!audio.paused);
      setTime(audio.currentTime);
      setDuration(Number.isFinite(audio.duration) ? audio.duration : 0);
    };
    const events = ["play", "pause", "timeupdate", "loadedmetadata", "ended"];
    events.forEach((e) => audio.addEventListener(e, sync));
    return () => events.forEach((e) => audio.removeEventListener(e, sync));
  }, [audio]);

  function toggle() {
    if (!url) return onLoad();
    if (!audio) return;
    if (audio.paused) void audio.play();
    else audio.pause();
  }

  function seek(event: MouseEvent<HTMLDivElement>) {
    if (!audio || !duration) return;
    const box = event.currentTarget.getBoundingClientRect();
    audio.currentTime = ((event.clientX - box.left) / box.width) * duration;
  }

  const system = track.source === "system";
  return (
    <div className="track clay-sunken">
      <div className="row">
        <div className={`orb ${system ? "orb-sky" : "orb-coral"}`} style={{ width: 38, height: 38, borderRadius: 13 }}>
          {system ? <MonitorSpeaker size={18} /> : <Mic size={18} />}
        </div>
        <div style={{ minWidth: 0, flex: 1 }}>
          <div style={{ fontWeight: 850 }}>{SOURCE_LABEL[track.source]}</div>
          <div className="faint" style={{ fontSize: 12, fontWeight: 750 }}>
            {formatBytes(track.size_bytes)} · {track.content_type.replace("audio/", "")}
          </div>
        </div>
        {url && (
          <a className="btn btn-icon btn-sm btn-ghost" href={url} download={track.original_filename ?? `${track.source}`} aria-label="Download audio">
            <Download size={16} />
          </a>
        )}
      </div>
      <div className="player">
        <button className="btn btn-icon btn-sm btn-primary" onClick={toggle} aria-label={playing ? "Pause" : "Play"} disabled={loading}>
          {loading ? <span className="spinner" style={{ width: 16, height: 16, borderWidth: 2 }} /> : playing ? <Pause size={17} fill="currentColor" /> : <Play size={17} fill="currentColor" style={{ marginLeft: 2 }} />}
        </button>
        <div className="progress" onClick={seek} role="presentation">
          <div className="progress-fill" style={{ width: duration ? `${(time / duration) * 100}%` : "0%" }} />
        </div>
        <span className="mono faint" style={{ minWidth: 76, textAlign: "right" }}>
          {formatTimestamp(time * 1000)}
          {duration ? ` / ${formatTimestamp(duration * 1000)}` : ""}
        </span>
      </div>
      {url && <audio ref={audioRef} src={url} preload="metadata" />}
    </div>
  );
}

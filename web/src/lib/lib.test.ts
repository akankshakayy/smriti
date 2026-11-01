import { audioMime } from "./audio";
import { formatBytes, formatTimestamp, initials } from "./format";
import { splitMatches } from "./highlight";
import { pipelineStatus, requiredSources } from "./status";

describe("formatTimestamp", () => {
  it("formats minutes and hours", () => {
    expect(formatTimestamp(0)).toBe("0:00");
    expect(formatTimestamp(83_400)).toBe("1:23");
    expect(formatTimestamp(3_723_000)).toBe("1:02:03");
  });
});

describe("formatBytes / initials", () => {
  it("formats sizes", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(30 * 1024 * 1024)).toBe("30 MB");
    expect(formatBytes(1.5 * 1024 * 1024)).toBe("1.5 MB");
  });
  it("takes first and last initials", () => {
    expect(initials("Akanksha Kashyap")).toBe("AK");
    expect(initials("ada")).toBe("A");
    expect(initials("  ")).toBe("?");
  });
});

describe("splitMatches", () => {
  it("marks case-insensitive matches", () => {
    expect(splitMatches("Budget is the BUDGET", "budget")).toEqual([
      { text: "Budget", match: true },
      { text: " is the ", match: false },
      { text: "BUDGET", match: true },
    ]);
  });
  it("treats regex characters literally", () => {
    expect(splitMatches("cost (approx) 12", "(approx)")).toEqual([
      { text: "cost ", match: false },
      { text: "(approx)", match: true },
      { text: " 12", match: false },
    ]);
  });
  it("matches Devanagari", () => {
    expect(splitMatches("बजट फाइनल है", "बजट")[0]).toEqual({ text: "बजट", match: true });
  });
});

describe("pipeline status", () => {
  it("follows the recording through the pipeline", () => {
    const closed = "2026-10-29T10:00:00Z";
    const c = { recording_completed_at: closed, has_transcript: true, has_speakers: true, has_summary: false };
    expect(pipelineStatus({ ...c, recording_completed_at: null, has_transcript: false, has_speakers: false })).toBe("awaiting_audio");
    expect(pipelineStatus({ ...c, has_transcript: false, has_speakers: false })).toBe("transcribing");
    expect(pipelineStatus({ ...c, has_speakers: false })).toBe("finding_speakers");
    expect(pipelineStatus(c)).toBe("summarizing");
    expect(pipelineStatus({ ...c, has_summary: true })).toBe("summarized");
  });
  it("knows which tracks each meeting type needs", () => {
    expect(requiredSources("online")).toEqual(["mic", "system"]);
    expect(requiredSources("in_room")).toEqual(["mic"]);
  });
});

describe("audioMime", () => {
  it("relabels audio-only mp4/webm and fills in missing types", () => {
    expect(audioMime({ name: "Voice 261023.m4a.mp4", type: "video/mp4" })).toBe("audio/mp4");
    expect(audioMime({ name: "call.webm", type: "video/webm" })).toBe("audio/webm");
    expect(audioMime({ name: "a.wav", type: "audio/x-wav" })).toBe("audio/wav");
    expect(audioMime({ name: "a.flac", type: "" })).toBe("audio/flac");
  });
  it("rejects what the backend would refuse", () => {
    expect(audioMime({ name: "notes.txt", type: "text/plain" })).toBeNull();
  });
});

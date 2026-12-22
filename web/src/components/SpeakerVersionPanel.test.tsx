import { describe, expect, it } from "vitest";
import { matchingName, type SpeakerVersionView } from "../api/speakerVersions";
import { talkTime } from "./SpeakerVersionPanel";

const version = (summary: SpeakerVersionView["summary"]): SpeakerVersionView => ({
  id: "v",
  model: "pyannote/speaker-diarization-community-1",
  status: "ready",
  target_speakers: 19,
  created_at: "2026-12-10T10:00:00Z",
  finished_at: null,
  error: null,
  summary,
  voices: [],
});

describe("matchingName (10.59)", () => {
  it("names the production matching when no method is recorded", () => {
    expect(matchingName(version({}))).toBe("production matching");
  });

  it("describes another way of matching in words", () => {
    expect(
      matchingName(version({ method: { name: "wespeaker_en_voxceleb_resnet34_LM|enrollment|asnorm|wpe" } })),
    ).toBe("resnet34 · enrollment voiceprints · normalized scores (AS-norm) · dereverberated");
    expect(matchingName(version({ method: { name: "wespeaker_en_voxceleb_CAM++_LM|room_other|raw|none" } }))).toBe(
      "CAM++ · in-room speech from other meetings · plain scores",
    );
  });

  it("formats talk time", () => {
    expect(talkTime(65)).toBe("1 min 5 s");
  });
});

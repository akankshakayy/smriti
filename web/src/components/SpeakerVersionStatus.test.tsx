import { render, screen } from "@testing-library/react";
import type { SpeakerVersionView } from "../api/speakerVersions";
import { SpeakerVersionStatus } from "./SpeakerVersionStatus";

const START = new Date("2026-12-29T07:46:00Z").getTime();
const version = (over: Partial<SpeakerVersionView>): SpeakerVersionView => ({
  id: "v", model: "pyannote/speaker-diarization-community-1", status: "separating", target_speakers: null,
  created_at: "2026-12-29T07:40:00Z", started_at: "2026-12-29T07:46:00Z", expected_at: "2026-12-29T09:16:00Z",
  finished_at: null, error: null, summary: {}, voices: [], ...over,
});  // prettier-ignore

function show(over: Partial<SpeakerVersionView>, minutes: number, showing = false) {
  const now = START + minutes * 60_000;
  return render(<SpeakerVersionStatus version={version(over)} showing={showing} onShow={() => {}} onRetry={() => {}} now={now} />);
}

describe("speaker version status (10.71)", () => {
  it("says when it started and about how long is left", () => {
    show({}, 30);
    expect(screen.getByRole("status")).toHaveTextContent(/Separating speakers… started .*about 1 h left/);
  });
  it("does not promise a time it has passed", () => {
    show({}, 200);
    expect(screen.getByRole("status")).toHaveTextContent("taking longer than expected");
  });
  it("announces the new version, until it is open", () => {
    const ready = { status: "ready" as const, finished_at: "2026-12-29T09:10:00Z" };
    const { unmount } = show(ready, 90);
    expect(screen.getByText("New version ready")).toBeInTheDocument();
    unmount();
    show(ready, 90, true);
    expect(screen.queryByText("New version ready")).toBeNull();
  });
  it("offers Retry when it failed", () => {
    show({ status: "failed" }, 90);
    expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled();
  });
});

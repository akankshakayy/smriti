import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Conversation, Track } from "../api/types";
import { ContinueRecording } from "./ContinueRecording";

const FINISHED = {
  id: "c1", title: "Synthetic", owner_id: "u1", meeting_type: "online", created_at: "2026-12-03T10:00:00Z",
  recording_completed_at: "2026-12-03T10:30:00Z", recording_parts: 1,
} as unknown as Conversation;  // prettier-ignore
const MIC0 = { id: "t1", source: "mic", part: 0, size_bytes: 10, content_type: "audio/wav" } as unknown as Track;

function stubFetch(reply: unknown) {
  const calls: string[] = [];
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
    calls.push(String(input));
    return Promise.resolve(new Response(JSON.stringify(reply), { status: 200 }));
  }));  // prettier-ignore
  return calls;
}

describe("ContinueRecording", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("lets the owner continue a finished recording", async () => {
    const calls = stubFetch({ conversation_id: "c1", recording_parts: 2, part: 1 });
    const onChange = vi.fn();
    render(<ContinueRecording conversation={FINISHED} tracks={[MIC0]} isOwner canEdit onChange={onChange} />);
    await userEvent.click(screen.getByRole("button", { name: /Continue recording or add audio/ }));
    expect(calls.some((u) => u.endsWith("/conversations/c1/recording/continue"))).toBe(true);
    expect(onChange).toHaveBeenCalled();
  });

  it("shows nothing to someone who is not the owner", () => {
    const { container } = render(
      <ContinueRecording conversation={FINISHED} tracks={[MIC0]} isOwner={false} canEdit onChange={async () => {}} />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("offers recording or upload for the new part, and closing with nothing added", async () => {
    const open = { ...FINISHED, recording_completed_at: null, recording_parts: 2 };
    const calls = stubFetch({ conversation_id: "c1", recording_completed_at: "x", job_id: null, recording_parts: 1 });
    render(<ContinueRecording conversation={open} tracks={[MIC0]} isOwner canEdit onChange={async () => {}} />);
    expect(screen.getByText(/Adding part 2 to this meeting/)).toBeInTheDocument();
    // The first part's track does not count as uploaded for the new part.
    expect(screen.getByRole("button", { name: /Add it to the meeting/ })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: /Cancel, nothing to add/ }));
    expect(calls.some((u) => u.endsWith("/conversations/c1/recording/complete"))).toBe(true);
  });
});

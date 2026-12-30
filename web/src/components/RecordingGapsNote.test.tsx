import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Conversation } from "../api/types";
import { RecordingGapsNote } from "./RecordingGapsNote";

type Gaps = Conversation["recording_gaps"];
const start = new Date(Date.now() - 3600_000);
const end = new Date(start.getTime() + 24 * 60_000);
const meeting = (recording_gaps?: Gaps) =>
  ({ id: "c1", recording_gaps, recording_completed_at: "2026-12-30T07:00:00Z" }) as Conversation;
const slept: Gaps = [{ started_at: start.toISOString(), ended_at: end.toISOString(), reason: "slept" }];

describe("RecordingGapsNote", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("says how much of the meeting is missing and lets the owner continue", async () => {
    const fetched = vi.fn((_url: string) => Promise.resolve(new Response("{}", { status: 200 })));
    vi.stubGlobal("fetch", fetched);
    const onChange = vi.fn(() => Promise.resolve());
    render(<RecordingGapsNote conversation={meeting(slept)} isOwner onChange={onChange} />);
    expect(screen.getByRole("status")).toHaveTextContent("Not recorded: about 24 minutes of this meeting");
    expect(screen.getByRole("status")).toHaveTextContent("missing from the transcript");
    await userEvent.click(screen.getByRole("button", { name: "Continue recording" }));
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    expect(String(fetched.mock.calls[0][0])).toMatch(/c1\/recording\/continue$/);
  });

  it("says when it was never continued, and offers nothing to others", () => {
    const open: Gaps = [{ started_at: start.toISOString(), ended_at: null, reason: "stopped" }];
    render(<RecordingGapsNote conversation={meeting(open)} isOwner={false} onChange={() => Promise.resolve()} />);
    expect(screen.getByRole("status")).toHaveTextContent("The recording stopped early");
    expect(screen.getByRole("status")).toHaveTextContent("It was not continued.");
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("shows nothing for a complete recording", () => {
    const { container } = render(<RecordingGapsNote conversation={meeting([])} isOwner onChange={() => Promise.resolve()} />);
    expect(container).toBeEmptyDOMElement();
  });
});

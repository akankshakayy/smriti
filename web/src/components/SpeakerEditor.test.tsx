import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { SpeakerEditorView } from "../api/types";
import { AttendeesPanel } from "./AttendeesPanel";
import { SpeakerEditor } from "./SpeakerEditor";

const VIEW: SpeakerEditorView = {
  conversation_id: "c1",
  meeting_type: "in_room",
  has_transcript: true,
  attendees: [
    { id: "a1", user_id: "u-asha", display_name: "Asha", enrolled: true },
    { id: "a2", user_id: null, display_name: "Visitor", enrolled: false },
  ],
  speakers: [
    { label: "Speaker 1", source: "mic", lines: 3, seconds: 42, state: "unconfirmed", name: null, user_id: null,
      suggestion: { id: "s1", user_id: "u-asha", name: "Asha", score: 0.71, threshold: 0.5 }, merge_with: ["Speaker 3"] },
    { label: "Speaker 2", source: "mic", lines: 2, seconds: 20, state: "confirmed", name: "Ravi", user_id: null,
      suggestion: null, merge_with: [] },
    { label: "Speaker 3", source: "mic", lines: 1, seconds: 4, state: "unknown", name: null, user_id: null,
      suggestion: null, merge_with: ["Speaker 1"] },
  ],
};  // prettier-ignore

function serve() {
  const calls: { url: string; method: string; body?: string }[] = [];
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), method: init?.method ?? "GET", body: init?.body as string | undefined });
    const body = String(input).includes("/attendees") ? VIEW.attendees : VIEW;
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  }));
  return calls;
}  // prettier-ignore

describe("SpeakerEditor", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("shows the suggestion with its score and the merge hint, and sends each edit", async () => {
    const calls = serve();
    const onChange = vi.fn();
    render(<SpeakerEditor conversationId="c1" view={VIEW} canEdit onChange={onChange} ownerName="Owner" />);
    const one = screen.getByRole("listitem", { name: "Speaker 1" });
    expect(within(one).getByText("Asha")).toBeInTheDocument();
    expect(within(one).getByText(/match 71%, needs 50%/)).toBeInTheDocument();
    expect(within(one).getByText(/same person as Speaker 3/)).toBeInTheDocument();
    await userEvent.click(within(one).getByRole("button", { name: /It's Asha/ }));
    await waitFor(() => expect(calls.at(-1)!.url).toMatch(/\/speakers\/Speaker%201\/suggestion$/));
    expect(JSON.parse(calls.at(-1)!.body!)).toEqual({ decision: "accept" });
    await userEvent.click(within(one).getByRole("button", { name: /Not them/ }));
    await waitFor(() => expect(JSON.parse(calls.at(-1)!.body!)).toEqual({ decision: "reject" }));

    await userEvent.selectOptions(within(one).getByLabelText("Merge Speaker 1 into"), "Speaker 2");
    await userEvent.click(within(one).getByRole("button", { name: /Merge/ }));
    await waitFor(() => expect(calls.at(-1)!.url).toMatch(/\/speakers\/Speaker%201\/merge$/));
    expect(JSON.parse(calls.at(-1)!.body!)).toEqual({ into: "Speaker 2" });

    await userEvent.click(within(one).getByRole("button", { name: /Name/ }));
    await userEvent.type(within(one).getByLabelText("Name for Speaker 1"), "Asha");
    await userEvent.click(within(one).getByRole("button", { name: "Save" }));
    // An attendee picked by name is sent as that user, never as free text.
    await waitFor(() => expect(JSON.parse(calls.at(-1)!.body!)).toEqual({ user_id: "u-asha" }));

    await userEvent.click(within(one).getByRole("button", { name: /Unknown/ }));
    await waitFor(() => expect(calls.at(-1)!.url).toMatch(/\/speakers\/Speaker%201\/unknown$/));
    expect(onChange).toHaveBeenCalled();
    expect(within(screen.getByRole("listitem", { name: "Speaker 3" })).getByText("Unknown")).toBeInTheDocument();
  });

  it("is read only for viewers and never shows a voiceprint", () => {
    render(<SpeakerEditor conversationId="c1" view={VIEW} canEdit={false} onChange={vi.fn()} ownerName="Owner" />);
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.getByText("Asha")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/embedding|voiceprint data/i);
  });
});

describe("AttendeesPanel", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("lists who enrolled and lets editors add a guest and remove someone", async () => {
    const calls = serve();
    render(<AttendeesPanel conversationId="c1" attendees={VIEW.attendees} canEdit onChange={vi.fn()} />);
    expect(screen.getByText("voice")).toBeInTheDocument();
    expect(screen.getByText("guest")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText(/guest's name/), "Bank auditor");
    await userEvent.click(screen.getByRole("button", { name: /Guest/ }));
    await waitFor(() => expect(calls.at(-1)!.method).toBe("POST"));
    expect(JSON.parse(calls.at(-1)!.body!)).toEqual([{ display_name: "Bank auditor" }]);
    await userEvent.click(screen.getByRole("button", { name: "Remove Visitor" }));
    await waitFor(() => expect(calls.at(-1)).toMatchObject({ method: "DELETE" }));
    expect(calls.at(-1)!.url).toMatch(/\/attendees\/a2$/);
  });
});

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
    { label: "Speaker 4", source: "mic", lines: 4, seconds: 30, state: "unconfirmed", name: null, user_id: null,
      suggestion: null, merge_with: [],
      match: { outcome: "unknown", reason: "ambiguous", message: "Unknown: could be Asha or Ravi", score: 0.62,
               second_score: 0.58, could_be: ["Asha", "Ravi"], threshold: 0.5, margin: 0.1, consistency: null,
               clean_seconds: 28, total_seconds: 30 } },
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

  it("shows why an unknown speaker was not suggested, with the scores", () => {
    serve();
    render(<SpeakerEditor conversationId="c1" view={VIEW} canEdit onChange={vi.fn()} ownerName="Owner" />);
    const row = screen.getByRole("listitem", { name: "Speaker 4" });
    expect(row).toHaveTextContent("Unknown: could be Asha or Ravi");
    expect(row).toHaveTextContent("best match 62%, next 58%, needs 50%");
    expect(row).toHaveTextContent("28 s of clear speech");
  });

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

  it("marks a speaker as not enrolled, with a name for this meeting only or none", async () => {
    const calls = serve();
    const view: SpeakerEditorView = { ...VIEW, speakers: [
      ...VIEW.speakers,
      { label: "Speaker 5", source: "mic", lines: 2, seconds: 15, state: "not_enrolled", name: "Guest Rao", user_id: null,
        named_meetings: 3, invite_suggested: true, suggestion: null, merge_with: [] },
      { label: "Speaker 6", source: "mic", lines: 2, seconds: 15, state: "confirmed", name: "Asha", user_id: "u-asha",
        enrolled: true, suggestion: null, merge_with: [] },
    ] };  // prettier-ignore
    render(<SpeakerEditor conversationId="c1" view={view} canEdit onChange={vi.fn()} ownerName="Owner" />);
    const five = screen.getByRole("listitem", { name: "Speaker 5" });
    expect(within(five).getByText("Not enrolled")).toBeInTheDocument();
    expect(five).toHaveTextContent("named for this meeting only, no voiceprint");
    expect(screen.getByRole("listitem", { name: "Speaker 6" })).toHaveTextContent("voice enrolled");
    expect(five).toHaveTextContent("Named in 3 meetings without a voiceprint.");
    await userEvent.click(within(five).getByRole("button", { name: "Suggest inviting them to enroll" }));
    await waitFor(() => expect(calls.at(-1)!.url).toMatch(/\/speakers\/Speaker%205\/invite-suggestion$/));

    const four = screen.getByRole("listitem", { name: "Speaker 4" });
    await userEvent.click(within(four).getByRole("button", { name: /^Not enrolled$/ }));
    await userEvent.click(within(four).getByRole("button", { name: "Save as not enrolled" }));
    await waitFor(() => expect(calls.at(-1)!.url).toMatch(/\/speakers\/Speaker%204\/not-enrolled$/));
    expect(JSON.parse(calls.at(-1)!.body!)).toEqual({ display_name: null });

    await userEvent.click(within(five).getByRole("button", { name: /Not enrolled: edit/ }));
    const input = within(five).getByLabelText("Name for Speaker 5 in this meeting only");
    expect(input).toHaveValue("Guest Rao");
    await userEvent.clear(input);
    await userEvent.type(input, "Mr Rao");
    await userEvent.click(within(five).getByRole("button", { name: "Save as not enrolled" }));
    await waitFor(() => expect(JSON.parse(calls.at(-1)!.body!)).toEqual({ display_name: "Mr Rao" }));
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
    expect(calls.at(-1)).not.toMatchObject({ method: "DELETE" }); // asks first
    await userEvent.click(within(screen.getByRole("dialog", { name: "Remove Visitor?" })).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(calls.at(-1)).toMatchObject({ method: "DELETE" }));
    expect(calls.at(-1)!.url).toMatch(/\/attendees\/a2$/);
  });
  it("sets the number of speakers and re-identifies with it", async () => {
    const calls = serve();
    const onReidentify = vi.fn();
    render(<SpeakerEditor conversationId="c1" view={{ ...VIEW, speakers_hint: 3 }} canEdit onChange={vi.fn()} ownerName="Owner"
                          onReidentify={onReidentify} />);  // prettier-ignore
    const field = screen.getByLabelText("Number of speakers");
    expect(field).toHaveAttribute("placeholder", "3");
    await userEvent.type(field, "5");
    await userEvent.click(screen.getAllByRole("button", { name: "Save" })[0]);
    await waitFor(() => expect(calls.at(-1)!.url).toMatch(/\/conversations\/c1\/expected-speakers$/));
    expect(JSON.parse(calls.at(-1)!.body!)).toEqual({ expected_speakers: 5 });
    await userEvent.click(screen.getByRole("button", { name: /Re-identify speakers/ }));
    await waitFor(() => expect(calls.at(-1)!.url).toMatch(/\/speakers\/reidentify$/));
    expect(JSON.parse(calls.at(-1)!.body!)).toEqual({ num_speakers: 5 });
    expect(await screen.findByText(/Re-identifying speakers \(target 5\)/)).toBeInTheDocument();
    expect(onReidentify).toHaveBeenCalled();
  });

  it("splits the ticked lines of a speaker into a new speaker", async () => {
    const calls = serve();
    const line = (id: string, start_ms: number) => ({
      id, conversation_id: "c1", transcript_id: "t", source_segment_id: null, source: "mic" as const,
      speaker_label: "Speaker 1", language: "hi", start_ms, end_ms: start_ms + 3000, text: `line ${id}`,
    });  // prettier-ignore
    const lines = [line("l1", 0), line("l2", 65_000), line("l3", 130_000)] as never[];
    render(<SpeakerEditor conversationId="c1" view={VIEW} canEdit onChange={vi.fn()} ownerName="Owner" lines={lines} />);
    const one = screen.getByRole("listitem", { name: "Speaker 1" });
    await userEvent.click(within(one).getByRole("button", { name: /Split/ }));
    const make = within(one).getByRole("button", { name: /a new speaker/ });
    expect(make).toBeDisabled();
    await userEvent.click(within(one).getByLabelText("Line at 1:05"));
    await userEvent.click(within(one).getByRole("button", { name: /Make 1 line a new speaker/ }));
    await waitFor(() => expect(calls.at(-1)!.url).toMatch(/\/speakers\/Speaker%201\/split$/));
    expect(JSON.parse(calls.at(-1)!.body!)).toEqual({ segment_ids: ["l2"] });
  });
});

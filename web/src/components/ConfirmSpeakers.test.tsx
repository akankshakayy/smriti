import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { EditorSpeaker, SpeakerEditorView } from "../api/types";
import { ConfirmSpeakers } from "./ConfirmSpeakers";

const one = (label: string, seconds: number, more: Partial<EditorSpeaker> = {}): EditorSpeaker => ({
  label, source: "mic", lines: 2, seconds, state: "unconfirmed", name: null, user_id: null, suggestion: null, merge_with: [], ...more,
});  // prettier-ignore
const view = (speakers: EditorSpeaker[]): SpeakerEditorView => ({
  conversation_id: "c1", meeting_type: "in_room", has_transcript: true, speakers,
  attendees: [{ id: "a1", user_id: "u-asha", display_name: "Asha", enrolled: true }],
});  // prettier-ignore

function serve(after: SpeakerEditorView) {
  const calls: { url: string; method: string; body?: string }[] = [];
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, method: init?.method ?? "GET", body: init?.body as string | undefined });
    const body = url.endsWith("/speaker-clips") ? { "Speaker 1": [{ source: "mic", start_ms: 0, end_ms: 8000 }] }
      : url.endsWith("/users/suggested") ? [{ id: "u-ravi", username: "ravi", display_name: "Ravi", shared_meetings: 3 }] : after;
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  }));
  return calls;
}  // prettier-ignore

describe("ConfirmSpeakers", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("asks about the longest speaker first and names them with one tap", async () => {
    const start = view([one("Speaker 2", 10), one("Speaker 1", 60)]);
    const calls = serve(start);
    const onChange = vi.fn();
    render(<ConfirmSpeakers conversationId="c1" view={start} onChange={onChange} />);
    const card = screen.getByRole("group", { name: "Speaker 1" });
    expect(await within(card).findByRole("button", { name: "Play clip 1 of Speaker 1" })).toBeInTheDocument();
    await userEvent.click(await within(card).findByRole("button", { name: "Ravi" }));
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    const sent = calls.find((c) => c.method === "POST")!;
    expect(sent.url).toMatch(/Speaker%201\/name$/);
    expect(JSON.parse(sent.body!)).toEqual({ user_id: "u-ravi" });
  });

  it("offers guest, two people mixed, same person and skip", async () => {
    const start = view([one("Speaker 1", 60), one("Speaker 2", 10, { state: "confirmed", name: "Asha", user_id: "u-asha" })]);
    const calls = serve(start);
    render(<ConfirmSpeakers conversationId="c1" view={start} onChange={vi.fn()} />);
    await userEvent.click(screen.getByRole("button", { name: "Guest" }));
    await waitFor(() => expect(calls.at(-1)!.url).toMatch(/not-enrolled$/));
    await userEvent.click(screen.getByRole("button", { name: "Two people mixed" }));
    await waitFor(() => expect(calls.at(-1)!.url).toMatch(/Speaker%201\/mixed$/));
    await userEvent.selectOptions(screen.getByLabelText("Speaker 1 is the same person as"), "Speaker 2");
    await waitFor(() => expect(JSON.parse(calls.at(-1)!.body!)).toEqual({ into: "Speaker 2" }));
    await userEvent.click(screen.getByRole("button", { name: /Skip/ }));
    expect(screen.getByText(/1 skipped/)).toBeInTheDocument();
  });

  it("separates mixed speakers again with one more person each, and disappears when done", async () => {
    const start = view([one("Speaker 1", 60, { state: "mixed" }), one("Speaker 2", 10, { state: "confirmed", name: "Asha" })]);
    const calls = serve(start);
    const { rerender, container } = render(<ConfirmSpeakers conversationId="c1" view={start} onChange={vi.fn()} />);
    await userEvent.click(screen.getByRole("button", { name: /Separate them again/ }));
    await waitFor(() => expect(calls.at(-1)!.url).toMatch(/reidentify$/));
    expect(JSON.parse(calls.at(-1)!.body!)).toEqual({ num_speakers: 3 });
    rerender(<ConfirmSpeakers conversationId="c1" view={view([one("Speaker 2", 10, { state: "confirmed", name: "Asha" })])} onChange={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });
});

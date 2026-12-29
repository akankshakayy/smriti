import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import type { AnswerKeyView } from "../api/answerKey";
import { LabellingPage } from "./LabellingPage";

// Made-up meeting: 12 people in the organization, any of whom can be picked.
const PEOPLE = Array.from({ length: 12 }, (_, i) => ({
  user_id: `u${i}`, name: `Person ${String.fromCharCode(65 + i)}`, enrolled: i % 2 === 0, in_meeting: i < 2,
}));  // prettier-ignore

const KEY: AnswerKeyView = {
  conversation_id: "c1", number: null, source: null, created_by: null, created_at: null, draft: true,
  lines: [
    { id: "l1", source: "mic", start_ms: 0, end_ms: 4000, speaker: { kind: "person", user_id: "u0" }, text: "alpha beta gamma delta", was: "Speaker 1" },
    { id: "l2", source: "mic", start_ms: 4000, end_ms: 6000, speaker: { kind: "none" }, text: "epsilon", was: "Speaker 2" },
    { id: "l3", source: "mic", start_ms: 6000, end_ms: 9000, speaker: { kind: "guest", guest: 1 }, text: "zeta eta", was: "Speaker 3" },
  ],
  labelled: [], people: PEOPLE, sources: ["mic"], duration_ms: 9000,
};  // prettier-ignore

type Call = { url: string; method: string; body?: unknown };

function serve(conflictOnce = false, runs: () => unknown[] = () => []) {
  const calls: Call[] = [];
  let conflict = conflictOnce;
  let number = 0;
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    calls.push({ url, method, body });
    const json = (data: unknown, status = 200) =>
      Promise.resolve(new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } }));
    if (url.endsWith("/answer-key/runs")) return json(runs());
    if (url.endsWith("/answer-key/scores")) return json([]);
    if (url.endsWith("/answer-key/score")) return json({ queued: ["key_eval"] });
    if (url.includes("/answer-key/peaks")) return json({ start_ms: 0, end_ms: 1, peaks: [0.1, 0.5, 0.2] });
    if (url.endsWith("/answer-key") && method === "PUT") {
      if (conflict) {
        conflict = false;
        return json({ detail: "someone saved version 1 meanwhile" }, 409);
      }
      number += 1;
      return json({ number, created_at: "2026-12-10T10:00:00Z" });
    }
    if (url.endsWith("/answer-key")) return json({ ...KEY, number: number || null });
    if (url.endsWith("/conversations/c1")) return json({ id: "c1", title: "Made-up planning call" });
    return json({});
  }));
  return calls;
}  // prettier-ignore

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/conversations/c1/label"]}>
      <Routes>
        <Route path="/conversations/:id/label" element={<LabellingPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

const puts = (calls: Call[]) => calls.filter((c) => c.method === "PUT");

describe("LabellingPage", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("picks anyone, adds guests and autosaves a new version", async () => {
    const calls = serve();
    const user = userEvent.setup();
    renderPage();
    expect(await screen.findByText("alpha beta gamma delta")).toBeInTheDocument();
    expect(screen.getByText("Draft – nothing saved yet")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Speaker: Not labelled/ }));
    const dialog = within(screen.getByRole("dialog", { name: "Who is speaking?" }));
    // In-meeting people first, then everyone else; guests are offered with the next number.
    expect(dialog.getByText("In this meeting")).toBeInTheDocument();
    expect(dialog.getAllByText(/^Person [A-L]$/)).toHaveLength(12);
    await user.click(dialog.getByRole("button", { name: /Add guest 2/ }));
    expect(screen.getByRole("button", { name: /Speaker: Guest 2/ })).toBeInTheDocument();
    await waitFor(() => expect(puts(calls)).toHaveLength(1), { timeout: 4000 });
    expect(puts(calls)[0].body).toMatchObject({ base_number: null });
    const saved = puts(calls)[0].body as { lines: { speaker: unknown }[] };
    expect(saved.lines[1].speaker).toEqual({ kind: "guest", guest: 2 });
    expect(saved.lines[1]).not.toHaveProperty("was");
    expect(await screen.findByText(/Saved v1/)).toBeInTheDocument();
  });

  it("searches people and splits a line at a word, then undoes it", async () => {
    serve();
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: /Speaker: Person A/ }));
    const dialog = within(screen.getByRole("dialog"));
    await user.type(dialog.getByPlaceholderText("Name"), "person k");
    expect(dialog.getAllByText(/^Person /)).toHaveLength(1);
    await user.click(dialog.getByRole("button", { name: /Person K/ }));
    expect(screen.getByRole("button", { name: /Speaker: Person K/ })).toBeInTheDocument();

    await user.click(screen.getByText("alpha beta gamma delta"));
    expect(screen.getByText("Smriti heard this as Speaker 1.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Split/ }));
    await user.click(within(screen.getByRole("group", { name: "Split before which word" })).getByRole("button", { name: "gamma" }));
    expect(screen.getByText("alpha beta", { selector: ".label-text" })).toBeInTheDocument();
    expect(screen.getByText("gamma delta", { selector: ".label-text" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /Speaker: Person K/ })).toHaveLength(2);
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(screen.getByText("alpha beta gamma delta", { selector: ".label-text" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Redo" }));
    expect(screen.getByText("gamma delta", { selector: ".label-text" })).toBeInTheDocument();
  });

  it("edits times by typing and shows the waveform of the selected line", async () => {
    serve();
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByText("zeta eta"));
    expect(screen.getByRole("img", { name: "Waveform of the selected line" })).toBeInTheDocument();
    const startField = screen.getByLabelText("Starts");
    await user.clear(startField);
    await user.type(startField, "0:06.5{Enter}");
    expect(screen.getByText("0:06.5–0:09.0", { selector: ".label-time" })).toBeInTheDocument();
  });

  it("never overwrites someone else's save: asks first", async () => {
    const calls = serve(true);
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: /Speaker: Not labelled/ }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: /^Overlap/ }));
    expect(await screen.findByText(/Someone else saved this answer key/, {}, { timeout: 4000 })).toBeInTheDocument();
    expect(puts(calls)).toHaveLength(1);
    await act(async () => {
      await user.click(screen.getByRole("button", { name: "Keep mine as newest" }));
    });
    await waitFor(() => expect(puts(calls)).toHaveLength(2));
    expect(await screen.findByText(/Saved v1/)).toBeInTheDocument();
  });

  it("marks a stretch fully labelled only after asking when lines are missing", async () => {
    serve();
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("checkbox", { name: /This stretch is fully labelled/ }));
    const ask = within(screen.getByRole("dialog"));
    expect(ask.getByText(/1 line has no speaker yet/)).toBeInTheDocument();
    await user.click(ask.getByRole("button", { name: "Mark fully labelled" }));
    expect(screen.getByText(/Fully labelled: 0:00.0–0:09.0/)).toBeInTheDocument();
  });

  // 10.71: every run's state is visible.
  const RUN = {
    id: "r1", kind: "score", state: "running", key_number: 1, automatic: false, queued_at: new Date().toISOString(),
    started_at: new Date().toISOString(), finished_at: null, duration_seconds: 65, step: "matching", done: 3, total: 3, attempt: 1, reason: null,
  };  // prettier-ignore

  it("shows a run still going when I come back, and blocks a second one", async () => {
    serve(false, () => [RUN]);
    renderPage();
    expect(await screen.findByText(/still running, started/)).toHaveTextContent("Scoring voice matching, step 3 of 3");
    expect(screen.getByRole("button", { name: "Score now" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Learn voices" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "See Scores" }));
    const list = within(await screen.findByRole("list", { name: "Runs" }));
    expect(list.getByText("Running")).toBeInTheDocument();
    expect(list.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "3");
  });

  it("shows why a run failed, with Retry, and the finish time of a done one", async () => {
    const end = new Date().toISOString();
    const calls = serve(false, () => [
      { ...RUN, state: "failed", finished_at: end, reason: "The server restarted while it was running." },
      { ...RUN, id: "r0", kind: "learn", state: "done", finished_at: end },
    ]);
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Scores" }));
    const list = within(await screen.findByRole("list", { name: "Runs" }));
    expect(list.getByText("The server restarted while it was running.")).toBeInTheDocument();
    expect(list.getAllByText(/finished .* took 1 min/)).toHaveLength(2);
    await userEvent.click(list.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/answer-key/score") && c.method === "POST")).toBe(true));
  });
});

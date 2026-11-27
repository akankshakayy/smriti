import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import type { Question } from "../api/types";
import { AskPage } from "./AskPage";

const base: Question = {
  id: "q1", question: "When is the DMT launch?", conversation_id: null, created_at: "2026-11-22T10:00:00Z",
  finished_at: null, status: "pending", withheld: false, claims: [], sources: [], excluded_sources: [],
  dropped_count: 0, error: null,
};

const answered: Question = {
  ...base,
  status: "answered",
  finished_at: "2026-11-22T10:01:00Z",
  claims: [
    {
      text: "The DMT launch moved to March.",
      citations: [
        { segment_id: "s1", conversation_id: "c1", conversation_title: "Launch plan", start_ms: 83_000, end_ms: 90_000,
          speaker: "Speaker 1", source: "mic", text: "The DMT launch moves to March" },
      ],
    },
  ],
  sources: [
    { ref: "Q1", layer: "session", source: "question", kind: "question", source_id: "question", tokens: 9, cites: [] },
    { ref: "G1", layer: "global", source: "glossary", kind: "glossary_term", source_id: "g", tokens: 12, cites: [], label: "DMT" },
    { ref: "R1", layer: "session", source: "retrieved", kind: "search_chunk", source_id: "k1", tokens: 30, cites: ["s1"],
      label: "Launch plan · 2026-10-28 · 00:01:23" },
  ],
  dropped_count: 2,
};

type Route = (url: string, init?: RequestInit) => unknown;

function serve(route: Route) {
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const body = route(String(input), init);
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("AskPage", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("asks with the sources left on, then shows claims with their cited lines and sources", async () => {
    let polls = 0;
    const fetchMock = serve((url, init) => {
      if (url.endsWith("/questions") && init?.method === "POST") return base;
      if (url.endsWith("/questions")) return [];
      if (url.endsWith("/questions/q1")) return ++polls > 1 ? answered : { ...base, status: "running" };
      return {};
    });
    render(<MemoryRouter initialEntries={["/ask"]}><AskPage /></MemoryRouter>);

    await userEvent.click(screen.getByRole("button", { name: "People" }));
    await userEvent.type(screen.getByLabelText("Your question"), "When is the DMT launch?");
    await userEvent.click(screen.getByRole("button", { name: /Ask/ }));

    const post = fetchMock.mock.calls.find(([, init]) => init?.method === "POST")!;
    expect(JSON.parse(String(post[1]!.body))).toEqual({
      question: "When is the DMT launch?", conversation_id: null, exclude_sources: ["people"], exclude_conversation_ids: [],
      scope: "all",
    });

    const claim = (await screen.findByText(/The DMT launch moved to March\./, {}, { timeout: 6000 })).closest("li")!;
    expect(within(claim).getByRole("link", { name: "1" })).toHaveAttribute("href", "/conversations/c1?seg=s1");
    expect(within(claim).getByText(/Launch plan · 1:23 · Speaker 1/)).toBeInTheDocument();
    expect(screen.getByText(/2 statements were left out/)).toBeInTheDocument();
    expect(screen.getByText(/the 2 sources this answer was built from/)).toBeInTheDocument();
    expect(screen.getByText(/Glossary: DMT/)).toBeInTheDocument();
  }, 10_000);

  it("says unknown, never a guess, when nothing supports an answer", async () => {
    serve((url) => (url.endsWith("/questions") ? [] : { ...base, status: "unknown", dropped_count: 1 }));
    render(<MemoryRouter initialEntries={["/ask?q=q1"]}><AskPage /></MemoryRouter>);

    expect(await screen.findByText("Unknown.")).toBeInTheDocument();
    expect(document.querySelector(".claim")).toBeNull();
  });

  it("hides an answer whose meeting is no longer shared", async () => {
    serve((url) => (url.endsWith("/questions") ? [] : { ...answered, withheld: true, claims: [], sources: [] }));
    render(<MemoryRouter initialEntries={["/ask?q=q1"]}><AskPage /></MemoryRouter>);

    expect(await screen.findByText(/no longer open/)).toBeInTheDocument();
    expect(screen.queryByText(/moved to March/)).not.toBeInTheDocument();
  });

  it("switches specific meetings off, shows when each was processed, and says so on the answer", async () => {
    const meetings = [
      { id: "c1", title: "Launch plan", processed_at: new Date(Date.now() - 5 * 60_000).toISOString() },
      { id: "c2", title: "Office move", processed_at: null },
    ];
    let posted: Record<string, unknown> | undefined;
    serve((url, init) => {
      if (url.endsWith("/questions") && init?.method === "POST") {
        posted = JSON.parse(String(init.body));
        return { ...base, status: "unknown", finished_at: base.created_at, excluded_conversation_ids: ["c1"] };
      }
      if (url.endsWith("/questions")) return [];
      if (url.endsWith("/conversations")) return meetings;
      return {};
    });
    render(<MemoryRouter><AskPage /></MemoryRouter>);
    await userEvent.click(screen.getByRole("button", { name: "Meetings: all" }));
    const list = await screen.findByRole("list", { name: "Meetings to use" });
    expect(within(list).getByText(/Processed 5 min ago/)).toBeInTheDocument();
    expect(within(list).getAllByText(/Processed/)).toHaveLength(1); // nothing finished for the other
    await userEvent.click(within(list).getByRole("checkbox", { name: "Launch plan" }));
    expect(screen.getByRole("button", { name: "Meetings: 1 of 2" })).toBeInTheDocument();

    await userEvent.type(screen.getByLabelText("Your question"), "When is the launch?");
    await userEvent.click(screen.getByRole("button", { name: /Ask/ }));
    expect(posted).toMatchObject({ exclude_conversation_ids: ["c1"], exclude_sources: [] });
    expect(await screen.findByText(/1 meeting was switched off for this question/)).toBeInTheDocument();
  });
});

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import type { SearchHit, SearchResponse } from "../api/types";
import { splitMarked } from "../lib/highlight";
import { SearchPage } from "./SearchPage";

const hit = (over: Partial<SearchHit>): SearchHit => ({
  chunk_id: "k1", conversation_id: "c1", conversation_title: "North sync", meeting_date: "2026-10-20T10:00:00Z",
  source: "mic", start_ms: 65_000, end_ms: 70_000, speakers: ["Priya Sharma"], segment_ids: ["s1"],
  text: "डीएमटी का टारगेट पूरा हुआ", highlight: "[[डीएमटी]] का टारगेट पूरा हुआ", score: 0.03,
  keyword_rank: 1, vector_rank: 2, ...over,
});

function respond(body: SearchResponse) {
  vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }))));
}

describe("SearchPage", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("groups hits by meeting, shows speakers and the server's highlights", async () => {
    respond({ query: "DMT", mode: "hybrid", note: null, results: [
      hit({}),
      hit({ chunk_id: "k2", start_ms: 5_000, speakers: ["Speaker 1"], segment_ids: ["s9"], text: "DMT launch moves", highlight: null }),
      hit({ chunk_id: "k3", conversation_id: "c2", conversation_title: "Launch plan", segment_ids: ["s5"] }),
    ] });
    render(<MemoryRouter><SearchPage /></MemoryRouter>);

    await userEvent.type(screen.getByLabelText("Search transcripts"), "DMT");

    const group = (await screen.findByText("North sync")).closest("section")!;
    expect(within(group).getByText("2 matches")).toBeInTheDocument();
    expect(within(group).getByText(/Priya Sharma/)).toBeInTheDocument();
    // A Roman query matched Devanagari: the server marks it, the page shows it.
    expect(within(group).getAllByText("डीएमटी")[0].tagName).toBe("MARK");
    expect(within(group).getAllByRole("link")[1]).toHaveAttribute("href", "/conversations/c1?seg=s1");
    expect(screen.getByText("Launch plan")).toBeInTheDocument();
    expect(screen.queryByText(/keyword matches only/)).not.toBeInTheDocument();
  });

  it("says when meaning-based search was unavailable", async () => {
    respond({ query: "budget", mode: "keyword", note: "vector search unavailable: down", results: [hit({})] });
    render(<MemoryRouter><SearchPage /></MemoryRouter>);

    await userEvent.type(screen.getByLabelText("Search transcripts"), "budget");

    expect(await screen.findByText(/keyword matches only/)).toBeInTheDocument();
  });
});

describe("splitMarked", () => {
  it("splits [[marked]] words", () => {
    expect(splitMarked("the [[DMT]] target")).toEqual([
      { text: "the ", match: false }, { text: "DMT", match: true }, { text: " target", match: false },
    ]);
  });
});

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import type { SourceLine } from "../api/types";
import { SourcesButton } from "./SourcesButton";

const LINES: SourceLine[] = [
  { segment_id: "s1", conversation_id: "c1", conversation_title: "Planning", start_ms: 65_000, end_ms: 70_000,
    speaker: "Ravi", source: "system", text: "I will send the deck" },
  { segment_id: "s2", conversation_id: "c2", conversation_title: "Review", start_ms: 1_000, end_ms: 2_000,
    speaker: null, source: "mic", text: "The deck went out" },
];  // prettier-ignore

function serve() {
  const urls: string[] = [];
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
    urls.push(String(input));
    return Promise.resolve(new Response(JSON.stringify(LINES), { status: 200, headers: { "Content-Type": "application/json" } }));
  }));
  return urls;
}

describe("SourcesButton", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("renders nothing without citations", () => {
    const { container } = render(<MemoryRouter><SourcesButton segmentIds={[]} /></MemoryRouter>);
    expect(container).toBeEmptyDOMElement();
  });

  it("loads the cited lines on open, with speaker and time, linking to each moment", async () => {
    const urls = serve();
    render(<MemoryRouter><SourcesButton segmentIds={["s1", "s2", "s1"]} /></MemoryRouter>);
    expect(urls).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: /Sources \(2\)/ }));
    expect(urls[0]).toContain("/sources?segment_ids=s1&segment_ids=s2");
    const link = await screen.findByRole("link", { name: /Open Ravi · 1:05/ });
    expect(link).toHaveAttribute("href", "/conversations/c1?seg=s1&play=1");
    expect(screen.getByText("I will send the deck")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Open Unknown speaker/ })).toHaveAttribute(
      "href", "/conversations/c2?seg=s2&play=1",
    );
  });

  it("plays lines of the current meeting in place", async () => {
    serve();
    const onJump = vi.fn();
    render(<MemoryRouter><SourcesButton segmentIds={["s1", "s2"]} conversationId="c1" onJump={onJump} /></MemoryRouter>);
    await userEvent.click(screen.getByRole("button", { name: /Sources/ }));
    await userEvent.click(await screen.findByRole("button", { name: /Play Ravi/ }));
    expect(onJump).toHaveBeenCalledWith(LINES[0]);
    // The other meeting's line still links there.
    expect(screen.getByRole("link", { name: /Open Unknown speaker/ })).toBeInTheDocument();
  });
});

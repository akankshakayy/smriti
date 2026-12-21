import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Segment, Summary } from "../api/types";
import { countOf, SummaryPanel } from "./SummaryPanel";

const segment = (id: string, start: number, text: string): Segment => ({
  id, conversation_id: "c1", transcript_id: "t1", source_segment_id: null, source: "mic",
  speaker_label: "Speaker 1", language: null, start_ms: start, end_ms: start + 1000, text,
});

const SEGMENTS = [segment("s1", 4_000, "Launch March mein."), segment("s2", 65_000, "Priya will send the deck by Friday.")];

const SUMMARY: Summary = {
  id: "sum1", conversation_id: "c1", transcript_id: "t1", model: "qwen2.5:7b-instruct",
  prompt_version: "summary-v1", created_at: "2026-11-01T10:00:00Z",
  items: [
    { id: "i1", kind: "point", text: "The team planned the launch.", owner: null, due: null, citations: ["s1", "s2"] },
    { id: "i2", kind: "decision", text: "Launch in March.", owner: null, due: null, citations: ["s1"] },
    { id: "i3", kind: "commitment", text: "Send the deck.", owner: "Priya", due: "Friday", citations: ["s2"] },
    { id: "i4", kind: "action_item", text: "Book a venue.", owner: null, due: null, citations: ["gone"] },
  ],
};

describe("SummaryPanel", () => {
  it("shows one kind per tab with citations that jump to the transcript", async () => {
    const onCite = vi.fn();
    const { rerender } = render(<SummaryPanel kind="point" summary={SUMMARY} segments={SEGMENTS} pending={false} onCite={onCite} />);

    expect(screen.getByText("The team planned the launch.")).toBeInTheDocument();
    expect(screen.queryByText("Launch in March.")).toBeNull();
    expect(screen.getByText(/AI-generated \(qwen2.5:7b-instruct\)/)).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /Show the line at/ })).toHaveLength(2);

    rerender(<SummaryPanel kind="commitment" summary={SUMMARY} segments={SEGMENTS} pending={false} onCite={onCite} />);
    await userEvent.click(within(screen.getByText("Send the deck.").closest("li")!).getByRole("button", { name: "Show the line at 1:05" }));
    expect(onCite).toHaveBeenCalledWith("s2");
  });

  it("counts each kind for the tab labels", () => {
    expect(countOf(SUMMARY, "decision")).toBe(1);
    expect(countOf(null, "decision")).toBe(0);
  });

  it("says unknown instead of guessing owners and deadlines", () => {
    const { rerender } = render(<SummaryPanel kind="commitment" summary={SUMMARY} segments={SEGMENTS} pending={false} onCite={vi.fn()} />);

    const known = within(screen.getByText("Send the deck.").closest("li")!);
    expect(known.getByText("Priya")).toBeInTheDocument();
    expect(known.getByText("Friday")).toBeInTheDocument();
    rerender(<SummaryPanel kind="action_item" summary={SUMMARY} segments={SEGMENTS} pending={false} onCite={vi.fn()} />);
    const unknown = within(screen.getByText("Book a venue.").closest("li")!);
    // 10.67: an owner nobody can be sure of is "to be confirmed", never a speaker label.
    expect(unknown.getByText("Owner: to be confirmed")).toBeInTheDocument();
    expect(unknown.getAllByText("unknown")).toHaveLength(1);
    // Its cited line isn't in the transcript shown: no dead link.
    expect(unknown.getByRole("button", { name: "Cited line not shown" })).toBeDisabled();
  });

  it("shows empty sections and the waiting state honestly", () => {
    const { rerender } = render(
      <SummaryPanel kind="decision" summary={{ ...SUMMARY, items: [SUMMARY.items[0]] }} segments={SEGMENTS} pending={false} onCite={vi.fn()} />,
    );
    expect(screen.getByText("No decisions were recorded in this meeting.")).toBeInTheDocument();

    rerender(<SummaryPanel kind="point" summary={null} segments={SEGMENTS} pending onCite={vi.fn()} />);
    expect(screen.getByText(/Writing the summary/)).toBeInTheDocument();

    rerender(<SummaryPanel kind="point" summary={{ ...SUMMARY, items: [] }} segments={[]} pending={false} onCite={vi.fn()} />);
    expect(screen.getByText("Nothing to summarize")).toBeInTheDocument();
  });

  it("marks partly supported points and says what the evaluator hid", () => {
    const checked: Summary = {
      ...SUMMARY, evaluated_at: "2026-11-23T10:00:00Z", pass_rate: 0.5, hidden_count: 1,
      items: [
        { ...SUMMARY.items[0], verdict: "supported" },
        { ...SUMMARY.items[1], verdict: "partial", verdict_reason: "it was only proposed" },
      ],
    };
    const { rerender } = render(<SummaryPanel kind="decision" summary={checked} segments={SEGMENTS} pending={false} onCite={vi.fn()} />);
    const decision = screen.getByText("Launch in March.").closest("li")!;
    expect(within(decision).getByText("check this")).toHaveAttribute("title", "it was only proposed");
    rerender(<SummaryPanel kind="point" summary={checked} segments={SEGMENTS} pending={false} onCite={vi.fn()} />);
    expect(within(screen.getByText("The team planned the launch.").closest("li")!).queryByText("check this")).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent("1 point hidden for lack of support");
  });

  it("says when a summary is not checked yet", () => {
    render(<SummaryPanel kind="point" summary={SUMMARY} segments={SEGMENTS} pending={false} onCite={vi.fn()} />);
    expect(screen.getByText("Not yet checked against the transcript.")).toBeInTheDocument();
  });

  it("lets editors correct an item's wording in place and marks it corrected", async () => {
    const onEditItem = vi.fn(() => Promise.resolve());
    const { rerender } = render(
      <SummaryPanel kind="decision" summary={SUMMARY} segments={SEGMENTS} pending={false} onCite={vi.fn()} onEditItem={onEditItem} />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Edit summary item “Launch in March.”" }));
    const box = screen.getByLabelText("summary item “Launch in March.”");
    await userEvent.clear(box);
    await userEvent.type(box, "Launch in April.");
    await userEvent.click(screen.getByRole("button", { name: /Save/ }));
    expect(onEditItem).toHaveBeenCalledWith(expect.objectContaining({ id: "i2" }), "Launch in April.");

    rerender(<SummaryPanel kind="decision" summary={{ ...SUMMARY, items: [{ ...SUMMARY.items[1], text: "Launch in April.", edited: true }] }}
                           segments={SEGMENTS} pending={false} onCite={vi.fn()} />);
    expect(screen.getByText("corrected")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Edit/ })).toBeNull(); // no edit rights passed
  });
});

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Segment } from "../api/types";
import { HighlightedText, Transcript } from "./Transcript";

const segment: Segment = {
  id: "s1", conversation_id: "c1", transcript_id: "t1", source_segment_id: null, source: "mic",
  speaker_label: "Speaker 1", language: null, start_ms: 0, end_ms: 3000, text: "Priya will call today",
  low_confidence: [[6, 10, 0.31]], confidence_known: true,
};

describe("Transcript confidence highlights", () => {
  it("underlines unsure words with their confidence and explains it in a legend", () => {
    render(<Transcript segments={[segment]} activeId={undefined} focusId={null} onPlay={() => {}} lowConfidenceThreshold={0.6} />);
    const word = screen.getByTitle("Recognizer confidence 31%");
    expect(word).toHaveTextContent("will");
    expect(word).toHaveClass("low-conf");
    expect(screen.getByText(/less than 60% sure/)).toBeInTheDocument();
  });

  it("leaves text alone without spans, and ignores spans that do not fit", () => {
    const { container } = render(<HighlightedText text="short" spans={[[2, 50, 0.1]]} />);
    expect(container.textContent).toBe("short");
    expect(container.querySelector(".low-conf")).toBeNull();
  });
});

describe("Transcript low audio", () => {
  it("flags quiet lines for checking and leaves others alone", () => {
    render(<Transcript segments={[{ ...segment, low_audio: true, level_dbfs: -47.5 }, { ...segment, id: "s2", start_ms: 4000, level_dbfs: -22 }]}
                       activeId={undefined} focusId={null} onPlay={() => {}} />);  // prettier-ignore
    const flags = screen.getAllByText("low audio, please check");
    expect(flags).toHaveLength(1);
    expect(flags[0]).toHaveAttribute("title", expect.stringContaining("-47.5 dBFS"));
  });
});

describe("Transcript inline correction", () => {
  it("lets editors correct a line from its unredacted text without playing it", async () => {
    const onPlay = vi.fn();
    const onCorrect = vi.fn(() => Promise.resolve());
    const loadEditable = vi.fn(() => Promise.resolve("Priya will call 98765 today"));
    render(<Transcript segments={[{ ...segment, text: "Priya will call [PHONE] today" }]} activeId={undefined}
                       focusId={null} onPlay={onPlay} canEdit loadEditable={loadEditable} onCorrect={onCorrect} />);
    await userEvent.click(screen.getByRole("button", { name: "Edit transcript line at 0:00" }));
    const box = await screen.findByLabelText("transcript line at 0:00");
    expect(box).toHaveValue("Priya will call 98765 today");
    await userEvent.clear(box);
    await userEvent.type(box, "Priya will call Ravi today ");
    await userEvent.click(screen.getByRole("button", { name: /Save/ }));
    expect(onCorrect).toHaveBeenCalledWith(expect.objectContaining({ id: "s1" }), "Priya will call Ravi today");
    expect(onPlay).not.toHaveBeenCalled();
  });

  it("shows no pencil without edit rights, and marks corrected lines", () => {
    render(<Transcript segments={[{ ...segment, edited: true }]} activeId={undefined} focusId={null} onPlay={() => {}}
                       onCorrect={() => Promise.resolve()} />);
    expect(screen.queryByRole("button", { name: /^Edit/ })).toBeNull();
    expect(screen.getByText("corrected")).toBeInTheDocument();
  });
});

describe("timeAgo", () => {
  it("says how long ago, then the date", async () => {
    const { timeAgo } = await import("../lib/format");
    const now = new Date("2026-11-23T12:00:00Z");
    expect(timeAgo("2026-11-23T11:59:40Z", now)).toBe("just now");
    expect(timeAgo("2026-11-23T11:55:00Z", now)).toBe("5 min ago");
    expect(timeAgo("2026-11-23T09:00:00Z", now)).toBe("3 h ago");
    expect(timeAgo("2026-11-22T09:00:00Z", now)).toBe("1 day ago");
    expect(timeAgo("2026-11-01T09:00:00Z", now)).toMatch(/^on /);
  });
});

describe("Transcript unclear lines (10.37)", () => {
  it("shows [unclear] and reveals what the model heard on request", async () => {
    const lines = [
      { ...segment, id: "s1", low_confidence: [], unclear: true, unclear_reason: "low_confidence" as const, line_confidence: 0.31 },
      { ...segment, id: "s2", start_ms: 4000, text: "The budget is approved", low_confidence: [] },
    ];
    render(<Transcript segments={lines} activeId={undefined} focusId={null} onPlay={() => {}} />);
    expect(screen.getByText("[unclear]")).toBeInTheDocument();
    expect(screen.queryByText("Priya will call today")).toBeNull();
    expect(screen.getByText("The budget is approved")).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText(/Show what the model heard \(1 unclear line\)/));
    expect(screen.queryByText("[unclear]")).toBeNull();
    expect(screen.getByText("Priya will call today")).toBeInTheDocument();
    expect(screen.getByText("model heard")).toBeInTheDocument();
  });

  it("offers no toggle when every line is clear", () => {
    render(<Transcript segments={[segment]} activeId={undefined} focusId={null} onPlay={() => {}} />);
    expect(screen.queryByText(/Show what the model heard/)).toBeNull();
  });
});

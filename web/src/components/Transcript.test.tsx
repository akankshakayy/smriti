import { render, screen } from "@testing-library/react";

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

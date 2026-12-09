import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { BARS, LiveWaveform, pushLevel } from "./LiveWaveform";

const analyser = { fftSize: 2048, getFloatTimeDomainData: vi.fn() } as unknown as AnalyserNode;

function motion(reduce: boolean) {
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: reduce && q.includes("reduce"), addEventListener() {}, removeEventListener() {} }));
}

afterEach(() => vi.unstubAllGlobals());

describe("LiveWaveform (14.19)", () => {
  it("keeps the newest levels, clamped to 0..1", () => {
    let levels: number[] = [];
    for (let i = 0; i < BARS + 5; i++) levels = pushLevel(levels, i === BARS + 4 ? 3 : 0.5);
    expect(levels).toHaveLength(BARS);
    expect(levels.at(-1)).toBe(1);
    expect(pushLevel([], -1)).toEqual([0]);
  });

  it("draws while recording, hidden from screen readers", () => {
    motion(false);
    render(<LiveWaveform analyser={analyser} />);
    expect(screen.getByTestId("live-waveform")).toHaveAttribute("aria-hidden", "true");
  });

  it("is not drawn with reduced motion, or without sound to show", () => {
    motion(true);
    const { container, rerender } = render(<LiveWaveform analyser={analyser} />);
    expect(container).toBeEmptyDOMElement();
    motion(false);
    rerender(<LiveWaveform analyser={undefined} />);
    expect(container).toBeEmptyDOMElement();
  });
});

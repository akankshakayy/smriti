import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { TranscriptScripts } from "../api/types";
import { ScriptViewToggle } from "./ScriptViewToggle";

const scripts = (translation: TranscriptScripts["translation"], english = 0): TranscriptScripts => ({
  lines: 10,
  roman: { lines: 10, converter: "roman-1" },
  english: { lines: english, converter: english ? "llm" : null },
  translation,
  choice: "roman",
});

describe("ScriptViewToggle", () => {
  it("shows Roman by default with the original one click away", () => {
    const onChoose = vi.fn();
    render(<ScriptViewToggle view="roman" scripts={scripts("none")} onChoose={onChoose} onTranslate={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Roman script" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByRole("button", { name: "Original (Devanagari)" }));
    expect(onChoose).toHaveBeenCalledWith("original");
    expect(screen.queryByText("Machine translation")).toBeNull();
  });

  it("makes the English translation only when asked, then shows it labelled", async () => {
    const onTranslate = vi.fn(() => Promise.resolve());
    const { rerender } = render(
      <ScriptViewToggle view="roman" scripts={scripts("none")} onChoose={vi.fn()} onTranslate={onTranslate} />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Translate to English/ }));
    await waitFor(() => expect(onTranslate).toHaveBeenCalledTimes(1));
    rerender(<ScriptViewToggle view="roman" scripts={scripts("running")} onChoose={vi.fn()} onTranslate={onTranslate} />);
    expect(screen.getByRole("button", { name: /Translating/ })).toBeDisabled();
    rerender(<ScriptViewToggle view="english" scripts={scripts("ready", 10)} onChoose={vi.fn()} onTranslate={onTranslate} />);
    expect(screen.getByRole("button", { name: /English translation/ })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("Machine translation")).toBeInTheDocument();
  });
});

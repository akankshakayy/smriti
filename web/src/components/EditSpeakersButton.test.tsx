import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { EditSpeakersButton, SPEAKERS_CARD_ID } from "./EditSpeakersButton";

describe("EditSpeakersButton", () => {
  it("takes owners and editors to the speaker editor", () => {
    const card = document.createElement("section");
    card.id = SPEAKERS_CARD_ID;
    card.tabIndex = -1;
    card.scrollIntoView = vi.fn();
    document.body.appendChild(card);

    render(<EditSpeakersButton canEdit hasSpeakers />);
    fireEvent.click(screen.getByRole("button", { name: /edit speakers/i }));

    expect(card.scrollIntoView).toHaveBeenCalled();
    expect(document.activeElement).toBe(card);
    card.remove();
  });

  it("is not shown to viewers or before there are speakers", () => {
    const { rerender } = render(<EditSpeakersButton canEdit={false} hasSpeakers />);
    expect(screen.queryByRole("button")).toBeNull();
    rerender(<EditSpeakersButton canEdit hasSpeakers={false} />);
    expect(screen.queryByRole("button")).toBeNull();
  });
});

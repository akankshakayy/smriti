import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SuggestedAttendees } from "./AttendeesPanel";

const PEOPLE = [
  { id: "u1", username: "bob", display_name: "Bob", shared_meetings: 2, workspace: false },
  { id: "u2", username: "carol", display_name: "Carol", shared_meetings: 0, workspace: true },
  { id: "u3", username: "dave", display_name: "Dave", shared_meetings: 1, workspace: false },
];

describe("SuggestedAttendees", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("offers recent and workspace colleagues, hides those added, and adds with one tap", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response(JSON.stringify(PEOPLE), { status: 200 }))));
    const onAdd = vi.fn();
    render(<SuggestedAttendees exclude={new Set(["u3"])} onAdd={onAdd} />);
    const bob = await screen.findByRole("button", { name: /Bob/ });
    expect(bob).toHaveAttribute("title", "2 recent meetings together");
    expect(screen.getByRole("button", { name: /Carol/ })).toHaveAttribute("title", "In your workspace");
    expect(screen.queryByRole("button", { name: /Dave/ })).toBeNull();
    fireEvent.click(bob);
    expect(onAdd).toHaveBeenCalledWith({ user_id: "u1" }, "Bob");
  });

  it("shows nothing when there is nobody to suggest", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response("[]", { status: 200 }))));
    const { container } = render(<SuggestedAttendees exclude={new Set()} onAdd={vi.fn()} />);
    await Promise.resolve();
    expect(container).toBeEmptyDOMElement();
  });
});

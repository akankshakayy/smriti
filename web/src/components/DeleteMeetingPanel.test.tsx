import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

import { DeleteMeetingPanel } from "./DeleteMeetingPanel";

function Home() {
  return <p>home: {(useLocation().state as { notice?: string } | null)?.notice}</p>;
}

function serve(result: "deleted" | "pending_approval", state: "none" | "pending_approval" = "none") {
  const calls: { url: string; method: string; body?: unknown }[] = [];
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, method: init?.method ?? "GET", body: init?.body });
    const body = url.endsWith("/deletion")
      ? { status: state, request_id: state === "none" ? null : "r1" }
      : { status: result, request_id: result === "deleted" ? null : "r1" };
    return Promise.resolve(new Response(JSON.stringify(body), { status: result === "deleted" ? 200 : 202 }));
  }));
  return calls;
}  // prettier-ignore

function renderPanel() {
  render(
    <MemoryRouter initialEntries={["/conversations/c1"]}>
      <Routes>
        <Route path="/conversations" element={<Home />} />
        <Route path="/conversations/c1" element={<DeleteMeetingPanel conversationId="c1" title="Weekly sync" />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("DeleteMeetingPanel", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("deletes only after the exact title is typed, then goes to the meetings list with a notice", async () => {
    const calls = serve("deleted");
    renderPanel();
    await userEvent.click(await screen.findByRole("button", { name: /Delete this meeting/ }));
    const button = screen.getByRole("button", { name: /Delete for good/ });
    const box = screen.getByLabelText(/Type the meeting's title/);
    await userEvent.type(box, "Weekly");
    expect(button).toBeDisabled();
    await userEvent.type(box, " sync");
    expect(button).toBeEnabled();
    await userEvent.click(button);

    const sent = calls.find((c) => c.url.endsWith("/conversations/c1/delete"))!;
    expect(sent.method).toBe("POST");
    expect(JSON.parse(String(sent.body))).toEqual({ confirm_title: "Weekly sync" });
    expect(await screen.findByText("home: “Weekly sync” was deleted.")).toBeInTheDocument();
  });

  it("says when the deletion waits for an administrator's approval", async () => {
    serve("pending_approval");
    renderPanel();
    await userEvent.click(await screen.findByRole("button", { name: /Delete this meeting/ }));
    await userEvent.type(screen.getByLabelText(/Type the meeting's title/), "Weekly sync");
    await userEvent.click(screen.getByRole("button", { name: /Delete for good/ }));
    expect(await screen.findByRole("status")).toHaveTextContent("waits for an administrator's approval");
  });

  it("shows a request that is already waiting", async () => {
    serve("pending_approval", "pending_approval");
    renderPanel();
    expect(await screen.findByRole("status")).toHaveTextContent("Deletion requested");
    expect(screen.queryByRole("button", { name: /Delete this meeting/ })).toBeNull();
  });
});

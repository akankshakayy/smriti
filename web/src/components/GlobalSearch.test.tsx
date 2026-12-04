import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

import { toast } from "../lib/toast";
import { useConfirm } from "./ConfirmDialog";
import { GlobalSearch } from "./GlobalSearch";
import { Toaster } from "./Toaster";
import { WelcomeTour } from "./WelcomeTour";

// Standard app features (14.14): global search, toasts, first-run tour, confirmations.

function json(body: unknown, code = 200): Response {
  return new Response(JSON.stringify(body), { status: code, headers: { "Content-Type": "application/json" } });
}

const MEETINGS = [
  { id: "c1", title: "Budget review", created_at: "2026-12-01T10:00:00Z" },
  { id: "c2", title: "Hiring sync", created_at: "2026-12-02T10:00:00Z" },
];
const POINTS = [{ id: "p1", title: "Send the budget sheet", origin_conversation_id: "c1", origin_conversation_title: "Budget review" }];
const PEOPLE = [{ id: "u2", username: "ravi", display_name: "Ravi Kumar" }];

function Where() {
  const loc = useLocation();
  return <div data-testid="where">{loc.pathname + loc.search}</div>;
}

describe("GlobalSearch", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn((url: string) => {
      const path = url.split("?")[0];
      if (path === "/api/conversations") return Promise.resolve(json(MEETINGS));
      if (path === "/api/action-points") return Promise.resolve(json(POINTS));
      if (path === "/api/users") return Promise.resolve(json(PEOPLE));
      return Promise.resolve(json({ detail: "not found" }, 404));
    }));
  });
  afterEach(() => vi.unstubAllGlobals());

  function renderSearch(onClose = vi.fn()) {
    render(
      <MemoryRouter initialEntries={["/"]}>
        <Routes><Route path="*" element={<><GlobalSearch open onClose={onClose} /><Where /></>} /></Routes>
      </MemoryRouter>,
    );
    return onClose;
  }

  it("shows recent meetings, then finds meetings, action points and people by what is typed", async () => {
    const user = userEvent.setup();
    renderSearch();
    expect(await screen.findByText("Hiring sync")).toBeInTheDocument();
    await user.type(screen.getByRole("combobox"), "budget");
    const list = screen.getByRole("listbox");
    expect(await within(list).findByText("Send the budget sheet")).toBeInTheDocument();
    expect(within(list).getAllByText("Budget review")).toHaveLength(2); // the meeting, and the action point's hint
    expect(within(list).queryByText("Hiring sync")).toBeNull();
    expect(within(list).getByText(/Search all transcripts for/)).toBeInTheDocument();
    await user.clear(screen.getByRole("combobox"));
    await user.type(screen.getByRole("combobox"), "ra");
    expect(await within(list).findByText("Ravi Kumar")).toBeInTheDocument();
  });

  it("moves with the arrow keys and opens the chosen result with Enter", async () => {
    const user = userEvent.setup();
    const onClose = renderSearch();
    await user.type(screen.getByRole("combobox"), "budget");
    await screen.findByText("Send the budget sheet");
    await user.keyboard("{ArrowDown}{Enter}");
    expect(onClose).toHaveBeenCalled();
    expect(screen.getByTestId("where")).toHaveTextContent("/conversations/c1?tab=actions");
  });

  it("closes with Escape", async () => {
    const user = userEvent.setup();
    const onClose = renderSearch();
    await screen.findByText("Hiring sync");
    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalled();
  });
});

describe("Toaster", () => {
  it("announces a toast politely and hides it after a few seconds", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(<Toaster />);
    act(() => toast("Saved."));
    expect(screen.getByLabelText("Messages")).toHaveAttribute("aria-live", "polite");
    expect(screen.getByText("Saved.")).toBeInTheDocument();
    act(() => vi.advanceTimersByTime(5000));
    await waitFor(() => expect(screen.queryByText("Saved.")).toBeNull());
    vi.useRealTimers();
  });
});

describe("WelcomeTour", () => {
  it("steps through and closes", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<WelcomeTour onClose={onClose} />);
    expect(screen.getByText("Record or upload")).toBeInTheDocument();
    for (let i = 0; i < 3; i++) await user.click(screen.getByRole("button", { name: /Next/ }));
    await user.click(screen.getByRole("button", { name: "Start using Smriti" }));
    expect(onClose).toHaveBeenCalled();
  });
});

describe("useConfirm", () => {
  function Danger({ run }: { run: () => void }) {
    const [dialog, ask] = useConfirm();
    return (
      <>
        {dialog}
        <button onClick={() => ask({ title: "Delete it?", message: "Gone for good.", confirmLabel: "Delete", danger: true, onConfirm: run })}>
          Delete thing
        </button>
      </>
    );
  }

  it("runs the action only after the person confirms", async () => {
    const user = userEvent.setup();
    const run = vi.fn();
    render(<Danger run={run} />);
    await user.click(screen.getByRole("button", { name: "Delete thing" }));
    await user.click(within(screen.getByRole("dialog", { name: "Delete it?" })).getByRole("button", { name: "Close" }));
    expect(run).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Delete thing" }));
    await user.click(within(screen.getByRole("dialog", { name: "Delete it?" })).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(run).toHaveBeenCalledOnce());
  });
});

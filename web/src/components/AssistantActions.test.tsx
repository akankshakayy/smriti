import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";

import * as api from "../api/endpoints";
import type { AssistantAction } from "../api/types";
import { AssistantActionCard, afterConfirmed } from "./AssistantActions";
import { RECORDER_EVENT } from "./MeetingRecorder";

vi.mock("../api/endpoints", () => ({
  decideApproval: vi.fn(),
  deleteConversation: vi.fn(),
}));

const share: AssistantAction = {
  tool: "share_meeting",
  risk: "write",
  status: "awaiting_confirmation",
  title: "Share “Budget review” with Priya as viewer",
  error: null,
  approval_id: "ap1",
  needs_title: false,
  done: null,
  navigate: null,
  client: null,
  arguments: { conversation_id: "c1", user_id: "u2", level: "viewer" },
  items: [],
};

function card(action: AssistantAction, onDecided = vi.fn().mockResolvedValue(undefined)) {
  render(
    <MemoryRouter>
      <AssistantActionCard action={action} onDecided={onDecided} onNavigate={() => undefined} />
    </MemoryRouter>,
  );
  return onDecided;
}

describe("the assistant's action cards (11.8)", () => {
  beforeEach(() => vi.mocked(api.decideApproval).mockResolvedValue({} as never));

  it("shows exactly what will run and runs nothing until Confirm", async () => {
    const onDecided = card(share);
    expect(screen.getByText("Share “Budget review” with Priya as viewer?")).toBeInTheDocument();
    expect(api.decideApproval).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: /Confirm/ }));
    expect(api.decideApproval).toHaveBeenCalledWith("ap1", "approve", undefined);
    await waitFor(() => expect(onDecided).toHaveBeenCalled());
  });

  it("cancels", async () => {
    card(share);
    await userEvent.click(screen.getByRole("button", { name: /Cancel/ }));
    expect(api.decideApproval).toHaveBeenCalledWith("ap1", "reject", undefined);
  });

  it("deletes only after the meeting's title is typed", async () => {
    card({ ...share, tool: "delete_meeting", title: "Delete “Old standup” and everything made from it, for good", needs_title: true, arguments: { conversation_id: "c9" } });
    const confirm = screen.getByRole("button", { name: /Confirm/ });
    expect(confirm).toBeDisabled();
    await userEvent.type(screen.getByRole("textbox"), "Old standup");
    await userEvent.click(confirm);
    expect(api.decideApproval).toHaveBeenCalledWith("ap1", "approve", { conversation_id: "c9", confirm_title: "Old standup" });
  });

  it("lists what a read found, with links", () => {
    card({ ...share, tool: "find_meetings", risk: "read", status: "done", title: "Find meetings", items: [{ title: "Budget review", link: "/conversations/c1", detail: "2026-12-18" }] });
    expect(screen.getByRole("link", { name: "Budget review" })).toHaveAttribute("href", "/conversations/c1");
  });

  it("says plainly why something was not done", () => {
    card({ ...share, status: "error", error: "you need owner access to that meeting" });
    expect(screen.getByText(/Not done: Share “Budget review”.*you need owner access/)).toBeInTheDocument();
  });

  it("stops this page's recorder or deletes through the meeting's own endpoint", async () => {
    const heard = vi.fn();
    window.addEventListener(RECORDER_EVENT, heard);
    await afterConfirmed({ ...share, status: "done", client: "stop_recording" }, "", vi.fn());
    expect(heard).toHaveBeenCalled();
    window.removeEventListener(RECORDER_EVENT, heard);

    vi.mocked(api.deleteConversation).mockResolvedValue({ status: "deleted", request_id: null } as never);
    const go = vi.fn();
    const said = await afterConfirmed({ ...share, status: "done", client: "delete_meeting", arguments: { conversation_id: "c9" } }, "Old standup", go);
    expect(api.deleteConversation).toHaveBeenCalledWith("c9", "Old standup");
    expect(go).toHaveBeenCalledWith("/conversations");
    expect(said).toBe("The meeting was deleted.");
  });
});

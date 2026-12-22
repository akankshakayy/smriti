import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";

import * as api from "../api/endpoints";
import type { AssistantMessage } from "../api/types";
import { AssistantPanel } from "./AssistantPanel";

vi.mock("../api/endpoints", () => ({
  sendAssistantMessage: vi.fn(),
  getAssistantMessage: vi.fn(),
  listAssistantMessages: vi.fn(),
  getVoiceCommandStatus: vi.fn().mockResolvedValue({ enabled: false, available: false, max_seconds: 10, reason: null }),
}));

const base: AssistantMessage = {
  id: "m1",
  thread_id: "t1",
  text: "How do I record a meeting?",
  page: "/actions",
  status: "pending",
  answer: [],
  follow_up: null,
  error: null,
  created_at: "2026-12-18T10:00:00Z",
  finished_at: null,
};

const answered: AssistantMessage = {
  ...base,
  status: "answered",
  answer: [
    { text: "Open Meetings and choose New meeting.", sections: [{ id: "record", title: "Record a meeting in the room", link: "/conversations" }] },
    { text: "Confirm the recording notice.", sections: [{ id: "record", title: "Record a meeting in the room", link: "/conversations" }] },
  ],
  follow_up: "Enroll your voice next.",
  finished_at: "2026-12-18T10:00:05Z",
};

function renderPanel() {
  return render(
    <MemoryRouter initialEntries={["/actions"]}>
      <AssistantPanel />
    </MemoryRouter>,
  );
}

describe("the Smriti Assistant (11.7)", () => {
  beforeEach(() => {
    sessionStorage.clear();
    vi.mocked(api.sendAssistantMessage).mockResolvedValue(base);
    vi.mocked(api.getAssistantMessage).mockResolvedValue(answered);
  });

  it("opens from every page, sends the page it is on and shows linked steps", async () => {
    const user = userEvent.setup();
    renderPanel();
    await user.click(screen.getByRole("button", { name: /Smriti Assistant/ }));
    const box = screen.getByRole("textbox", { name: "Your message to the assistant" });
    expect(box).toHaveFocus();
    await user.type(box, "How do I record a meeting?{Enter}");
    expect(api.sendAssistantMessage).toHaveBeenCalledWith({ text: "How do I record a meeting?", page: "/actions", thread_id: null });
    expect(screen.getByText("Working on it…")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText("Open Meetings and choose New meeting.")).toBeInTheDocument(), { timeout: 4000 });
    const link = screen.getByRole("link", { name: "Record a meeting in the room" });
    expect(link).toHaveAttribute("href", "/conversations");
    expect(screen.getAllByRole("link")).toHaveLength(1); // one link per section, not per step
    expect(screen.getByText("Enroll your voice next.")).toBeInTheDocument();
    expect(sessionStorage.getItem("smriti.assistant.thread")).toBe("t1");
  });

  it("says plainly when the guide does not know, and closes with Escape", async () => {
    vi.mocked(api.getAssistantMessage).mockResolvedValue({ ...base, status: "unknown", finished_at: "x" });
    const user = userEvent.setup();
    renderPanel();
    await user.click(screen.getByRole("button", { name: /Smriti Assistant/ }));
    await user.click(screen.getByRole("button", { name: "Voice enroll kaise karu?" }));
    await waitFor(() => expect(screen.getByText(/I don.t know that from the app guide/)).toBeInTheDocument(), { timeout: 4000 });
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Smriti Assistant" })).not.toBeInTheDocument();
  });

  it("brings back this tab's earlier chat", async () => {
    sessionStorage.setItem("smriti.assistant.thread", "t1");
    vi.mocked(api.listAssistantMessages).mockResolvedValue([answered]);
    const user = userEvent.setup();
    renderPanel();
    await user.click(screen.getByRole("button", { name: /Smriti Assistant/ }));
    expect(await screen.findByText("Confirm the recording notice.")).toBeInTheDocument();
    expect(api.listAssistantMessages).toHaveBeenCalledWith("t1");
  });

  it("shows why a message was not answered", async () => {
    vi.mocked(api.sendAssistantMessage).mockRejectedValue(new Error("too many assistant messages this hour; try again later"));
    const user = userEvent.setup();
    renderPanel();
    await user.click(screen.getByRole("button", { name: /Smriti Assistant/ }));
    await user.type(screen.getByRole("textbox", { name: "Your message to the assistant" }), "help{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent(/too many|try again/i);
  });
});

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";

import * as api from "../api/endpoints";
import * as voice from "../lib/voice";
import type { AssistantAction, AssistantMessage, VoiceCommand } from "../api/types";
import { AssistantPanel, spokenReply } from "./AssistantPanel";

vi.mock("../api/endpoints", () => ({
  sendAssistantMessage: vi.fn(),
  getAssistantMessage: vi.fn(),
  listAssistantMessages: vi.fn().mockResolvedValue([]),
  getVoiceCommandStatus: vi.fn(),
  sendVoiceCommand: vi.fn(),
  decideApproval: vi.fn(),
  deleteConversation: vi.fn(),
}));
vi.mock("../lib/voice", async (orig) => ({
  ...(await orig<typeof import("../lib/voice")>()),
  listenOnce: vi.fn(),
  speak: vi.fn().mockResolvedValue(true),
  stopSpeaking: vi.fn(),
}));

const said = (text: string, intent: string, slots: Record<string, string> = {}): VoiceCommand => ({
  text,
  heard: { intent: intent as VoiceCommand["heard"]["intent"], slots },
  model: "indic",
  wait_ms: 5,
  recognize_ms: 400,
  total_ms: 900,
});

const card = (over: Partial<AssistantAction>): AssistantAction =>
  ({
    tool: "share_meeting",
    risk: "write",
    status: "awaiting_confirmation",
    title: "Share “Budget review” with Asha as viewer",
    error: null,
    approval_id: "ap1",
    needs_title: false,
    done: null,
    navigate: null,
    client: null,
    items: [],
    arguments: {},
    ...over,
  }) as AssistantAction;

const msg = (over: Partial<AssistantMessage>): AssistantMessage => ({
  id: "m1",
  thread_id: "t1",
  text: "share budget review with asha",
  page: "/",
  status: "pending",
  answer: [],
  follow_up: null,
  error: null,
  created_at: "2026-12-21T10:00:00Z",
  finished_at: null,
  ...over,
});

async function speakTo(reply: AssistantMessage, heard: VoiceCommand[]) {
  for (const h of heard) vi.mocked(api.sendVoiceCommand).mockResolvedValueOnce(h);
  vi.mocked(api.sendAssistantMessage).mockResolvedValue(msg({}));
  vi.mocked(api.getAssistantMessage).mockResolvedValue(reply);
  render(
    <MemoryRouter>
      <AssistantPanel />
    </MemoryRouter>,
  );
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: /Smriti Assistant/ }));
  await user.click(await screen.findByRole("button", { name: "Speak to the assistant" }));
}

describe("the assistant by voice (18.12, 18.13)", () => {
  beforeEach(() => {
    sessionStorage.clear();
    vi.clearAllMocks();
    vi.mocked(api.listAssistantMessages).mockResolvedValue([]);
    vi.mocked(api.getVoiceCommandStatus).mockResolvedValue({ enabled: true, available: true, max_seconds: 10, reason: null });
    vi.mocked(voice.listenOnce).mockResolvedValue({ wav: new Blob(["x"]), speechMs: 900 });
  });

  it("sends what was said, speaks the answer and confirms a change spoken and on screen", async () => {
    const reply = msg({ status: "answered", mode: "act", say: "I can share it.", actions: [card({})] });
    await speakTo(reply, [said("budget review asha ke saath share karo", "assistant"), said("haan", "yes")]);
    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledWith("ap1", "approve"), { timeout: 5000 });
    expect(api.sendAssistantMessage).toHaveBeenCalledWith(expect.objectContaining({ text: "budget review asha ke saath share karo" }));
    expect(voice.speak).toHaveBeenCalledWith("I can share it.");
    expect(voice.speak).toHaveBeenCalledWith("Share “Budget review” with Asha as viewer. Shall I do it? Say yes or no.");
    expect(screen.getByRole("button", { name: "Confirm" })).toBeInTheDocument(); // also on screen
  });

  it("does not delete on a plain yes: it needs the meeting's name", async () => {
    const del = card({ tool: "delete_meeting", title: "Delete “Old standup” and everything made from it, for good", needs_title: true });
    const reply = msg({ status: "answered", mode: "act", say: "Please confirm.", actions: [del] });
    await speakTo(reply, [said("delete old standup", "assistant"), said("yes", "yes", { name: "yes" })]);
    await waitFor(() => expect(voice.speak).toHaveBeenCalledWith(expect.stringMatching(/not the meeting's name/)), { timeout: 5000 });
    expect(api.decideApproval).not.toHaveBeenCalled();
  });

  it("deletes when the spoken name matches the meeting", async () => {
    const del = card({ tool: "delete_meeting", title: "Delete “Old standup” and everything made from it, for good", needs_title: true, arguments: { conversation_id: "c1" } });
    const reply = msg({ status: "answered", mode: "act", say: "Please confirm.", actions: [del] });
    vi.mocked(api.deleteConversation).mockResolvedValue({ deleted: true } as never);
    await speakTo(reply, [said("delete old standup", "assistant"), said("old standup", "meeting_name", { name: "old standup" })]);
    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledWith("ap1", "approve", { conversation_id: "c1", confirm_title: "Old standup" }), { timeout: 5000 });
  });

  it("does nothing on no", async () => {
    const reply = msg({ status: "answered", mode: "act", say: "I can share it.", actions: [card({})] });
    await speakTo(reply, [said("share it", "assistant"), said("nahi", "no")]);
    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledWith("ap1", "reject"), { timeout: 5000 });
    expect(api.decideApproval).not.toHaveBeenCalledWith("ap1", "approve");
  });

  it("puts everything said into one spoken line", () => {
    expect(spokenReply(msg({ say: "Here it is.", answer: [{ text: "Open Meetings.", sections: [] }], follow_up: "Anything else?" }))).toBe(
      "Here it is. Open Meetings. Anything else?",
    );
  });
});

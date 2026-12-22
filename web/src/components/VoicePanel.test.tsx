import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";

import * as api from "../api/endpoints";
import * as voice from "../lib/voice";
import type { VoiceCommand } from "../api/types";
import { VoicePanel } from "./VoicePanel";

vi.mock("../api/endpoints", () => ({
  getVoiceCommandStatus: vi.fn(),
  sendVoiceCommand: vi.fn(),
  proposeVoiceAction: vi.fn(),
  decideApproval: vi.fn(),
}));
vi.mock("../lib/voice", async (orig) => ({
  ...(await orig<typeof import("../lib/voice")>()),
  listenOnce: vi.fn(),
  speak: vi.fn().mockResolvedValue(true),
  stopSpeaking: vi.fn(),
}));
const navigate = vi.fn();
vi.mock("react-router-dom", async (orig) => ({
  ...(await orig<typeof import("react-router-dom")>()),
  useNavigate: () => navigate,
}));

const said = (text: string, intent: string, slots: Record<string, string> = {}): VoiceCommand => ({
  text,
  heard: { intent: intent as VoiceCommand["heard"]["intent"], slots },
  model: "indic",
  wait_ms: 5,
  recognize_ms: 400,
  total_ms: 900,
});

function renderPanel() {
  return render(
    <MemoryRouter>
      <VoicePanel />
    </MemoryRouter>,
  );
}

describe("Talk to Smriti (18.10, 18.13)", () => {
  beforeEach(() => {
    sessionStorage.clear();
    vi.clearAllMocks();
    vi.mocked(api.getVoiceCommandStatus).mockResolvedValue({ enabled: true, available: true, max_seconds: 10, reason: null });
    vi.mocked(voice.listenOnce).mockResolvedValue({ wav: new Blob(["x"]), speechMs: 900 });
  });

  it("offers a big button once when the app opens, and never listens before the tap", async () => {
    renderPanel();
    expect(await screen.findByRole("button", { name: /Talk to Smriti/ })).toBeInTheDocument();
    expect(voice.listenOnce).not.toHaveBeenCalled();
    expect(sessionStorage.getItem("smriti:voice-offered")).toBe("1");
  });

  it("asks, takes the name and the place, repeats both and starts only on yes", async () => {
    vi.mocked(api.sendVoiceCommand)
      .mockResolvedValueOnce(said("haan", "yes"))
      .mockResolvedValueOnce(said("Budget review", "meeting_name", { name: "Budget review" }))
      .mockResolvedValueOnce(said("kamre mein", "meeting_type", { meeting_type: "in_room" }))
      .mockResolvedValueOnce(said("yes", "yes"));
    vi.mocked(api.proposeVoiceAction).mockResolvedValue({
      tool: "start_recording", risk: "write", status: "awaiting_confirmation", title: "Start recording", error: null,
      approval_id: "ap1", needs_title: false, done: null, navigate: null, client: null, items: [],
    } as never);
    vi.mocked(api.decideApproval).mockResolvedValue({ result: { navigate: "/conversations/c1?record=1" }, error: null } as never);
    renderPanel();
    await userEvent.click(await screen.findByRole("button", { name: /Talk to Smriti/ }));
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/conversations/c1?record=1"));
    expect(api.proposeVoiceAction).toHaveBeenCalledWith("start_recording", { title: "Budget review", meeting_type: "in_room" });
    expect(api.decideApproval).toHaveBeenCalledWith("ap1", "approve");
    const spoken = vi.mocked(voice.speak).mock.calls.map((c) => c[0]);
    expect(spoken[0]).toBe("Do you want to start recording?");
    expect(spoken).toContain("Recording “Budget review”, in the room. Shall I start? Say yes or no.");
  });

  it("closes on no, and says online meetings need the desktop app", async () => {
    vi.mocked(api.sendVoiceCommand)
      .mockResolvedValueOnce(said("yes", "yes"))
      .mockResolvedValueOnce(said("Client call", "meeting_name", { name: "Client call" }))
      .mockResolvedValueOnce(said("online", "meeting_type", { meeting_type: "online" }));
    renderPanel();
    await userEvent.click(await screen.findByRole("button", { name: /Talk to Smriti/ }));
    expect(await screen.findByText(/desktop app/)).toBeInTheDocument();
    expect(api.proposeVoiceAction).not.toHaveBeenCalled();
  });

  it("asks again when it did not understand, and closes on no", async () => {
    vi.mocked(api.sendVoiceCommand).mockResolvedValueOnce(said("umm", "unclear")).mockResolvedValueOnce(said("nahi", "no"));
    renderPanel();
    await userEvent.click(await screen.findByRole("button", { name: /Talk to Smriti/ }));
    await waitFor(() => expect(api.sendVoiceCommand).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(voice.speak).toHaveBeenCalledWith("Okay."));
    expect(voice.speak).toHaveBeenCalledWith("Sorry, I did not catch that. Do you want to start recording?");
    expect(api.proposeVoiceAction).not.toHaveBeenCalled();
  });

  it("stays hidden when voice is off", async () => {
    vi.mocked(api.getVoiceCommandStatus).mockResolvedValue({ enabled: false, available: true, max_seconds: 10, reason: "off" });
    renderPanel();
    await waitFor(() => expect(api.getVoiceCommandStatus).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: /Talk to Smriti/ })).toBeNull();
  });
});

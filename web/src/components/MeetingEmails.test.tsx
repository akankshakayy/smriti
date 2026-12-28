import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";

import * as api from "../api/endpoints";
import { MeetingEmailCard } from "./MeetingEmails";
import { Toaster } from "./Toaster";

const base = {
  enabled: true, can_decide: true, state: "asked" as const, recipient_ids: [], sent_at: null,
  next_send_at: "2026-12-23T15:30:00Z",
  recipients: [{ id: "r1", address: "asha@example.org", name: null, active: true }],
};
beforeEach(() => vi.restoreAllMocks());

/** Approve one meeting; the server says whether today's sending time has passed. */
async function approve(sending_now: boolean) {
  vi.spyOn(api, "getConversationEmail").mockResolvedValue(base);
  const save = vi.spyOn(api, "decideConversationEmail")
    .mockResolvedValue({ ...base, state: "approved", recipient_ids: ["r1"], sending_now });
  render(<><MeetingEmailCard conversationId="c1" /><Toaster /></>);
  const button = await screen.findByRole("button", { name: /Send in the daily e-mail/ });
  expect(save).not.toHaveBeenCalled();
  await userEvent.click(button);
  expect(save).toHaveBeenCalledWith("c1", true, ["r1"]);
}

it("says an approval after the sending time is being sent now", async () => {
  await approve(true);
  expect(await screen.findByText(/are being sent now/)).toBeInTheDocument();
});

it("says when an approval before the sending time goes out", async () => {
  await approve(false);
  expect(await screen.findByText(/action points go out/)).toBeInTheDocument();
});

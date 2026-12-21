import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { MeetingDownloads } from "./MeetingDownloads";

describe("MeetingDownloads (14.22)", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("copies a clean e-mail and asks for the transcript in the chosen script", async () => {
    const urls: string[] = [];
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      urls.push(url);
      if (url.includes("/email-text")) {
        return Promise.resolve(new Response(JSON.stringify({ subject: "Meeting summary: Sync", text: "Meeting: Sync\n" }), {
          headers: { "Content-Type": "application/json" },
        }));
      }
      return Promise.resolve(new Response("file", {
        headers: { "Content-Disposition": "attachment; filename=\"Sync-21-Dec-2026-transcript.txt\"" },
      }));
    }));
    const writeText = vi.fn(() => Promise.resolve());
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    URL.createObjectURL = vi.fn(() => "blob:x");
    URL.revokeObjectURL = vi.fn();

    render(<MeetingDownloads conversationId="c1" onClose={() => undefined} />);
    fireEvent.click(screen.getByRole("button", { name: /Copy as email/ }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("Subject: Meeting summary: Sync\n\nMeeting: Sync\n"));

    fireEvent.change(screen.getByRole("combobox"), { target: { value: "original" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "Timestamps" }));
    fireEvent.click(screen.getByRole("button", { name: /Text/ }));
    await waitFor(() => expect(urls.some((u) => u.includes("what=transcript") && u.includes("format=txt")
      && u.includes("script=original") && u.includes("timestamps=false") && u.includes("speakers=true"))).toBe(true));
  });
});

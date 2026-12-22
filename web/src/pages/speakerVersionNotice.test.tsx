import { describe, expect, it } from "vitest";
import type { AppNotification } from "../api/types";
import { notificationPath, notificationText } from "./InboxPage";

const note: AppNotification = {
  id: "n9",
  created_at: "2026-12-22T09:00:00Z",
  kind: "speaker_version_ready",
  conversation_id: "c9",
  payload: { version_id: "v9", counts: { speakers: 5, named: 3, sure: 2, likely: 1, could_be_a_or_b: 1, unknown: 1 } },
  read_at: null,
};

describe("speaker version ready (10.66)", () => {
  it("says the counts and that nothing changed", () => {
    const text = notificationText(note);
    expect(text).toContain("3 named (2 sure, 1 likely)");
    expect(text).toContain("1 could be A or B");
    expect(text).toContain("Nothing changed until you confirm");
  });
  it("links to the new version on the Speakers tab", () => {
    expect(notificationPath(note)).toBe("/conversations/c9?tab=speakers&speakers=new");
    expect(notificationPath({ ...note, kind: "confirm_speakers" })).toBe("/conversations/c9");
  });
});

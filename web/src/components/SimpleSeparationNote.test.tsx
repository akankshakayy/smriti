import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";

import type { Conversation } from "../api/types";
import { SimpleSeparationNote } from "./SimpleSeparationNote";

const meeting = (simple_separation?: Conversation["simple_separation"]) =>
  ({ id: "c1", simple_separation }) as Conversation;

it("says where a simpler method was used", () => {
  render(<SimpleSeparationNote conversation={meeting([{ source: "mic", start_ms: 600_000, end_ms: 612_000 }])} />);
  expect(screen.getByText("Please check who is speaking here")).toBeInTheDocument();
  expect(screen.getByText(/one short stretch/)).toHaveTextContent("10:00–10:12");
});

it("shows nothing for a meeting separated normally", () => {
  const { container } = render(<SimpleSeparationNote conversation={meeting([])} />);
  expect(container).toBeEmptyDOMElement();
});

import { render, screen } from "@testing-library/react";

import { CloudBadge } from "./CloudBadge";

function serve(body: unknown) {
  vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response(JSON.stringify(body), { status: 200 }))));
}

describe("CloudBadge", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("shows the dev-only badge while Claude (cloud) is the LLM", async () => {
    serve({ low_confidence_threshold: 0.5, cloud_providers: ["claude_cli"] });
    render(<CloudBadge />);
    expect(await screen.findByText("Claude (cloud) – dev only")).toBeInTheDocument();
    expect(screen.getByRole("status", { name: "Cloud providers in use" })).toBeInTheDocument();
  });

  it("shows nothing on premises", async () => {
    serve({ low_confidence_threshold: 0.5, cloud_providers: [] });
    const { container } = render(<CloudBadge />);
    await new Promise((r) => setTimeout(r, 20));
    expect(container).toBeEmptyDOMElement();
  });
});

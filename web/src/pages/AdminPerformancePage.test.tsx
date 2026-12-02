import { fireEvent, render, screen, within } from "@testing-library/react";

import { DASHBOARD, EVALS, MEETING } from "../test/metricsFixtures";
import { AdminPerformancePage } from "./AdminPerformancePage";

function stubApi(calls: string[] = []) {
  vi.stubGlobal(
    "fetch",
    vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push(`${init?.method ?? "GET"} ${url}`);
      const body = url.includes("/admin/eval-runs")
        ? init?.method === "POST"
          ? EVALS.runs[0]
          : EVALS
        : url.includes("/admin/performance/meetings/")
          ? MEETING
          : DASHBOARD;
      return Promise.resolve(new Response(JSON.stringify(body), { status: init?.method === "POST" ? 201 : 200 }));
    }),
  );
  return calls;
}

describe("AdminPerformancePage", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("shows totals, speech recognition, AI calls, pipeline health and cost", async () => {
    stubApi();
    render(<AdminPerformancePage />);
    const overview = await screen.findByRole("region", { name: "Overview" });
    expect(within(overview).getByText("Meetings per day")).toBeInTheDocument();
    expect(within(overview).getByText("₹30")).toBeInTheDocument();

    const asr = screen.getByRole("region", { name: "Speech recognition" });
    expect(within(asr).getByText("large-v3-turbo")).toBeInTheDocument();
    expect(within(asr).getByText(/Sarvam had no credits left: 1/)).toBeInTheDocument();

    const ai = screen.getByRole("region", { name: "AI calls" });
    expect(within(ai).getByText("claude-sonnet-5-5")).toBeInTheDocument();
    expect(within(ai).getByText("summary.extract@2")).toBeInTheDocument();

    const health = screen.getByRole("region", { name: "Pipeline health" });
    expect(within(health).getByText("50.0%")).toBeInTheDocument();
    expect(within(health).getByText("LLMError 2")).toBeInTheDocument();

    const cost = screen.getByRole("region", { name: "Cost" });
    expect(within(cost).getByText("1.00 h billed at ₹30/h")).toBeInTheDocument();
    expect(within(cost).getByText("API-equivalent estimate (subscription — not actually charged)")).toBeInTheDocument();
    expect(within(cost).getAllByText("₹2.64").length).toBeGreaterThan(0);
    expect(within(cost).getByText("84% of the monthly budget")).toBeInTheDocument();
  });

  it("shows the count of enrolled users next to suggestion accuracy", async () => {
    const speakers = {
      note: "from people's confirmations", suggested: 4, judged: 2, correct: 1, wrong: 1, missed: 0, accuracy: 0.5,
      false_suggestion_rate: 0.5, mean_score_correct: 0.7, mean_score_wrong: 0.55, days: [], enrolled_users: 7,
    };  // prettier-ignore
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
      const body = String(input).includes("/admin/eval-runs") ? EVALS : { ...DASHBOARD, speaker_suggestions: speakers };
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
    }));  // prettier-ignore
    render(<AdminPerformancePage />);
    const section = await screen.findByRole("region", { name: "Speaker suggestions" });
    const enrolled = within(section).getByText("Enrolled users").closest("div")!;
    expect(enrolled).toHaveTextContent("7");
    expect(within(section).getAllByText("Accuracy")[0].closest("div")!).toHaveTextContent("50%");
  });

  it("charts eval results per provider, with the coverage line and suites without verified data", async () => {
    stubApi();
    render(<AdminPerformancePage />);
    const evals = await screen.findByRole("region", { name: "Evaluation results over time" });
    expect(await within(evals).findByText(/Golden set covers phone calls only/)).toBeInTheDocument();
    expect(within(evals).getByText("WER per run")).toBeInTheDocument();
    // Providers side by side in the legend.
    expect(within(evals).getAllByText("sarvam").length).toBeGreaterThan(0);
    expect(within(evals).getAllByText("faster_whisper").length).toBeGreaterThan(0);
    // Q&A ran only on drafts; summaries have no golden set at all.
    expect(within(evals).getByText(/1 run on draft samples only/)).toBeInTheDocument();
    expect(within(evals).getAllByText(/No verified golden data yet/).length).toBe(4);
  });

  it("changes the date range and opens one meeting's metrics", async () => {
    const calls = stubApi();
    render(<AdminPerformancePage />);
    await screen.findByRole("region", { name: "Meetings" });
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-11-01" } });
    expect(calls.some((c) => c.includes("from=2026-11-01"))).toBe(true);

    fireEvent.click(await screen.findByRole("button", { name: "Metrics" }));
    expect(await screen.findByRole("region", { name: "Meeting metrics" })).toBeInTheDocument();
    expect(calls.some((c) => c.includes(`/admin/performance/meetings/${MEETING.conversation_id}`))).toBe(true);
  });
});

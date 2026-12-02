import { render, screen, within } from "@testing-library/react";

import { MEETING } from "../test/metricsFixtures";
import { MeetingMetricsView } from "./MeetingMetrics";

describe("MeetingMetricsView", () => {
  it("shows the meeting's numbers: audio, transcription, AI steps, cost, quality, timeline", () => {
    render(<MeetingMetricsView m={MEETING} />);

    const audio = screen.getByRole("region", { name: "Audio" });
    expect(within(audio).getByText("2 min 0 s")).toBeInTheDocument();
    expect(within(audio).getByText("Desktop recorder, Web recorder")).toBeInTheDocument();

    const asr = screen.getByRole("region", { name: "Transcription" });
    expect(within(asr).getByText("faster_whisper · large-v3-turbo")).toBeInTheDocument();
    expect(within(asr).getByText(/Sarvam had no credits left/)).toBeInTheDocument();
    expect(within(asr).getByText(/sarvam \(unavailable: credits_exhausted\) → faster_whisper \(used\)/)).toBeInTheDocument();
    expect(within(asr).getByText("0.25×")).toBeInTheDocument();
    expect(within(asr).getByText("hi 40 · en 16")).toBeInTheDocument();
    expect(within(asr).getByText("31.0%")).toBeInTheDocument(); // golden WER

    const steps = screen.getByRole("region", { name: "AI steps" });
    expect(within(steps).getByText("Action extraction")).toBeInTheDocument();
    expect(within(steps).getByText("1 call")).toBeInTheDocument();

    const cost = screen.getByRole("region", { name: "Cost" });
    expect(within(cost).getByText("42 s compute")).toBeInTheDocument(); // no on-prem rate: time
    expect(within(cost).getByText(/₹4.40: API-equivalent estimate \(subscription — not actually charged\)/)).toBeInTheDocument();
    expect(within(cost).queryByText(/Rate not set/)).not.toBeInTheDocument();

    const quality = screen.getByRole("region", { name: "Quality" });
    expect(within(quality).getByText("3 supported · 1 partial · 1 unsupported")).toBeInTheDocument();
    expect(within(quality).getByText("1 confirmed · 1 rejected · 0 pending")).toBeInTheDocument();
    expect(within(quality).getByText(/transcript: 2 \(14 characters changed\)/)).toBeInTheDocument();

    expect(screen.getByRole("region", { name: "Timeline" })).toHaveTextContent("(5 min 0 s)");
  });

  it("says when a meeting is not in the golden set and has no AI calls", () => {
    render(
      <MeetingMetricsView
        m={{ ...MEETING, ai_steps: [], transcription: { ...MEETING.transcription, golden: null, speakers: null } }}
      />,
    );
    expect(screen.getByText("Not in the verified golden set.")).toBeInTheDocument();
    expect(screen.getByText("No AI calls for this meeting yet.")).toBeInTheDocument();
    expect(screen.getByText("not diarized yet")).toBeInTheDocument();
  });
  it("shows how long each part took: transcription with memory and threads, then every later stage", () => {
    const speed = {
      audio_ms: 3_600_000, transcribe_ms: 1_500_000, recognition_ms: 1_200_000, real_time_factor: 0.333,
      peak_memory_mb: 9216, threads: 16, speakers_ms: 90_000, screening_ms: 4_000, summary_ms: 120_000, action_points_ms: 60_000,
    };  // prettier-ignore
    render(<MeetingMetricsView m={{ ...MEETING, speed }} />);
    const card = screen.getByRole("region", { name: "Speed" });
    expect(card).toHaveTextContent(/Audio length\s*1 h 0 min/);
    expect(card).toHaveTextContent(/Time to transcribe\s*25 min/);
    expect(card).toHaveTextContent(/Real-time factor\s*0\.33×/);
    expect(card).toHaveTextContent(/Peak memory\s*9\.0 GB/);
    expect(card).toHaveTextContent(/CPU threads\s*16/);
    expect(card).toHaveTextContent(/Speakers and voice matching\s*1 min 30 s/);
    expect(card).toHaveTextContent(/Summary\s*2 min/);
    expect(card).toHaveTextContent(/Action points\s*1 min/);
  });
});

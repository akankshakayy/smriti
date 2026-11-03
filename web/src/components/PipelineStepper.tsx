import { Check, FileAudio, FileText, Lock, MessagesSquare, Sparkles, X } from "lucide-react";
import type { ReactNode } from "react";

import type { Conversation, ConversationStatus, StageName } from "../api/types";
import { stageOf } from "../lib/status";

interface Step {
  label: string;
  icon: ReactNode;
  state: "done" | "current" | "todo" | "failed";
}

/** Where the meeting is in the pipeline. Stages not built yet are shown as upcoming,
 *  never as done; a stage whose newest job failed is shown as failed. */
export function PipelineStepper({
  conversation,
  trackCount,
  jobs,
}: {
  conversation: Conversation;
  trackCount: number;
  jobs?: ConversationStatus;
}) {
  const closed = Boolean(conversation.recording_completed_at);
  const unlessFailed = (stage: StageName, state: Step["state"]): Step["state"] =>
    stageOf(jobs, stage)?.state === "failed" ? "failed" : state;
  const steps: Step[] = [
    { label: "Audio uploaded", icon: <FileAudio size={18} />, state: trackCount > 0 ? "done" : "current" },
    {
      label: "Recording closed",
      icon: <Lock size={18} />,
      state: closed ? "done" : trackCount > 0 ? "current" : "todo",
    },
    {
      label: "Transcribed",
      icon: <FileText size={18} />,
      state: unlessFailed("transcribe", conversation.has_transcript ? "done" : closed ? "current" : "todo"),
    },
    {
      label: "Speakers",
      icon: <MessagesSquare size={18} />,
      state: unlessFailed("diarize", conversation.has_speakers ? "done" : conversation.has_transcript ? "current" : "todo"),
    },
    {
      label: "Summary",
      icon: <Sparkles size={18} />,
      state: unlessFailed("summarize", conversation.has_summary ? "done" : conversation.has_speakers ? "current" : "todo"),
    },
  ];

  return (
    <ol className="stepper" aria-label="Processing steps" style={{ listStyle: "none", padding: 0 }}>
      {steps.map((step) => (
        <li key={step.label} className={`step ${step.state}`}>
          <div className="step-dot">
            {step.state === "done" ? (
              <Check size={20} strokeWidth={3} />
            ) : step.state === "failed" ? (
              <X size={20} strokeWidth={3} />
            ) : (
              step.icon
            )}
          </div>
          <span>
            {step.label}
            {step.state === "failed" && <span className="sr-only"> (failed)</span>}
          </span>
        </li>
      ))}
    </ol>
  );
}

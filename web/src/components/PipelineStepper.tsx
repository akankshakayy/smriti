import { Check, FileAudio, FileText, Lock, MessagesSquare, Sparkles } from "lucide-react";
import type { ReactNode } from "react";

import type { Conversation } from "../api/types";

interface Step {
  label: string;
  icon: ReactNode;
  state: "done" | "current" | "todo" | "later";
}

/** Where the meeting is in the pipeline. Stages not built yet are shown as upcoming,
 *  never as done. */
export function PipelineStepper({ conversation, trackCount }: { conversation: Conversation; trackCount: number }) {
  const closed = Boolean(conversation.recording_completed_at);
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
      state: conversation.has_transcript ? "done" : closed ? "current" : "todo",
    },
    {
      label: "Speakers",
      icon: <MessagesSquare size={18} />,
      state: conversation.has_speakers ? "done" : conversation.has_transcript ? "current" : "todo",
    },
    { label: "Summary", icon: <Sparkles size={18} />, state: "later" },
  ];

  return (
    <ol className="stepper" aria-label="Processing steps" style={{ listStyle: "none", padding: 0 }}>
      {steps.map((step) => (
        <li key={step.label} className={`step ${step.state}`}>
          <div className="step-dot">{step.state === "done" ? <Check size={20} strokeWidth={3} /> : step.icon}</div>
          <span>
            {step.label}
            {step.state === "later" && <span className="faint" style={{ display: "block", fontSize: 11 }}>coming soon</span>}
          </span>
        </li>
      ))}
    </ol>
  );
}

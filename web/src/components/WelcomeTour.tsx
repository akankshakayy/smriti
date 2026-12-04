import { ArrowRight, ListChecks, MessageCircleQuestion, Mic, Quote } from "lucide-react";
import { type ReactNode, useState } from "react";

import { Modal } from "./ui";

const STEPS: { title: string; text: string; icon: ReactNode }[] = [
  { title: "Record or upload", icon: <Mic size={26} />,
    text: "Start a meeting from My Smriti or Conversations. A red dot shows while Smriti is recording, always." },
  { title: "Read the transcript first", icon: <Quote size={26} />,
    text: "Each meeting opens on its transcript. Tabs above it show the summary, decisions, commitments and action points; every point cites the lines it rests on." },
  { title: "Track what you owe", icon: <ListChecks size={26} />,
    text: "Action points list what is yours and what waits on you. Smriti never sets a binding deadline: you accept or change the ones it suggests." },
  { title: "Ask about past meetings", icon: <MessageCircleQuestion size={26} />,
    text: "Ask a question and get an answer with sources, only from meetings you can open. Press / to search anything." },
];  // prettier-ignore

export const tourKey = (userId: string) => `smriti.tour.${userId}`;

/** A short first-run tour (14.14): shown once per person on this browser; Settings > Help shows it again. */
export function WelcomeTour({ onClose }: { onClose: () => void }) {
  const [step, setStep] = useState(0);
  const s = STEPS[step];
  const last = step === STEPS.length - 1;
  return (
    <Modal title="Welcome to Smriti" onClose={onClose}>
      <div className="tour">
        <div className="tour-icon" aria-hidden>{s.icon}</div>
        <h3 className="tour-title">{s.title}</h3>
        <p className="tour-text">{s.text}</p>
        <div className="tour-dots" aria-label={`Step ${step + 1} of ${STEPS.length}`}>
          {STEPS.map((_, i) => <span key={i} className={i === step ? "on" : undefined} />)}
        </div>
        <div className="row" style={{ gap: 10, justifyContent: "space-between", flexWrap: "wrap" }}>
          <button type="button" className="btn btn-ghost" onClick={onClose}>Skip</button>
          <div className="row" style={{ gap: 8 }}>
            {step > 0 && <button type="button" className="btn" onClick={() => setStep(step - 1)}>Back</button>}
            <button type="button" className="btn btn-primary" onClick={() => (last ? onClose() : setStep(step + 1))}>
              {last ? "Start using Smriti" : <>Next <ArrowRight size={16} /></>}
            </button>
          </div>
        </div>
      </div>
    </Modal>
  );
}

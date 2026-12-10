/** The sign-in page's showpiece (14.20): a draggable before/after comparison and a
 *  feature accordion. Everything here is made-up sample data (design guide: never real
 *  meeting content on the landing page). The "screens" are small live renderings in the
 *  app's own styles rather than bitmap screenshots, so they follow light and dark mode,
 *  stay sharp and cost almost nothing on the first load. */
import {
  AudioLines,
  CalendarClock,
  ChevronDown,
  Languages,
  MessageCircleQuestion,
  ShieldCheck,
  Users,
} from "lucide-react";
import { useId, useState, type ReactNode } from "react";

/* ---------- Before / after ---------- */

const RAW_LINES: { t: string; who: string; text: string; lang?: "hi" }[] = [
  {
    t: "00:12",
    who: "Speaker 1",
    text: "Okay, let's start. पिछले हफ्ते का partner onboarding कहाँ तक पहुँचा?",
  },
  {
    t: "00:19",
    who: "Speaker 2",
    text: "Haan, Jaipur wale 40 partners live ho gaye, बाकी 12 का KYC pending है।",
  },
  {
    t: "00:31",
    who: "Speaker 1",
    text: "Theek hai. KYC wala Friday tak close kar sakte ho?",
  },
  { t: "00:36", who: "Speaker 2", text: "हाँ, मैं Friday तक कर दूँगी।", lang: "hi" },
  {
    t: "00:44",
    who: "Speaker 3",
    text: "Ek cheez: training video Hindi mein bhi chahiye, partners ne bola.",
  },
  {
    t: "00:52",
    who: "Speaker 1",
    text: "Agreed, we'll make the Hindi version first.",
  },
];

function Cite({ n }: { n: string }) {
  return <span className="ss-cite">{n}</span>;
}

function BeforePanel() {
  return (
    <div className="ba-panel ba-before">
      <div className="ba-label">Before: what was said</div>
      <ol className="ss-raw">
        {RAW_LINES.map((l, i) => (
          <li key={l.t}>
            <span className="ss-time">
              S{i + 1} · {l.t}
            </span>
            <span className="ss-who">{l.who}</span>
            <span lang={l.lang}>{l.text}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}

function AfterPanel() {
  return (
    <div className="ba-panel ba-after">
      <div className="ba-label">After: what Smriti keeps</div>
      <div className="ss-block">
        <div className="ss-kicker">Summary</div>
        <p>
          Jaipur onboarding: 40 partners are live; 12 are waiting on KYC.{" "}
          <Cite n="S2" />
        </p>
      </div>
      <div className="ss-block">
        <div className="ss-kicker">Decision</div>
        <p>
          Make the Hindi training video first. <Cite n="S5" /> <Cite n="S6" />
        </p>
      </div>
      <div className="ss-block">
        <div className="ss-kicker">Action points</div>
        <ul className="ss-actions">
          <li>
            <strong>Close KYC for the 12 pending partners</strong>
            <span className="ss-meta">
              Meera Sample ·{" "}
              <span className="pill pill-mint">Stated: Friday</span>{" "}
              <Cite n="S3" /> <Cite n="S4" />
            </span>
          </li>
          <li>
            <strong>Hindi training video</strong>
            <span className="ss-meta">
              Owner unknown ·{" "}
              <span className="pill pill-sun">
                Set by Smriti – please accept
              </span>{" "}
              <Cite n="S5" />
            </span>
          </li>
        </ul>
      </div>
    </div>
  );
}

/** Drag (or use the arrow keys) to compare. The divider is a native range input, so it
 *  works with a mouse, a finger, a keyboard and a screen reader. */
export function BeforeAfter() {
  const [split, setSplit] = useState(50);
  return (
    <figure className="ba" style={{ ["--split" as string]: `${split}%` }}>
      <div className="ba-stage">
        <BeforePanel />
        <AfterPanel />
        <div className="ba-divider" aria-hidden="true">
          <span className="ba-knob">
            <AudioLines size={16} />
          </span>
        </div>
        <input
          className="ba-range"
          type="range"
          min={15}
          max={85}
          value={split}
          onChange={(e) => setSplit(Number(e.target.value))}
          aria-label="Compare the raw transcript with what Smriti keeps"
          aria-valuetext={`${100 - split}% summary shown`}
        />
      </div>
      <figcaption className="faint">
        Sample meeting, made up for this page. Drag to compare.
      </figcaption>
    </figure>
  );
}

/* ---------- Feature accordion ---------- */

type Feature = {
  key: string;
  icon: ReactNode;
  title: string;
  text: string;
  screen: ReactNode;
};

const FEATURES: Feature[] = [
  {
    key: "languages",
    icon: <Languages size={20} />,
    title: "Hindi, English and Hinglish",
    text: "Every word is transcribed as it was said, in either script, and you can read it in Roman letters too.",
    screen: (
      <div className="ss-screen">
        <div className="ss-tabs">
          <span className="ss-tab">Original</span>
          <span className="ss-tab is-on">Roman</span>
        </div>
        <p className="ss-line">
          <span className="ss-who">Meera Sample</span> Haan, main Friday tak kar
          doongi.
        </p>
        <p className="ss-line">
          <span className="ss-who">Speaker 3</span> Training video Hindi mein
          bhi chahiye.
        </p>
      </div>
    ),
  },
  {
    key: "speakers",
    icon: <Users size={20} />,
    title: "Speakers named only when sure",
    text: "Smriti suggests a name only when the voice clearly matches someone who chose to enrol. A person confirms it.",
    screen: (
      <div className="ss-screen">
        <div className="ss-row">
          <span className="ss-avatar">2</span>
          <span>
            <strong>Speaker 2</strong>
            <span className="ss-meta">
              Suggested: Meera Sample · clear match
            </span>
          </span>
        </div>
        <div className="ss-buttons">
          <span className="ss-btn is-primary">Accept</span>
          <span className="ss-btn">Not this person</span>
        </div>
      </div>
    ),
  },
  {
    key: "summaries",
    icon: <AudioLines size={20} />,
    title: "Summaries that cite every point",
    text: "Every point, decision and commitment links to the lines it came from. No evidence means it says “unknown”.",
    screen: (
      <div className="ss-screen">
        <div className="ss-kicker">Commitment</div>
        <p className="ss-line">
          Meera will close the pending KYC by Friday. <Cite n="S3" />{" "}
          <Cite n="S4" />
        </p>
        <p className="ss-line faint">Owner: unknown · Due: unknown</p>
      </div>
    ),
  },
  {
    key: "deadlines",
    icon: <CalendarClock size={20} />,
    title: "Action points with honest deadlines",
    text: "A deadline always shows where it came from: said in the meeting, set by a person, or suggested by Smriti for you to accept.",
    screen: (
      <div className="ss-screen">
        <p className="ss-line">
          <strong>Close KYC</strong>{" "}
          <span className="pill pill-mint">Stated: Friday</span>
        </p>
        <p className="ss-line">
          <strong>Hindi training video</strong>{" "}
          <span className="pill pill-sun">Set by Smriti – please accept</span>
        </p>
      </div>
    ),
  },
  {
    key: "ask",
    icon: <MessageCircleQuestion size={20} />,
    title: "Ask about any past meeting",
    text: "Ask in your own words and get an answer with its sources, only from meetings you are allowed to open.",
    screen: (
      <div className="ss-screen">
        <p className="ss-line">
          <strong>When is the Jaipur KYC due?</strong>
        </p>
        <p className="ss-line">
          Friday, said by Meera in the weekly ops sync. <Cite n="S4" />
        </p>
      </div>
    ),
  },
  {
    key: "private",
    icon: <ShieldCheck size={20} />,
    title: "Private by design",
    text: "Recordings stay on your organization's own servers. Every read and change is audited, and admins cannot read meetings.",
    screen: (
      <div className="ss-screen">
        <p className="ss-line">
          <span className="pill pill-violet">On-premises</span>{" "}
          <span className="pill pill-violet">Audited</span>
        </p>
        <p className="ss-line faint">
          Recording is always visible while it runs.
        </p>
      </div>
    ),
  },
];

export function FeatureAccordion() {
  const [open, setOpen] = useState(FEATURES[0].key);
  const base = useId();
  return (
    <div className="features">
      {FEATURES.map((f) => {
        const isOpen = open === f.key;
        const panel = `${base}-${f.key}`;
        return (
          <div key={f.key} className={`feature${isOpen ? " is-open" : ""}`}>
            <h3 className="feature-head">
              <button
                type="button"
                className="feature-toggle"
                aria-expanded={isOpen}
                aria-controls={panel}
                onClick={() => setOpen(isOpen ? "" : f.key)}
              >
                <span className="feature-icon" aria-hidden="true">
                  {f.icon}
                </span>
                <span className="feature-title">{f.title}</span>
                <ChevronDown
                  size={18}
                  className="feature-chevron"
                  aria-hidden="true"
                />
              </button>
            </h3>
            {isOpen && (
              <div id={panel} className="feature-body tab-enter">
                <p>{f.text}</p>
                <div
                  role="img"
                  aria-label={`Sample screen: ${f.title}`}
                  className="feature-screen"
                >
                  {f.screen}
                </div>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

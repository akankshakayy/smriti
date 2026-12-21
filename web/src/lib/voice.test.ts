import { vi } from "vitest";
import { languageOf, localVoice, quotedTitle, sameName, setRecordingActive, speak } from "./voice";

const voice = (name: string, lang: string, localService: boolean) =>
  ({ name, lang, localService, default: false, voiceURI: name }) as SpeechSynthesisVoice;

describe("voice helpers (18.11, 18.13)", () => {
  it("speaks Devanagari in Hindi and the rest in English", () => {
    expect(languageOf("रिकॉर्डिंग शुरू करूँ?")).toBe("hi");
    expect(languageOf("Shall I start?")).toBe("en");
  });

  it("uses only the device's own voices, never a network voice", () => {
    const voices = [voice("Google हिन्दी", "hi-IN", false), voice("Lekha", "hi-IN", true), voice("Google US", "en-US", false)];
    expect(localVoice("hi", voices)?.name).toBe("Lekha");
    expect(localVoice("en", voices)).toBeNull(); // only a network English voice: text only
    expect(localVoice("en", [voice("Rishi", "en-IN", true), voice("Daniel", "en-GB", true)])?.name).toBe("Rishi");
  });

  it("accepts a spoken meeting name close to the title, not another meeting", () => {
    expect(sameName("budget review", "Budget Review")).toBe(true);
    expect(sameName("budget reviews", "Budget Review")).toBe(true);
    expect(sameName("weekly sync", "Budget Review")).toBe(false);
    expect(sameName("", "Budget Review")).toBe(false);
  });

  it("finds the title in a confirmation card", () => {
    expect(quotedTitle("Delete “Old standup” and everything made from it, for good")).toBe("Old standup");
    expect(quotedTitle("Switch to dark theme")).toBeNull();
  });

  it("never speaks while a recording runs", async () => {
    const spoken = vi.fn();
    Object.defineProperty(window, "speechSynthesis", {
      configurable: true,
      value: { getVoices: () => [voice("Rishi", "en-IN", true)], speak: spoken, cancel: vi.fn() },
    });
    setRecordingActive(true);
    expect(await speak("Shall I start?")).toBe(false);
    expect(spoken).not.toHaveBeenCalled();
    setRecordingActive(false);
  });
});

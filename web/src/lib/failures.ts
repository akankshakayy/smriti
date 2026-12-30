/** Why a step of a meeting failed, in plain words (backend pipeline/failures.py). */
const WORDS: Record<string, string> = {
  worker_stopped: "The program doing this step stopped in the middle, every time it was tried.",
  time_limit: "This step took longer than it is allowed to, so it was stopped.",
  separation_crashed: "The speaker separation could not handle a part of this recording.",
  audio_unreadable: "The recording could not be read as sound.",
  ai_unavailable: "The AI service that writes this did not answer.",
  other: "An unexpected error stopped this step.",
};

export function failureReason(code: unknown): string {
  return WORDS[String(code)] ?? WORDS.other;
}

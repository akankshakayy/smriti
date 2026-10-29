// The backend accepts these audio types (recordings/router.py AUDIO_EXTENSIONS).
const BY_EXTENSION: Record<string, string> = {
  wav: "audio/wav",
  flac: "audio/flac",
  ogg: "audio/ogg",
  opus: "audio/opus",
  webm: "audio/webm",
  mp3: "audio/mpeg",
  m4a: "audio/mp4",
  mp4: "audio/mp4",
};

export const ACCEPTED_AUDIO = Object.keys(BY_EXTENSION)
  .map((ext) => `.${ext}`)
  .join(",");

/** The audio content type to upload `file` as, or null if unsupported.
 *  Browsers label audio-only .mp4/.webm as video/*, and some types as empty. */
export function audioMime(file: Pick<File, "name" | "type">): string | null {
  const type = file.type.toLowerCase();
  if (type.startsWith("audio/") && Object.values(BY_EXTENSION).includes(type)) return type;
  if (type === "audio/x-wav" || type === "audio/wave") return "audio/wav";
  if (type === "audio/x-m4a") return "audio/mp4";
  const ext = file.name.toLowerCase().split(".").pop() ?? "";
  return BY_EXTENSION[ext] ?? null;
}

/** `file` relabelled with its audio content type, ready to upload. */
export function asAudioFile(file: File): File | null {
  const mime = audioMime(file);
  if (!mime) return null;
  return file.type === mime ? file : new File([file], file.name, { type: mime });
}

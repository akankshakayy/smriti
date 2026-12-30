/** Keeps the screen on while recording (plan 12.10): Screen Wake Lock, in Chrome, Edge and
 *  Safari 16.4+. The browser drops the lock whenever the page is hidden, so it is asked
 *  for again each time the page is shown. It cannot stop a closed lid or the lock button. */

interface Sentinel {
  release(): Promise<void>;
  addEventListener?(type: "release", listener: () => void): void;
}

export class ScreenAwake {
  private lock?: Sentinel;
  private wanted = false;

  /** `onChange(held)`: whether the screen is being kept on right now. */
  constructor(private readonly onChange: (held: boolean) => void = () => {}) {}

  static get supported(): boolean {
    return typeof navigator !== "undefined" && "wakeLock" in navigator && Boolean(navigator.wakeLock);
  }

  start(): void {
    if (this.wanted) return;
    this.wanted = true;
    document.addEventListener("visibilitychange", this.again);
    void this.ask();
  }

  stop(): void {
    this.wanted = false;
    document.removeEventListener("visibilitychange", this.again);
    const lock = this.lock;
    this.lock = undefined;
    void lock?.release().catch(() => {});
    this.onChange(false);
  }

  private again = () => {
    if (document.visibilityState === "visible" && !this.lock) void this.ask();
  };

  private async ask(): Promise<void> {
    if (!ScreenAwake.supported) return this.onChange(false);
    try {
      const lock = (await navigator.wakeLock.request("screen")) as unknown as Sentinel;
      if (!this.wanted || this.lock) {
        void lock.release().catch(() => {});
        return;
      }
      this.lock = lock;
      lock.addEventListener?.("release", () => {
        if (this.lock !== lock) return;
        this.lock = undefined;
        this.onChange(false);
        this.again();
      });
      this.onChange(true);
    } catch {
      this.onChange(false); // battery saver, or the page is hidden
    }
  }
}

/** A phone or tablet: switching apps or locking it stops the microphone. */
export function isPhone(): boolean {
  if (typeof navigator === "undefined") return false;
  return (
    /Android|iPhone|iPad|iPod/i.test(navigator.userAgent) ||
    (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1) // iPad as "Mac"
  );
}

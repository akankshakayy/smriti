/**
 * Uploads a recording in chunks while it is being made (plan 12.8).
 *
 * Each chunk is sent as soon as MediaRecorder hands it over, with its SHA-256 so
 * the server can check it. Chunks go one at a time, in order. A failed send is
 * retried with backoff, forever, until it succeeds or the uploader is stopped.
 * Re-sending a chunk the server already has is harmless. `resume()` asks the
 * server which chunks it holds, so an interrupted upload carries on where it
 * stopped. If the tab crashes, at most the chunk in flight (and any queued behind
 * it while offline) is lost.
 */

export interface ChunkApi {
  put(index: number, data: Blob, sha256: string): Promise<void>;
  received(): Promise<number[]>;
}

export interface UploaderState {
  uploaded: number;
  pending: number;
  /** The last error, while retrying; cleared on the next success. */
  error?: string;
}

export async function sha256Hex(data: Blob): Promise<string> {
  const buffer = await data.arrayBuffer();
  const digest = await crypto.subtle.digest("SHA-256", buffer);
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

export class ChunkUploader {
  private queue: { index: number; data: Blob }[] = [];
  private have = new Set<number>();
  private running = false;
  private stopped = false;
  private refused?: Error;
  private drained: { resolve: () => void; reject: (e: Error) => void }[] = [];
  private next = 0;
  state: UploaderState = { uploaded: 0, pending: 0 };

  constructor(
    private readonly api: ChunkApi,
    private readonly onState: (state: UploaderState) => void = () => {},
    private readonly backoffMs: (attempt: number) => number = (n) => Math.min(30_000, 500 * 2 ** n),
  ) {}

  /** Learn what the server already holds; new chunks are numbered after it. */
  async resume(): Promise<number> {
    this.have = new Set(await this.api.received());
    this.state = { ...this.state, uploaded: this.have.size };
    this.next = this.have.size ? Math.max(...this.have) + 1 : 0;
    this.emit();
    return this.next;
  }

  /** The index the next chunk will get. */
  get nextIndex(): number {
    return this.next;
  }

  /** Queue the next chunk (in recording order). */
  add(data: Blob): number {
    const index = this.next++;
    if (data.size > 0) {
      this.queue.push({ index, data });
      this.state = { ...this.state, pending: this.queue.length };
      this.emit();
      void this.pump();
    }
    return index;
  }

  /** Resolves once every queued chunk is on the server. */
  flush(): Promise<void> {
    if (this.refused) return Promise.reject(this.refused);
    if (!this.running && this.queue.length === 0) return Promise.resolve();
    return new Promise((resolve, reject) => this.drained.push({ resolve, reject }));
  }

  stop(): void {
    this.stopped = true;
  }

  /** How many chunks the recording has (for finalize). */
  get count(): number {
    return this.next;
  }

  private emit() {
    this.onState(this.state);
  }

  private async pump(): Promise<void> {
    if (this.running) return;
    this.running = true;
    while (this.queue.length && !this.stopped) {
      const { index, data } = this.queue[0];
      if (!this.have.has(index)) {
        const sha = await sha256Hex(data);
        for (let attempt = 0; !this.stopped; attempt++) {
          try {
            await this.api.put(index, data, sha);
            this.state = { ...this.state, error: undefined };
            break;
          } catch (err) {
            this.state = { ...this.state, error: (err as Error).message };
            this.emit();
            if ((err as { status?: number }).status === 409) {
              // Another recorder already saved a part with this number: trying again
              // never helps. `flush` fails, and the page offers what was saved.
              this.refused = err as Error;
              this.stopped = true;
              break;
            }
            await sleep(this.backoffMs(attempt));
          }
        }
        if (this.stopped) break;
        this.have.add(index);
      }
      this.queue.shift();
      this.state = { ...this.state, uploaded: this.have.size, pending: this.queue.length };
      this.emit();
    }
    this.running = false;
    const waiting = this.refused || this.queue.length === 0 ? this.drained.splice(0) : [];
    waiting.forEach((w) => (this.refused ? w.reject(this.refused) : w.resolve()));
  }
}

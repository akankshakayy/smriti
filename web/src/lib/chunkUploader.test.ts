import { ChunkUploader, sha256Hex } from "./chunkUploader";

const blob = (text: string) => new Blob([text], { type: "audio/webm" });
// SHA-256 of the test strings (precomputed: browser code has no node:crypto).
const SHA: Record<string, string> = {
  one: "7692c3ad3540bb803c020b3aee66cd8887123234ea0c6e7143c0add73ff431ed",
  two: "3fc4ccfe745870e2c0d99f71f30ff0656c8dedd41cc1d7d3d376b0dbe685e2f3",
};
const sha = (text: string) => SHA[text];

describe("ChunkUploader", () => {
  it("sends chunks in order, each with its SHA-256", async () => {
    const sent: [number, string, string][] = [];
    const up = new ChunkUploader({
      put: async (i, data, digest) => void sent.push([i, await data.text(), digest]),
      received: async () => [],
    });
    up.add(blob("one"));
    up.add(blob("two"));
    await up.flush();
    expect(sent).toEqual([
      [0, "one", sha("one")],
      [1, "two", sha("two")],
    ]);
    expect(up.count).toBe(2);
    expect(up.state).toMatchObject({ uploaded: 2, pending: 0 });
    expect(await sha256Hex(blob("one"))).toBe(sha("one"));
  });

  it("retries a failed chunk until it is stored, keeping the order", async () => {
    const sent: number[] = [];
    let failures = 2;
    const states: (string | undefined)[] = [];
    const up = new ChunkUploader(
      {
        put: async (i) => {
          if (i === 0 && failures-- > 0) throw new Error("network down");
          sent.push(i);
        },
        received: async () => [],
      },
      (s) => states.push(s.error),
      () => 0,
    );
    up.add(blob("a"));
    up.add(blob("b"));
    await up.flush();
    expect(sent).toEqual([0, 1]);
    expect(states).toContain("network down");
    expect(up.state.error).toBeUndefined();
  });

  it("resumes after what the server already holds", async () => {
    const sent: number[] = [];
    const up = new ChunkUploader({ put: async (i) => void sent.push(i), received: async () => [0, 1, 2] });
    expect(await up.resume()).toBe(3);
    expect(up.state.uploaded).toBe(3);
    up.add(blob("d"));
    await up.flush();
    expect(sent).toEqual([3]);
    expect(up.count).toBe(4);
  });

  it("gives up when the server holds other data for a part, instead of retrying for ever", async () => {
    const put = vi.fn(async () => {
      throw Object.assign(new Error("chunk 0 was already received with other data"), { status: 409 });
    });
    const up = new ChunkUploader({ put, received: async () => [] }, () => {}, () => 0);
    up.add(blob("other"));
    await expect(up.flush()).rejects.toThrow("already received");
    await expect(up.flush()).rejects.toThrow("already received");
    expect(put).toHaveBeenCalledTimes(1);
  });

  it("skips empty chunks and resolves flush when idle", async () => {
    const put = vi.fn(async () => {});
    const up = new ChunkUploader({ put, received: async () => [] });
    up.add(new Blob([]));
    await up.flush();
    expect(put).not.toHaveBeenCalled();
  });
});

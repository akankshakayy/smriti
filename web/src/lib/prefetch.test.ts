import { prefetchForPath, takeConversation } from "./prefetch";

const ID = "6ce9e230-7a1b-4c2d-9e3f-0123456789ab";

function stubFetch() {
  const calls: string[] = [];
  vi.stubGlobal("fetch", vi.fn((url: string) => {
    calls.push(String(url));
    return Promise.resolve(new Response(JSON.stringify({ id: ID, title: "Weekly ops sync" }), {
      status: 200, headers: { "Content-Type": "application/json" },
    }));
  }));
  return calls;
} // prettier-ignore

describe("first-load prefetch", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("asks for an opened meeting once and hands the answer to the page once", async () => {
    const calls = stubFetch();
    prefetchForPath(`/conversations/${ID}`);
    expect(calls).toHaveLength(1);
    await expect(takeConversation(ID)).resolves.toMatchObject({
      title: "Weekly ops sync",
    });
    expect(calls).toHaveLength(1); // the prefetched answer
    await takeConversation(ID);
    expect(calls).toHaveLength(2); // later loads ask again (fresh after edits)
  });

  it("does nothing for other pages and never serves another meeting", async () => {
    const calls = stubFetch();
    prefetchForPath("/actions");
    prefetchForPath(`/conversations/${ID}/extra`);
    expect(calls).toHaveLength(0);
    prefetchForPath(`/conversations/${ID}`);
    await takeConversation("00000000-0000-0000-0000-000000000000");
    expect(calls).toHaveLength(2);
    expect(calls[1]).toContain(
      "/conversations/00000000-0000-0000-0000-000000000000",
    );
  });
});

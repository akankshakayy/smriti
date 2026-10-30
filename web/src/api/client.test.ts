import { request, tokens } from "./client";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

const TOKENS = { access_token: "new-access", refresh_token: "new-refresh", token_type: "bearer", expires_in: 900 };

describe("api client", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    sessionStorage.clear();
    tokens.set({ ...TOKENS, access_token: "old-access", refresh_token: "old-refresh" });
    fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => vi.unstubAllGlobals());

  it("refreshes once on 401 and retries with the new token", async () => {
    fetchMock
      .mockResolvedValueOnce(json(401, { detail: "expired" }))
      .mockResolvedValueOnce(json(200, TOKENS))
      .mockResolvedValueOnce(json(200, [{ id: "c1" }]));

    await expect(request("/conversations")).resolves.toEqual([{ id: "c1" }]);

    const [, refreshCall, retry] = fetchMock.mock.calls;
    expect(refreshCall[0]).toBe("/api/auth/refresh");
    expect(JSON.parse(refreshCall[1].body)).toEqual({ refresh_token: "old-refresh" });
    expect(retry[1].headers.Authorization).toBe("Bearer new-access");
    expect(sessionStorage.getItem("smriti.refresh")).toBe("new-refresh");
  });

  it("signs out when the refresh token is rejected", async () => {
    const signedIn: boolean[] = [];
    const stop = tokens.onChange((value) => signedIn.push(value));
    fetchMock.mockResolvedValueOnce(json(401, {})).mockResolvedValueOnce(json(401, { detail: "invalid refresh token" }));

    await expect(request("/conversations")).rejects.toMatchObject({ status: 401 });

    expect(tokens.accessToken).toBeNull();
    expect(sessionStorage.getItem("smriti.refresh")).toBeNull();
    expect(signedIn).toContain(false);
    stop();
  });

  it("shares one refresh between concurrent 401s", async () => {
    fetchMock.mockImplementation((url: string, init: RequestInit) => {
      if (url === "/api/auth/refresh") return Promise.resolve(json(200, TOKENS));
      const auth = (init.headers as Record<string, string>).Authorization;
      return Promise.resolve(auth === "Bearer new-access" ? json(200, { ok: true }) : json(401, {}));
    });

    await Promise.all([request("/a"), request("/b"), request("/c")]);

    expect(fetchMock.mock.calls.filter(([url]) => url === "/api/auth/refresh")).toHaveLength(1);
  });

  it("turns FastAPI validation errors into a readable message", async () => {
    fetchMock.mockResolvedValueOnce(json(422, { detail: [{ msg: "field required" }, { msg: "too short" }] }));
    await expect(request("/x")).rejects.toThrow("field required; too short");
  });
});

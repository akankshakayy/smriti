// HTTP client for the Smriti API. The access token lives only in memory; the
// refresh token in sessionStorage (gone when the tab closes). A 401 triggers one
// refresh-and-retry; concurrent 401s share a single refresh request.

import type { TokenResponse } from "./types";

// "/api" in development (the Vite proxy); "<base path>api" in a deployment served
// under a path, e.g. /smriti/api (smriti_backend.serve mounts the API at /api).
export const API_BASE = `${import.meta.env.BASE_URL}api`;
const REFRESH_KEY = "smriti.refresh";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/** FastAPI errors carry `detail`: a string, or a list of validation problems. */
export function errorMessage(body: unknown, fallback: string): string {
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail
        .map((d) => (d && typeof d === "object" && "msg" in d ? String(d.msg) : String(d)))
        .join("; ");
    }
  }
  return fallback;
}

function readStorage(): string | null {
  try {
    return sessionStorage.getItem(REFRESH_KEY);
  } catch {
    return null;
  }
}

function writeStorage(value: string | null): void {
  try {
    if (value === null) sessionStorage.removeItem(REFRESH_KEY);
    else sessionStorage.setItem(REFRESH_KEY, value);
  } catch {
    // Storage unavailable (private mode): the session just won't survive a reload.
  }
}

type Listener = (signedIn: boolean) => void;

class TokenStore {
  private access: string | null = null;
  private refreshing: Promise<boolean> | null = null;
  private listeners = new Set<Listener>();

  get accessToken(): string | null {
    return this.access;
  }

  get hasRefreshToken(): boolean {
    return readStorage() !== null;
  }

  set(tokens: TokenResponse): void {
    this.access = tokens.access_token;
    writeStorage(tokens.refresh_token);
    this.emit(true);
  }

  clear(): void {
    this.access = null;
    writeStorage(null);
    this.emit(false);
  }

  onChange(listener: Listener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /** Exchange the refresh token for new tokens. Resolves false if signed out. */
  refresh(): Promise<boolean> {
    if (!this.refreshing) {
      this.refreshing = this.doRefresh().finally(() => {
        this.refreshing = null;
      });
    }
    return this.refreshing;
  }

  private async doRefresh(): Promise<boolean> {
    const refreshToken = readStorage();
    if (!refreshToken) return false;
    const response = await fetch(`${API_BASE}/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refreshToken }),
    });
    if (!response.ok) {
      this.clear();
      return false;
    }
    this.set((await response.json()) as TokenResponse);
    return true;
  }

  private emit(signedIn: boolean): void {
    this.listeners.forEach((listener) => listener(signedIn));
  }
}

export const tokens = new TokenStore();

export interface RequestOptions {
  method?: string;
  json?: unknown;
  body?: BodyInit;
  headers?: Record<string, string>;
  query?: Record<string, string | number | undefined>;
  signal?: AbortSignal;
}

function buildUrl(path: string, query?: RequestOptions["query"]): string {
  const params = new URLSearchParams();
  Object.entries(query ?? {}).forEach(([key, value]) => {
    if (value !== undefined) params.set(key, String(value));
  });
  const qs = params.toString();
  return `${API_BASE}${path}${qs ? `?${qs}` : ""}`;
}

/** fetch with auth; refreshes once on 401. Throws ApiError on failure. */
export async function rawRequest(path: string, options: RequestOptions = {}): Promise<Response> {
  const send = () => {
    const headers: Record<string, string> = { ...(options.headers ?? {}) };
    if (tokens.accessToken) headers.Authorization = `Bearer ${tokens.accessToken}`;
    if (options.json !== undefined) headers["Content-Type"] = "application/json";
    return fetch(buildUrl(path, options.query), {
      method: options.method ?? "GET",
      headers,
      body: options.json !== undefined ? JSON.stringify(options.json) : options.body,
      signal: options.signal,
    });
  };

  let response = await send();
  if (response.status === 401 && (await tokens.refresh())) {
    response = await send();
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    if (response.status === 401) tokens.clear();
    throw new ApiError(response.status, errorMessage(body, `Request failed (${response.status})`));
  }
  return response;
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const response = await rawRequest(path, options);
  // Any change may change the sidebar's counts (14.12): the layout refreshes them.
  const method = (options.method ?? "GET").toUpperCase();
  if (method !== "GET" && !path.startsWith("/auth/") && !path.startsWith("/telemetry")) {
    window.dispatchEvent(new Event("smriti:counts"));
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

/** Multipart upload with progress (fetch cannot report upload progress). */
export function upload<T>(
  path: string,
  form: FormData,
  onProgress: (fraction: number) => void,
  method: "POST" | "PUT" = "POST",
): Promise<T> {
  const attempt = (): Promise<{ status: number; body: unknown }> =>
    new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open(method, buildUrl(path));
      if (tokens.accessToken) xhr.setRequestHeader("Authorization", `Bearer ${tokens.accessToken}`);
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) onProgress(event.loaded / event.total);
      };
      xhr.onload = () => {
        let body: unknown = null;
        try {
          body = JSON.parse(xhr.responseText);
        } catch {
          // Non-JSON error page.
        }
        resolve({ status: xhr.status, body });
      };
      xhr.onerror = () => reject(new ApiError(0, "Network error during upload"));
      xhr.send(form);
    });

  return attempt().then(async (result) => {
    if (result.status === 401 && (await tokens.refresh())) result = await attempt();
    if (result.status < 200 || result.status >= 300) {
      throw new ApiError(result.status, errorMessage(result.body, `Upload failed (${result.status})`));
    }
    return result.body as T;
  });
}

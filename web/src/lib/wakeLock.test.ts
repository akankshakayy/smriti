import { afterEach, expect, it, vi } from "vitest";

import { isPhone, ScreenAwake } from "./wakeLock";

const settle = () => new Promise((r) => setTimeout(r, 0));
function show(state: "visible" | "hidden") {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
  document.dispatchEvent(new Event("visibilitychange"));
}
afterEach(() => {
  vi.unstubAllGlobals();
  show("visible");
});

it("asks again when the page is shown again, and stops asking after the recording", async () => {
  const dropped: (() => void)[] = [];
  const request = vi.fn(() =>
    Promise.resolve({ release: () => Promise.resolve(), addEventListener: (_: string, f: () => void) => dropped.push(f) }),
  );
  vi.stubGlobal("navigator", { userAgent: "x", wakeLock: { request } });
  const held: boolean[] = [];
  const awake = new ScreenAwake((h) => held.push(h));
  awake.start();
  await settle();
  expect(request).toHaveBeenCalledTimes(1);
  show("hidden");
  dropped[0](); // the browser takes it back
  expect(held).toEqual([true, false]);
  show("visible");
  await settle();
  expect(request).toHaveBeenCalledTimes(2);
  expect(held).toEqual([true, false, true]);
  awake.stop();
  show("hidden");
  show("visible");
  await settle();
  expect(request).toHaveBeenCalledTimes(2);
});

it("says it is not held when refused or not supported", async () => {
  for (const wakeLock of [undefined, { request: () => Promise.reject(new Error("battery")) }]) {
    vi.stubGlobal("navigator", { userAgent: "x", wakeLock });
    const held: boolean[] = [];
    const awake = new ScreenAwake((h) => held.push(h));
    awake.start();
    await settle();
    expect(held).toEqual([false]);
    awake.stop();
  }
});

it("knows phones and tablets", () => {
  const is = (userAgent: string, maxTouchPoints = 0) => {
    vi.stubGlobal("navigator", { userAgent, maxTouchPoints });
    return isPhone();
  };
  expect(is("Mozilla/5.0 (Linux; Android 15; Pixel 9) Chrome/143 Mobile")).toBe(true);
  expect(is("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X)")).toBe(true);
  expect(is("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari", 5)).toBe(true);
  expect(is("Mozilla/5.0 (Windows NT 10.0; Win64; x64) Edg/143", 10)).toBe(false);
  expect(is("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari")).toBe(false);
});

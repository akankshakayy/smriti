import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { useSettled } from "./useSettled";

let finished: () => void;
beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("PerformanceObserver", class {
    constructor(callback: () => void) { finished = callback; }
    observe() {}
    disconnect() {}
  });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});
const pass = (ms: number) => act(() => void vi.advanceTimersByTime(ms));

it("waits until the page's requests are quiet", () => {
  const { result } = renderHook(() => useSettled());
  pass(300);
  finished();
  pass(300);
  finished();
  pass(300);
  expect(result.current).toBe(false);
  pass(100);
  expect(result.current).toBe(true);
});

it("never waits longer than three seconds on a page that keeps loading", () => {
  const { result } = renderHook(() => useSettled());
  for (let i = 0; i < 11; i++) { pass(250); finished(); }
  expect(result.current).toBe(false);
  pass(250);
  expect(result.current).toBe(true);
});

import { holdPage } from "./pageHold";
import { MIC_CHECK_MS, MicCheck } from "./recordingGuard";

describe("MicCheck", () => {
  it("is live at the first sound, silent after a few seconds without, and live again later", () => {
    const check = new MicCheck(0);
    expect(check.tick(1000, 0.001)).toBeUndefined();
    expect(check.tick(MIC_CHECK_MS, 0.001)).toBe("silent");
    expect(check.tick(MIC_CHECK_MS + 100, 0)).toBeUndefined(); // said once
    expect(check.tick(9000, 0.05)).toBe("live");
    expect(check.tick(60_000, 0)).toBeUndefined(); // a quiet moment later is not this check
  });
});

describe("holdPage", () => {
  it("holds links, tabs and back while recording, not new browser tabs, and lets go after", () => {
    document.body.innerHTML = `<a id="in" href="/actions">x</a><a id="new" href="/actions" target="_blank">x</a>
      <button id="tab" role="tab">x</button><button id="stop">x</button>`;
    const seen: string[] = [];
    const listener = (e: Event) => {
      e.preventDefault();
      seen.push((e.target as Element).id);
    };
    document.addEventListener("click", listener);
    const routed = vi.fn();
    window.addEventListener("popstate", routed);
    const held = vi.fn();
    const release = holdPage(held);
    for (const id of ["in", "new", "tab", "stop"]) document.getElementById(id)!.click();
    expect(seen).toEqual(["new", "stop"]);
    expect(held).toHaveBeenCalledTimes(2);
    window.dispatchEvent(new PopStateEvent("popstate"));
    expect(held).toHaveBeenCalledTimes(3);
    expect(routed).not.toHaveBeenCalled();
    release();
    document.getElementById("in")!.click();
    expect(seen).toEqual(["new", "stop", "in"]);
    document.removeEventListener("click", listener);
    window.removeEventListener("popstate", routed);
  });
});

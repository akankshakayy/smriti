import { useEffect, useRef } from "react";

/** A live, scrolling waveform while recording (14.19): one bar per ~60 ms of sound,
 *  newest on the right, drawn on a canvas from the recorder's AnalyserNode. Decoration
 *  for a visible "it is hearing you": the level meter and the recording indicator next
 *  to it carry the meaning, so it is hidden from screen readers. With
 *  prefers-reduced-motion it is not drawn at all. */
export const BAR_MS = 60;
export const BARS = 64;

/** The newest levels, oldest first, at most `max` (0..1 each). */
export function pushLevel(levels: number[], level: number, max = BARS): number[] {
  const next = [...levels, Math.max(0, Math.min(1, level))];
  return next.length > max ? next.slice(next.length - max) : next;
}

export function reducedMotion(): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

export function LiveWaveform({ analyser, height = 48 }: { analyser: AnalyserNode | null | undefined; height?: number }) {
  const canvas = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const el = canvas.current;
    const ctx = el?.getContext("2d");
    if (!el || !ctx || !analyser || reducedMotion()) return;
    const samples = new Float32Array(analyser.fftSize);
    let levels: number[] = [];
    let last = 0;
    let frame = 0;
    const draw = (now: number) => {
      frame = requestAnimationFrame(draw);
      if (now - last < BAR_MS) return;
      last = now;
      analyser.getFloatTimeDomainData(samples);
      let sum = 0;
      for (const x of samples) sum += x * x;
      levels = pushLevel(levels, Math.sqrt(sum / samples.length) * 5);
      const ratio = window.devicePixelRatio || 1;
      const width = el.clientWidth;
      if (el.width !== Math.round(width * ratio)) {
        el.width = Math.round(width * ratio);
        el.height = Math.round(height * ratio);
      }
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      ctx.clearRect(0, 0, width, height);
      ctx.fillStyle = getComputedStyle(el).getPropertyValue("--violet").trim() || "#0b4f3a";
      const step = width / BARS;
      const bar = Math.max(2, step * 0.6);
      levels.forEach((level, i) => {
        const h = Math.max(3, level * (height - 4));
        const x = width - (levels.length - i) * step;
        if (typeof ctx.roundRect === "function") {
          ctx.beginPath();
          ctx.roundRect(x, (height - h) / 2, bar, h, bar / 2);
          ctx.fill();
        } else ctx.fillRect(x, (height - h) / 2, bar, h); // older browsers
      });
    };
    frame = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(frame);
  }, [analyser, height]);

  if (!analyser || reducedMotion()) return null;
  return <canvas ref={canvas} className="live-waveform" style={{ height }} aria-hidden="true" data-testid="live-waveform" />;
}

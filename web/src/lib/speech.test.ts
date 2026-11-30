import { SpeechMeter, rms } from "./speech";

describe("SpeechMeter", () => {
  it("counts speech over the noise floor, not steady background noise", () => {
    const meter = new SpeechMeter();
    for (let i = 0; i < 50; i++) meter.update(0.02, 100); // 5 s of a steady fan
    const fan = meter.speechMs;
    for (let i = 0; i < 100; i++) meter.update(0.2, 100); // 10 s of talking
    expect(meter.speechMs - fan).toBe(10_000);
    expect(fan).toBeLessThan(1_000);
  });

  it("bridges short pauses between words but not long silences", () => {
    const meter = new SpeechMeter();
    meter.update(0.001, 100); // a quiet room
    meter.update(0.2, 100);
    meter.update(0.001, 100); // a 200 ms pause still counts
    meter.update(0.001, 100);
    for (let i = 0; i < 20; i++) meter.update(0.001, 100); // then 2 s of silence do not
    expect(meter.speechMs).toBe(400);
  });

  it("measures the level of a waveform", () => {
    expect(rms(new Float32Array([0.5, -0.5]))).toBeCloseTo(0.5);
    expect(rms(new Float32Array())).toBe(0);
  });
});

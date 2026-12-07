import { cropSquare, HEIC_FAILED, initialCrop, isHeif, panCrop, PhotoError, readPhoto, UNREADABLE } from "./photo";

// Profile photos (14.16): the pure parts. Real decoding is checked in a browser
// (qa/photo_check.py); jsdom has no image decoding.

const heicVi = vi.hoisted(() => ({ heicTo: vi.fn() }));
vi.mock("heic-to/csp", () => ({ heicTo: heicVi.heicTo }));

function ftyp(brand: string): Blob {
  return new Blob([new Uint8Array([0, 0, 0, 24]), "ftyp" + brand, new Uint8Array(16)]);
}

describe("photo", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("recognises HEIC by type, name or content (browsers often give no type)", async () => {
    expect(await isHeif(new File(["x"], "IMG_1.HEIC", { type: "" }))).toBe(true);
    expect(await isHeif(new File(["x"], "a", { type: "image/heif" }))).toBe(true);
    expect(await isHeif(ftyp("heic"))).toBe(true);
    expect(await isHeif(ftyp("mif1"))).toBe(true);
    expect(await isHeif(new File(["\xff\xd8\xff"], "a.jpg", { type: "image/jpeg" }))).toBe(false);
  });

  it("keeps the crop square inside the photo", () => {
    const crop = initialCrop(4032, 3024);
    expect(cropSquare(4032, 3024, crop)).toEqual({ x: 504, y: 0, size: 3024 });
    expect(cropSquare(4032, 3024, { ...crop, zoom: 2 }).size).toBe(1512);
    // Dragged far to the left: stops at the photo's right edge.
    const moved = panCrop(4032, 3024, crop, -10_000, 0, 280);
    expect(cropSquare(4032, 3024, moved)).toEqual({ x: 1008, y: 0, size: 3024 });
    // A portrait photo, zoomed in and dragged down: stops at the top.
    const up = panCrop(1000, 2000, { zoom: 2, cx: 500, cy: 1000 }, 0, 10_000, 280);
    expect(cropSquare(1000, 2000, up)).toEqual({ x: 250, y: 0, size: 500 });
  });

  it("refuses a file that is not an image with a plain message", async () => {
    await expect(readPhoto(new File(["%PDF"], "cv.pdf", { type: "application/pdf" }))).rejects.toThrow(UNREADABLE);
  });

  it("converts HEIC in the browser, and says how to pick a JPEG when it cannot", async () => {
    vi.stubGlobal("createImageBitmap", vi.fn(async (blob: Blob) => {
      if (blob.type !== "image/jpeg") throw new Error("cannot decode");
      return { width: 10, height: 20, close: () => undefined };
    }));  // prettier-ignore
    heicVi.heicTo.mockResolvedValueOnce(new Blob(["jpeg"], { type: "image/jpeg" }));
    const picture = await readPhoto(new File(["x"], "IMG_2.heic", { type: "image/heic" }));
    expect([picture.width, picture.height]).toEqual([10, 20]);
    expect(heicVi.heicTo).toHaveBeenCalledWith(expect.objectContaining({ type: "image/jpeg" }));

    heicVi.heicTo.mockRejectedValue(new Error("bad"));
    const failed = readPhoto(new File(["x"], "IMG_3.heic", { type: "image/heic" }));
    await expect(failed).rejects.toBeInstanceOf(PhotoError);
    await expect(readPhoto(new File(["x"], "IMG_3.heic", { type: "image/heic" }))).rejects.toThrow(HEIC_FAILED.slice(0, 40));
    // Converted, but still unreadable: the same plain message.
    heicVi.heicTo.mockResolvedValue(new Blob(["?"], { type: "image/png" }));
    await expect(readPhoto(new File(["x"], "IMG_4.heic", { type: "image/heic" }))).rejects.toThrow(HEIC_FAILED.slice(0, 40));
  });
});

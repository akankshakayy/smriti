/** Profile photos (plan 14.16): any normal photo from a phone or computer is read in the
 *  browser, cropped to a square the person chooses, scaled to 512×512 and saved as a
 *  JPEG under the server's limit, so what is uploaded is always small and supported.
 *
 *  - HEIC/HEIF (iPhone): converted here with heic-to (libheif, LGPL-3.0), loaded only
 *    when such a file is picked (its own file; see THIRD_PARTY_NOTICES.md).
 *  - The photo's own orientation (EXIF) is applied when it is read.
 *  - Anything the browser cannot read gives a plain message, never a silent failure. */

export const PHOTO_SIZE = 512;
/** Below the server's 256 KB, with room for the form around the file. */
export const PHOTO_MAX_BYTES = 240 * 1024;
/** What the file picker offers: camera and gallery on phones, HEIC on computers. */
export const PHOTO_ACCEPT = "image/*,.heic,.heif";

export class PhotoError extends Error {}

export const HEIC_FAILED =
  "This HEIC photo could not be opened here. Choose a JPEG instead (on an iPhone: Settings > Camera > Formats > Most Compatible, or share the photo as JPEG).";
export const UNREADABLE = "Unsupported format: choose a JPEG, PNG, WebP or HEIC photo.";

/** A HEIC/HEIF file, by its type, its name or its first bytes (browsers often give no type). */
export async function isHeif(file: Blob & { name?: string }): Promise<boolean> {
  if (/^image\/hei[cf]/i.test(file.type) || /\.hei[cf]$/i.test(file.name ?? "")) return true;
  const head = new Uint8Array(await file.slice(4, 12).arrayBuffer());
  const text = String.fromCharCode(...head);
  return text.startsWith("ftyp") && ["heic", "heix", "mif1", "msf1", "hevc", "hevx"].includes(text.slice(4));
}

/** A picture the browser can draw: an ImageBitmap (orientation applied) or an image element. */
export type Picture = { source: CanvasImageSource; width: number; height: number; close: () => void };

async function decode(blob: Blob): Promise<Picture> {
  if (typeof createImageBitmap === "function") {
    try {
      const bitmap = await createImageBitmap(blob, { imageOrientation: "from-image" });
      return { source: bitmap, width: bitmap.width, height: bitmap.height, close: () => bitmap.close() };
    } catch {
      // Some browsers refuse the options or the format here; try an image element.
    }
  }
  const url = URL.createObjectURL(blob);
  try {
    const img = new Image();
    img.decoding = "async";
    img.src = url;
    await img.decode();
    return { source: img, width: img.naturalWidth, height: img.naturalHeight, close: () => URL.revokeObjectURL(url) };
  } catch {
    URL.revokeObjectURL(url);
    throw new PhotoError(UNREADABLE);
  }
}

/** Read a picked file into something drawable; HEIC is converted first. */
export async function readPhoto(file: File): Promise<Picture> {
  if (await isHeif(file)) {
    try {
      return await decode(file); // Safari reads HEIC itself
    } catch {
      // Other browsers: convert.
    }
    try {
      const { heicTo } = await import("heic-to/csp");
      const jpeg = await heicTo({ blob: file, type: "image/jpeg", quality: 0.92 });
      return await decode(jpeg);
    } catch {
      throw new PhotoError(HEIC_FAILED);
    }
  }
  if (file.type && !file.type.startsWith("image/")) throw new PhotoError(UNREADABLE);
  return decode(file);
}

/** The square to keep, in the picture's pixels: `zoom` 1 = the largest square that
 *  fits; (cx, cy) its centre, kept inside the picture. */
export interface Crop {
  zoom: number;
  cx: number;
  cy: number;
}

export function initialCrop(width: number, height: number): Crop {
  return { zoom: 1, cx: width / 2, cy: height / 2 };
}

export function cropSquare(width: number, height: number, crop: Crop): { x: number; y: number; size: number } {
  const zoom = Math.min(Math.max(crop.zoom, 1), 8);
  const size = Math.min(width, height) / zoom;
  const half = size / 2;
  const cx = Math.min(Math.max(crop.cx, half), width - half);
  const cy = Math.min(Math.max(crop.cy, half), height - half);
  return { x: cx - half, y: cy - half, size };
}

/** A crop moved by (dx, dy) screen pixels in a preview `viewport` pixels wide, kept inside. */
export function panCrop(width: number, height: number, crop: Crop, dx: number, dy: number, viewport: number): Crop {
  const { size } = cropSquare(width, height, crop);
  const perPixel = size / viewport;
  const moved = { ...crop, cx: crop.cx - dx * perPixel, cy: crop.cy - dy * perPixel };
  const square = cropSquare(width, height, moved);
  return { ...moved, cx: square.x + square.size / 2, cy: square.y + square.size / 2 };
}

export function drawCrop(canvas: HTMLCanvasElement, picture: Picture, crop: Crop, size: number): void {
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new PhotoError(UNREADABLE);
  const { x, y, size: side } = cropSquare(picture.width, picture.height, crop);
  ctx.fillStyle = "#fff"; // transparent PNGs get a white background
  ctx.fillRect(0, 0, size, size);
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(picture.source, x, y, side, side, 0, 0, size, size);
}

function toBlob(canvas: HTMLCanvasElement, type: string, quality: number): Promise<Blob | null> {
  return new Promise((resolve) => canvas.toBlob(resolve, type, quality));
}

/** The chosen square as a 512×512 WebP (14.18; smaller for the same quality) under
 *  PHOTO_MAX_BYTES, or a JPEG where the browser cannot write WebP (it then hands back
 *  a PNG instead, which is checked by type). */
export async function exportPhoto(picture: Picture, crop: Crop): Promise<File> {
  const canvas = document.createElement("canvas");
  drawCrop(canvas, picture, crop, PHOTO_SIZE);
  for (const [type, name] of [["image/webp", "photo.webp"], ["image/jpeg", "photo.jpg"]] as const) {
    for (const quality of [0.9, 0.82, 0.72, 0.6, 0.45]) {
      const blob = await toBlob(canvas, type, quality);
      if (!blob || blob.type !== type) break; // this browser cannot write this format
      if (blob.size <= PHOTO_MAX_BYTES) return new File([blob], name, { type });
    }
  }
  throw new PhotoError("Photo too large: it could not be made small enough. Try another photo.");
}

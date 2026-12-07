import { Loader2, Minus, Plus } from "lucide-react";
import { type KeyboardEvent, type PointerEvent, useEffect, useRef, useState } from "react";

import { type Crop, type Picture, drawCrop, initialCrop, panCrop } from "../lib/photo";
import { ErrorAlert, Modal } from "./ui";

const VIEW = 280; // preview size in CSS pixels
const MAX_ZOOM = 4;

/** Choose the square to keep (14.16): drag the photo to move it, zoom with the slider,
 *  the buttons or the arrow keys (+/- to zoom). Nothing is uploaded until Save photo. */
export function PhotoCropper({
  picture,
  onSave,
  onClose,
}: {
  picture: Picture;
  onSave: (crop: Crop) => Promise<void>;
  onClose: () => void;
}) {
  const [crop, setCrop] = useState<Crop>(() => initialCrop(picture.width, picture.height));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const canvas = useRef<HTMLCanvasElement>(null);
  const drag = useRef<{ x: number; y: number } | null>(null);

  useEffect(() => {
    if (canvas.current) drawCrop(canvas.current, picture, crop, VIEW * Math.min(2, window.devicePixelRatio || 1));
  }, [picture, crop]);

  const zoomTo = (zoom: number) => setCrop((c) => ({ ...c, zoom: Math.min(MAX_ZOOM, Math.max(1, zoom)) }));
  const pan = (dx: number, dy: number) => setCrop((c) => panCrop(picture.width, picture.height, c, dx, dy, VIEW));

  function down(e: PointerEvent<HTMLCanvasElement>) {
    e.currentTarget.setPointerCapture?.(e.pointerId);
    drag.current = { x: e.clientX, y: e.clientY };
  }
  function move(e: PointerEvent<HTMLCanvasElement>) {
    if (!drag.current) return;
    pan(e.clientX - drag.current.x, e.clientY - drag.current.y);
    drag.current = { x: e.clientX, y: e.clientY };
  }
  function key(e: KeyboardEvent<HTMLCanvasElement>) {
    const step = 10;
    const moves: Record<string, [number, number]> = { ArrowLeft: [step, 0], ArrowRight: [-step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] };
    if (moves[e.key]) pan(...moves[e.key]);
    else if (e.key === "+" || e.key === "=") zoomTo(crop.zoom + 0.25);
    else if (e.key === "-") zoomTo(crop.zoom - 0.25);
    else return;
    e.preventDefault();
  }

  async function save() {
    setBusy(true);
    setError(undefined);
    try {
      await onSave(crop);
      onClose();
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <Modal title="Crop your photo" onClose={busy ? () => undefined : onClose}>
      <p className="faint" style={{ marginTop: 0 }}>Drag to move, zoom to fit your face in the square.</p>
      <div className="photo-crop">
        <canvas
          ref={canvas}
          className="photo-crop-view"
          style={{ width: VIEW, height: VIEW }}
          role="img"
          aria-label="Photo crop preview. Arrow keys move it, plus and minus zoom."
          tabIndex={0}
          onPointerDown={down}
          onPointerMove={move}
          onPointerUp={() => (drag.current = null)}
          onPointerCancel={() => (drag.current = null)}
          onKeyDown={key}
        />
        <div className="row photo-crop-zoom">
          <button type="button" className="btn btn-icon btn-ghost" aria-label="Zoom out" onClick={() => zoomTo(crop.zoom - 0.25)}>
            <Minus size={18} />
          </button>
          <input type="range" min={1} max={MAX_ZOOM} step={0.05} value={crop.zoom} aria-label="Zoom"
                 onChange={(e) => zoomTo(Number(e.target.value))} />
          <button type="button" className="btn btn-icon btn-ghost" aria-label="Zoom in" onClick={() => zoomTo(crop.zoom + 0.25)}>
            <Plus size={18} />
          </button>
        </div>
      </div>
      <ErrorAlert error={error} />
      <div className="row" style={{ justifyContent: "flex-end", gap: 10, flexWrap: "wrap" }}>
        <button type="button" className="btn" onClick={onClose} disabled={busy}>Cancel</button>
        <button type="button" className="btn btn-primary" onClick={() => void save()} disabled={busy}>
          {busy && <Loader2 size={15} className="spin" />} Save photo
        </button>
      </div>
    </Modal>
  );
}  // prettier-ignore

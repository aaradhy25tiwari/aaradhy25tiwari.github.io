"use client";

import { useEffect, useRef, useState } from "react";
import { Eraser, EyeOff, Loader2, RotateCcw, Upload } from "lucide-react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

type BlurCategory = "Registration Plate" | "Phone Number" | "Company Logo" | "Owner Name";

const BLUR_CATEGORIES: BlurCategory[] = [
  "Registration Plate",
  "Phone Number",
  "Company Logo",
  "Owner Name",
];

interface BlurRect {
  x: number;
  y: number;
  w: number;
  h: number;
  category: BlurCategory;
}

interface ImageBlurModalProps {
  file: File | null;
  open: boolean;
  onClose: () => void;
  onConfirm: (blurredFile: File) => Promise<void> | void;
}

export function ImageBlurModal({ file, open, onClose, onConfirm }: ImageBlurModalProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const imageRef = useRef<HTMLImageElement | null>(null);
  const [rects, setRects] = useState<BlurRect[]>([]);
  const [activeCategory, setActiveCategory] = useState<BlurCategory>("Registration Plate");
  const [draftRect, setDraftRect] = useState<BlurRect | null>(null);
  const [dragStart, setDragStart] = useState<{ x: number; y: number } | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const activePointerIdRef = useRef<number | null>(null);

  useEffect(() => {
    setRects([]);
    setDraftRect(null);
    setDragStart(null);
    setExportError(null);
    activePointerIdRef.current = null;
    imageRef.current = null;

    if (!file || !open) return;

    const objectUrl = URL.createObjectURL(file);
    const img = new window.Image();
    img.onload = () => {
      imageRef.current = img;
      const canvas = canvasRef.current;
      if (!canvas) return;
      const maxWidth = 760;
      const scale = img.width > maxWidth ? maxWidth / img.width : 1;
      canvas.width = Math.round(img.width * scale);
      canvas.height = Math.round(img.height * scale);
      drawCanvas(canvas, img, [], null);
    };
    img.src = objectUrl;

    return () => {
      URL.revokeObjectURL(objectUrl);
    };
  }, [file, open]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const img = imageRef.current;
    if (!canvas || !img) return;
    drawCanvas(canvas, img, rects, draftRect);
  }, [rects, draftRect]);

  const applyMosaicBlur = (
    ctx: CanvasRenderingContext2D,
    rx: number,
    ry: number,
    rw: number,
    rh: number
  ) => {
    const ix = Math.floor(rx);
    const iy = Math.floor(ry);
    const iw = Math.min(ctx.canvas.width - ix, Math.ceil(rw));
    const ih = Math.min(ctx.canvas.height - iy, Math.ceil(rh));
    if (iw <= 0 || ih <= 0) return;

    const imgData = ctx.getImageData(ix, iy, iw, ih);
    const data = imgData.data;
    const block = Math.max(8, Math.round(Math.min(iw, ih) / 5));

    for (let by = 0; by < ih; by += block) {
      for (let bx = 0; bx < iw; bx += block) {
        let r = 0, g = 0, b = 0, aSum = 0, count = 0;
        const maxY = Math.min(by + block, ih);
        const maxX = Math.min(bx + block, iw);
        for (let y = by; y < maxY; y++) {
          for (let x = bx; x < maxX; x++) {
            const idx = (y * iw + x) * 4;
            const alpha = data[idx + 3];
            r += data[idx] * alpha;
            g += data[idx + 1] * alpha;
            b += data[idx + 2] * alpha;
            aSum += alpha;
            count++;
          }
        }
        const aa = Math.round(aSum / count);
        const ar = aSum > 0 ? Math.round(r / aSum) : 0;
        const ag = aSum > 0 ? Math.round(g / aSum) : 0;
        const ab = aSum > 0 ? Math.round(b / aSum) : 0;
        for (let y = by; y < maxY; y++) {
          for (let x = bx; x < maxX; x++) {
            const idx = (y * iw + x) * 4;
            data[idx] = ar;
            data[idx + 1] = ag;
            data[idx + 2] = ab;
            data[idx + 3] = aa;
          }
        }
      }
    }
    ctx.putImageData(imgData, ix, iy);
  };

  const drawCanvas = (
    canvas: HTMLCanvasElement,
    img: HTMLImageElement,
    savedRects: BlurRect[],
    activeRect: BlurRect | null,
    showOutlines = true
  ) => {
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);

    const allRects = activeRect ? [...savedRects, activeRect] : savedRects;
    for (const r of allRects) {
      const rx = Math.max(0, Math.min(r.x, r.x + r.w));
      const ry = Math.max(0, Math.min(r.y, r.y + r.h));
      const rw = Math.abs(r.w);
      const rh = Math.abs(r.h);
      if (rw < 4 || rh < 4) continue;

      let filterApplied = false;
      if ("filter" in ctx) {
        ctx.save();
        ctx.beginPath();
        ctx.rect(rx, ry, rw, rh);
        ctx.clip();
        ctx.filter = "blur(18px)";
        if (ctx.filter === "blur(18px)") {
          ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
          filterApplied = true;
        }
        ctx.restore();
      }
      if (!filterApplied) {
        applyMosaicBlur(ctx, rx, ry, rw, rh);
      }

      if (showOutlines) {
        ctx.save();
        ctx.strokeStyle = "#f97316";
        ctx.lineWidth = 2;
        ctx.setLineDash([5, 3]);
        ctx.strokeRect(rx, ry, rw, rh);
        ctx.restore();
      }
    }
  };

  const getPointerCoords = (e: React.PointerEvent<HTMLCanvasElement> | React.MouseEvent<HTMLCanvasElement>) => {
    const canvas = canvasRef.current;
    if (!canvas) return { x: 0, y: 0 };
    const bounds = canvas.getBoundingClientRect();
    const scaleX = canvas.width / bounds.width;
    const scaleY = canvas.height / bounds.height;
    return {
      x: (e.clientX - bounds.left) * scaleX,
      y: (e.clientY - bounds.top) * scaleY,
    };
  };

  const handlePointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (e.button !== 0 && e.pointerType === "mouse") return;
    if (activePointerIdRef.current !== null) return;
    activePointerIdRef.current = e.pointerId;
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch { /* ignore */ }
    const pos = getPointerCoords(e);
    setDragStart(pos);
    setDraftRect({ x: pos.x, y: pos.y, w: 0, h: 0, category: activeCategory });
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (!dragStart || activePointerIdRef.current !== e.pointerId) return;
    const pos = getPointerCoords(e);
    setDraftRect({
      x: dragStart.x,
      y: dragStart.y,
      w: pos.x - dragStart.x,
      h: pos.y - dragStart.y,
      category: activeCategory,
    });
  };

  const finishPointerDrag = (e: React.PointerEvent<HTMLCanvasElement>, commit: boolean) => {
    if (activePointerIdRef.current !== e.pointerId) return;
    try {
      if (e.currentTarget.hasPointerCapture(e.pointerId)) {
        e.currentTarget.releasePointerCapture(e.pointerId);
      }
    } catch { /* ignore */ }
    if (commit && draftRect && Math.abs(draftRect.w) >= 6 && Math.abs(draftRect.h) >= 6) {
      setRects((prev) => [...prev, draftRect]);
    }
    activePointerIdRef.current = null;
    setDragStart(null);
    setDraftRect(null);
  };

  const handleUploadBlurred = async () => {
    const canvas = canvasRef.current;
    const img = imageRef.current;
    if (!canvas || !img || !file) return;

    setSubmitting(true);
    setExportError(null);
    try {
      // Export without dashed guide outlines
      drawCanvas(canvas, img, rects, null, false);
      const blob = await new Promise<Blob | null>((resolve) =>
        canvas.toBlob(resolve, "image/webp", 0.92)
      );
      if (!blob) {
        setExportError("Failed to generate masked image export. Please try again.");
        drawCanvas(canvas, img, rects, null, true);
        return;
      }
      const outFile = new File([blob], `${Date.now()}_masked.webp`, {
        type: "image/webp",
      });
      await onConfirm(outFile);
      onClose();
    } catch (err: unknown) {
      setExportError(
        (err as Error)?.message || "Could not upload the masked image. Please try again."
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => !next && !submitting && onClose()}>
      <DialogContent className="max-w-3xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <EyeOff className="h-4 w-4 text-primary" />
            Mask / Blur Sensitive Equipment Identifiers
          </DialogTitle>
          <DialogDescription>
            Drag boxes over any <strong>registration plate</strong>, <strong>phone number</strong>, <strong>company logo</strong>, or <strong>owner name</strong> painted on the equipment before uploading. Automated blurring also runs server-side.
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-[11px] font-medium text-muted-foreground mr-1">Masking:</span>
          {BLUR_CATEGORIES.map((cat) => (
            <button
              key={cat}
              type="button"
              onClick={() => setActiveCategory(cat)}
              className={`rounded-full px-2.5 py-1 text-[11px] font-medium border transition-colors ${
                activeCategory === cat
                  ? "border-primary bg-primary/15 text-primary"
                  : "border-border bg-background text-muted-foreground hover:bg-muted"
              }`}
            >
              {cat}
            </button>
          ))}
        </div>

        <div className="overflow-auto rounded-xl border border-border bg-muted/40 p-2 flex justify-center">
          <canvas
            ref={canvasRef}
            onPointerDown={handlePointerDown}
            onPointerMove={handlePointerMove}
            onPointerUp={(e) => finishPointerDrag(e, true)}
            onPointerCancel={(e) => finishPointerDrag(e, false)}
            style={{ touchAction: "none" }}
            className="max-w-full max-h-[55vh] rounded-lg cursor-crosshair select-none touch-none"
          />
        </div>

        {exportError && (
          <p className="text-xs font-medium text-destructive">{exportError}</p>
        )}

        <DialogFooter className="flex-wrap justify-between gap-2 sm:justify-between">
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setRects((prev) => prev.slice(0, -1))}
              disabled={rects.length === 0 || submitting}
              className="inline-flex items-center gap-1.5 rounded-lg border border-border px-3 py-1.5 text-xs font-medium hover:bg-muted disabled:opacity-50"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              Undo Box
            </button>
            <button
              type="button"
              onClick={() => setRects([])}
              disabled={rects.length === 0 || submitting}
              className="inline-flex items-center gap-1.5 rounded-lg border border-border px-3 py-1.5 text-xs font-medium hover:bg-muted disabled:opacity-50"
            >
              <Eraser className="h-3.5 w-3.5" />
              Clear ({rects.length})
            </button>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              disabled={submitting}
              className="rounded-lg border border-border px-3 py-2 text-xs font-medium hover:bg-muted"
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={handleUploadBlurred}
              disabled={submitting}
              className="inline-flex items-center gap-1.5 rounded-lg bg-primary px-4 py-2 text-xs font-semibold text-primary-foreground hover:opacity-90 disabled:opacity-50"
            >
              {submitting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
              Apply Blur & Upload
            </button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

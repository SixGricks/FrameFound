// A cut's preview, in words. The Mac renders it (media/cut_render.py);
// here its state is only described.

import type { CutRender } from "./api";

function length(seconds: number): string {
  const whole = Math.round(seconds);
  if (whole < 60) return `${whole} s`;
  return `${Math.floor(whole / 60)} min ${String(whole % 60).padStart(2, "0")} s`;
}

/** What was burned into the picture, as the end of a sentence. */
export function burned(render: Pick<CutRender, "captions" | "names">): string {
  const text = [render.captions ? "captions" : "", render.names ? "name lines" : ""].filter(Boolean);
  return text.length ? ` with ${text.join(" and ")}` : "";
}

/** Whether a render is under way, so the page should read it again. */
export function underWay(render: CutRender | null): boolean {
  return render?.state === "queued" || render?.state === "working";
}

/** The one sentence on where the preview stands. */
export function renderLine(render: CutRender | null): string {
  if (!render || render.state === "none") {
    return "No preview yet. The Mac can render this version into one video to watch.";
  }
  if (render.state === "queued") {
    return `Waiting to render: ${render.pieces} ${render.pieces === 1 ? "piece" : "pieces"}, ${length(render.duration_s)}${burned(render)}.`;
  }
  if (render.state === "working") {
    return `Rendering${burned(render)}: ${render.pieces_done} of ${render.pieces} pieces done.`;
  }
  if (render.state === "failed") {
    return `The render stopped. ${render.message}`.trim();
  }
  const size = `${(render.bytes / 1_000_000).toFixed(1)} MB`;
  return `Preview${burned(render)}: ${length(render.duration_s)}, ${size}. Proxy quality, straight cuts.`;
}

/** What the button says. */
export function renderButton(render: CutRender | null): string {
  if (underWay(render)) return "Rendering";
  return render && (render.state === "done" || render.state === "failed")
    ? "Render again"
    : "Render a preview";
}

/** Clips the render left out, as a sentence, or nothing. */
export function leftOutLine(render: CutRender | null): string {
  const names = render?.left_out ?? [];
  if (names.length === 0) return "";
  const shown = names.slice(0, 4).join(", ");
  const more = names.length > 4 ? ` and ${names.length - 4} more` : "";
  return `Left out, no longer in the catalogue: ${shown}${more}.`;
}

/** Whether the options on screen differ from the preview that exists. */
export function optionsChanged(
  render: CutRender | null,
  want: { captions: boolean; names: boolean },
): boolean {
  if (!render || render.state !== "done") return false;
  return render.captions !== want.captions || render.names !== want.names;
}

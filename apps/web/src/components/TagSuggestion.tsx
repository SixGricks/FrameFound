"use client";

// How one waiting suggestion is drawn: its picture and who suggested it.
// Shared by the review screen (app/tags/review) and anything else that
// lists suggestions, so a moment of a clip is shown the same way everywhere.

import { useState } from "react";

import Thumb from "@/components/Thumb";
import { mediaUrl, type PendingSuggestion } from "@/lib/api";
import { timecode } from "@/lib/format";
import { momentPicture, suggestedBy } from "@/lib/looks";

export const ORIGIN_LABEL: Record<string, string> = {
  clip: "match",
  claude: "Claude",
  mcp: "Claude (chat)",
  local: "local model",
};

/** " · at 00:08" for a suggestion about a moment of a clip; "" for the rest. */
export function momentNote(row: PendingSuggestion): string {
  return row.at_ms != null && momentPicture(row) ? ` · at ${timecode(row.at_ms)}` : "";
}

/** The viewer's line about a suggestion: who, when in the clip, how sure. */
export function suggestionDetail(row: PendingSuggestion): string {
  // The model's name is said here in words: a tile's tooltip is no use on a
  // touch screen. It goes last, the least needed if a window cuts it short.
  return `suggested by ${suggestedBy(row, ORIGIN_LABEL).label}${momentNote(row)}${
    row.confidence != null ? ` · ${(row.confidence * 100).toFixed(0)}%` : ""
  }${row.origin === "local" && row.model ? ` · ${row.model}` : ""}`;
}

/**
 * The line under a tile: "suggested by match", as it has always read, and
 * for a local model "suggested by local model · at 00:08", with the model's
 * name as the tooltip and "(made up)" when the demonstration invented it.
 */
export function SuggestedBy({ row }: { row: PendingSuggestion }) {
  const who = suggestedBy(row, ORIGIN_LABEL);
  return (
    <>
      suggested by {who.title ? <span title={who.title}>{who.label}</span> : who.label}
      {momentNote(row)}
    </>
  );
}

/**
 * A suggestion's picture. One about a moment of a clip shows that moment.
 * When that picture cannot be had (no frame was kept at that moment, or its
 * drive is away) the tile shows what it has always shown, the clip's own
 * thumbnail: a clip that has a picture must never read "No preview" because
 * a better one was asked for.
 */
export function SuggestionPicture({ row }: { row: PendingSuggestion }) {
  const moment = momentPicture(row);
  // Which moment failed, so another moment of the same clip is tried afresh.
  const [failed, setFailed] = useState<string | null>(null);
  if (moment && failed !== moment) {
    return (
      // Served by our own session-guarded endpoint, as Thumb's pictures are.
      // eslint-disable-next-line @next/next/no-img-element
      <img
        src={mediaUrl(row.asset_id, moment)}
        alt=""
        loading="lazy"
        decoding="async"
        onError={() => setFailed(moment)}
      />
    );
  }
  return <Thumb assetId={row.asset_id} mediaType={row.media_type} status="ready" />;
}

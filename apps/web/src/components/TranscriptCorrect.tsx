"use client";

// A transcript's lines as boxes to type in, for putting them right while
// the clip plays. The time beside a line moves the player to it; a line is
// saved when it is left, and what the engine first wrote is kept (shown
// under a changed line).

import { useRef, useState } from "react";

import { ApiError, api, type TranscriptSegment } from "@/lib/api";
import { timecode } from "@/lib/format";
import { inTurn, lineChanged, tidyLine } from "@/lib/transcriptCorrect";

export default function TranscriptCorrect({
  assetId,
  segments,
  activeCue,
  onSeek,
  onSaved,
}: {
  assetId: string;
  segments: TranscriptSegment[];
  activeCue: number;
  onSeek: (seconds: number) => void;
  onSaved: (index: number, segment: TranscriptSegment) => void;
}) {
  // What has been typed into a line and not saved yet, by the line's index.
  const [typed, setTyped] = useState<Record<number, string>>({});
  const [problems, setProblems] = useState<Record<number, string>>({});
  const [saving, setSaving] = useState<number | null>(null);
  // One save at a time: see `inTurn`.
  const turn = useRef(inTurn());

  async function leave(index: number) {
    const segment = segments[index];
    const text = typed[index];
    if (text === undefined || !segment?.id) return;
    if (!lineChanged(segment.text, text)) {
      setTyped(({ [index]: _dropped, ...rest }) => rest);
      return;
    }
    setSaving(index);
    try {
      const id = segment.id;
      const saved = await turn.current(() => api.rewriteLine(assetId, id, tidyLine(text)));
      onSaved(index, saved);
      setTyped(({ [index]: _dropped, ...rest }) => rest);
      setProblems(({ [index]: _dropped, ...rest }) => rest);
    } catch (err) {
      setProblems((was) => ({
        ...was,
        [index]:
          err instanceof ApiError ? err.message : "This line could not be saved.",
      }));
    } finally {
      setSaving(null);
    }
  }

  return (
    <div className="transcript">
      {segments.map((seg, index) => (
        <div
          key={seg.id ?? `${seg.start_ms}-${index}`}
          className="cue"
          data-active={index === activeCue}
          style={{ cursor: "default", alignItems: "flex-start" }}
        >
          <button
            type="button"
            className="btn"
            style={{ flex: "none", padding: "2px 6px" }}
            onClick={() => onSeek(seg.start_ms / 1000)}
            aria-label={`Play from ${timecode(seg.start_ms)}`}
          >
            <time>{timecode(seg.start_ms)}</time>
          </button>
          <div style={{ flex: 1, minWidth: 0 }}>
            <textarea
              aria-label={`The line at ${timecode(seg.start_ms)}`}
              rows={Math.max(1, Math.ceil((typed[index] ?? seg.text).length / 70))}
              style={{ width: "100%", resize: "vertical", font: "inherit" }}
              value={typed[index] ?? seg.text}
              disabled={!seg.id || saving === index}
              onFocus={() => onSeek(seg.start_ms / 1000)}
              onChange={(event) =>
                setTyped((was) => ({ ...was, [index]: event.target.value }))
              }
              onBlur={() => leave(index)}
            />
            {seg.heard && seg.heard !== seg.text && (
              <div className="faint" style={{ fontSize: "0.8rem" }}>
                First written as: {seg.heard}
              </div>
            )}
            {problems[index] && (
              <div role="alert" style={{ fontSize: "0.8rem", color: "var(--ember)" }}>
                {problems[index]}
              </div>
            )}
          </div>
        </div>
      ))}
    </div>
  );
}

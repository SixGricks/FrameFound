"use client";

// Naming who is talking, line by line.
//
// A name is offered where one named person is alone on screen while a line
// is said. That is a guess from the picture: nobody listens to the voice,
// and the person on screen is often not the one talking. So an offer is a
// question, and a name is on a line only once somebody says yes.

import { useState } from "react";

import { ApiError, api, type Speakers, type TranscriptSegment } from "@/lib/api";
import { timecode } from "@/lib/format";
import {
  REFUSED,
  acceptedText,
  answerFor,
  byLine,
  canRefuse,
  choice,
  offerText,
  offers,
} from "@/lib/whoSpoke";

export default function TranscriptSpeakers({
  assetId,
  segments,
  speakers,
  activeCue,
  onSeek,
  onChanged,
}: {
  assetId: string;
  segments: TranscriptSegment[];
  speakers: Speakers;
  activeCue: number;
  onSeek: (seconds: number) => void;
  onChanged: (next: Speakers) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState("");
  const lines = byLine(speakers);

  async function run(work: () => Promise<Speakers>, done = "") {
    if (busy) return;
    setBusy(true);
    setProblem("");
    setNote("");
    try {
      onChanged(await work());
      setNote(done);
    } catch (err) {
      setProblem(err instanceof ApiError ? err.message : "That did not work; nothing was changed.");
    } finally {
      setBusy(false);
    }
  }

  async function acceptAll(personId: string, name: string) {
    if (busy) return;
    setBusy(true);
    setProblem("");
    try {
      const next = await api.acceptSpeakers(assetId, personId);
      onChanged(next);
      setNote(acceptedText(name, next.accepted));
    } catch (err) {
      setProblem(err instanceof ApiError ? err.message : "That did not work; nothing was changed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      {offers(speakers).map((offer) => (
        <div
          key={offer.person_id}
          style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap", margin: "0 0 8px" }}
        >
          <span>{offerText(offer)}</span>
          <button
            type="button"
            className="btn"
            disabled={busy}
            onClick={() => acceptAll(offer.person_id, offer.name)}
          >
            Yes, on all of them
          </button>
        </div>
      ))}
      {note && (
        <p className="faint" role="status" style={{ margin: "0 0 8px" }}>
          {note}
        </p>
      )}
      {problem && (
        <p role="alert" style={{ margin: "0 0 8px", color: "var(--ember)" }}>
          {problem}
        </p>
      )}

      <div className="transcript">
        {segments.map((seg, index) => {
          const line = seg.id ? lines.get(seg.id) : undefined;
          const offered = line?.state === "offered" ? line : null;
          return (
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
                <div>{seg.text}</div>
                <div
                  style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", marginTop: 4 }}
                >
                  <select
                    className="select"
                    aria-label={`Who says the line at ${timecode(seg.start_ms)}`}
                    value={choice(line)}
                    disabled={!seg.id || busy}
                    onChange={(event) => {
                      const id = seg.id;
                      if (!id) return;
                      const value = event.target.value;
                      run(() => api.saySpeaker(assetId, id, answerFor(value)));
                    }}
                  >
                    <option value="">No name</option>
                    {speakers.people.map((person) => (
                      <option key={person.person_id} value={person.person_id}>
                        {person.name}
                      </option>
                    ))}
                    {line?.state === "confirmed" &&
                      line.person_id &&
                      !speakers.people.some((p) => p.person_id === line.person_id) && (
                        <option value={line.person_id}>{line.name}</option>
                      )}
                    {canRefuse(line) && <option value={REFUSED}>Not the person on screen</option>}
                  </select>
                  {offered && offered.person_id && (
                    <>
                      <span className="faint">{offered.name}?</span>
                      <button
                        type="button"
                        className="btn"
                        disabled={busy}
                        onClick={() => {
                          const id = seg.id;
                          const person = offered.person_id;
                          if (id && person) run(() => api.saySpeaker(assetId, id, { person_id: person }));
                        }}
                      >
                        Yes
                      </button>
                      <button
                        type="button"
                        className="btn"
                        disabled={busy}
                        onClick={() => {
                          const id = seg.id;
                          if (id) run(() => api.saySpeaker(assetId, id, { refused: true }));
                        }}
                      >
                        No
                      </button>
                    </>
                  )}
                </div>
              </div>
            </div>
          );
        })}
      </div>
    </>
  );
}
